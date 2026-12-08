import logging
import hashlib
from io import BytesIO
import random
import uuid
from urllib.parse import urlparse

import qrcode
from PIL import Image, UnidentifiedImageError
from django.conf import settings
from django.core import signing
from django.http import HttpResponse
from django.db import transaction
from django.utils import timezone
from rest_framework import permissions
from rest_framework.decorators import (
    api_view,
    authentication_classes,
    permission_classes,
    throttle_classes,
)
from rest_framework.response import Response

from .access_api import _validar_imagem
from .identity_models import VerificacaoIdentidadeNKATA, nkata_id_expires_at, pedido_tem_identidade_verificada
from .models import PedidoEntrada
from .user_roles import member_profile_for_user
from .identity_verification_service import (
    CAPTURE_LABELS,
    CAPTURE_ORDER,
    finalize_identity_analysis,
    file_sha256,
    inspect_identity_capture,
    inspect_identity_preview,
    next_capture,
)
from .media_validation import sanitized_image_upload
from .throttles import (
    IdentityCaptureRateThrottle,
    IdentityPreviewRateThrottle,
    IdentitySessionRateThrottle,
    MemberIdentitySessionRateThrottle,
    IdentityStatusRateThrottle,
)


SELFIE_CHALLENGES = (
    "Sorria ligeiramente e mantenha os olhos na câmara.",
    "Aproxime um pouco o rosto e olhe para a câmara.",
    "Levante um pouco o queixo e olhe para a câmara.",
)
logger = logging.getLogger(__name__)

LIVE_CAPTURE_PROOF_SALT = "nkata.identity.live-capture"
LIVE_CAPTURE_PROOF_MAX_AGE = 30


def identity_email_hash(email):
    normalized = str(email or "").strip().lower()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _expire_if_needed(session):
    if session.status == "REVISAO" and session.pedido_id and session.capturas_completas:
        return False
    if session.expirada and session.status not in {"APROVADA", "REJEITADA", "EXPIRADA"}:
        session.status = "EXPIRADA"
        session.save(update_fields=["status", "atualizado_em"])
    return session.status == "EXPIRADA"


def _needs_capture_restart(session):
    return (session.status in {"REVISAO", "APROVADA"}
            and not session.capturas_completas
            and not (session.pedido_id and pedido_tem_identidade_verificada(session.pedido)))


def serialize_identity_session(session):
    expired = _expire_if_needed(session)
    current = next_capture(session) if not session.capturas_completas else "concluida"
    checks = session.verificacoes_imagem or {}
    completed = [field for field in CAPTURE_ORDER if bool(getattr(session, field))]
    return {
        "token": str(session.token),
        "after_entry": bool(session.pedido_id and session.pedido.verificacao_apos_entrada),
        "status": session.status,
        "status_label": session.get_status_display(),
        "risk": session.risco,
        "current_capture": current,
        "current_label": CAPTURE_LABELS.get(current, "Concluída"),
        "completed_captures": completed,
        "checks": {
            field: {
                "score": data.get("score"),
                "checks": data.get("checks", {}),
            }
            for field, data in checks.items()
        },
        "selfie_challenge": session.desafio_selfie,
        "capture_complete": session.capturas_completas,
        "can_submit": session.pode_anexar_ao_pedido and not expired,
        "automatically_approved": session.status == "APROVADA" and session.decisao_origem == "AUTOMATICA",
        "face_match_score": (
            float(session.correspondencia_facial)
            if session.correspondencia_facial is not None
            else None
        ),
        "liveness_confirmed": session.vivacidade_confirmada,
        "expires_at": session.expira_em,
        "expired": expired,
        "needs_capture_restart": bool(session.pedido_id and _needs_capture_restart(session)),
    }


def _capture_url(request, token):
    configured = getattr(settings, "NKATA_PUBLIC_APP_URL", "")
    requested_origin = str(request.GET.get("app_origin", "")).strip().rstrip("/")
    request_origin = f"{request.scheme}://{request.get_host()}"
    base = configured or request_origin
    if requested_origin:
        parsed = urlparse(requested_origin)
        request_host = request.get_host().split(":", 1)[0].lower()
        if parsed.scheme in {"http", "https"} and parsed.hostname == request_host:
            base = requested_origin
    return f"{base}/verificar-identidade/{token}/"


def _live_capture_proof(session, capture_type, image_hash=None):
    return signing.dumps(
        {"token": str(session.token), "capture_type": capture_type, "image_hash": image_hash},
        salt=LIVE_CAPTURE_PROOF_SALT,
        compress=True,
    )


def _valid_live_capture_proof(raw_proof, session, capture_type, upload=None):
    if not raw_proof:
        return False
    try:
        payload = signing.loads(
            str(raw_proof),
            salt=LIVE_CAPTURE_PROOF_SALT,
            max_age=LIVE_CAPTURE_PROOF_MAX_AGE,
        )
    except signing.BadSignature:
        return False
    return (
        payload.get("token") == str(session.token)
        and payload.get("capture_type") == capture_type
        and (not payload.get("image_hash") or (upload is not None and file_sha256(upload) == payload["image_hash"]))
    )


@api_view(["POST"])
@authentication_classes([])
@permission_classes([permissions.AllowAny])
@throttle_classes([IdentitySessionRateThrottle])
def api_criar_sessao_nkata_id(request):
    email = str(request.data.get("email", "")).strip().lower()
    try:
        idade = int(request.data.get("idade", 0))
    except (TypeError, ValueError):
        idade = 0
    aceita_biometria = request.data.get("aceita_biometria") in {True, "true", "on", "1", 1}

    errors = {}
    if not email or "@" not in email:
        errors["email"] = ["Informe um email válido."]
    if idade < 18:
        errors["idade"] = ["O NKATA é apenas para pessoas com 18 anos ou mais."]
    if not aceita_biometria:
        errors["aceita_biometria"] = [
            "É necessário autorizar a utilização privada da selfie para verificação do perfil."
        ]
    if errors:
        return Response({"detail": "Revise os dados do NKATA ID.", "errors": errors}, status=400)

    session = VerificacaoIdentidadeNKATA.objects.create(
        email_hash=identity_email_hash(email),
        idade_declarada=idade,
        aceita_biometria=True,
        desafio_selfie="",
        etapa_atual="selfie_ao_vivo",
    )
    return Response(serialize_identity_session(session), status=201)


@api_view(["GET", "POST"])
@permission_classes([permissions.IsAuthenticated])
@throttle_classes([MemberIdentitySessionRateThrottle])
@transaction.atomic
def api_sessao_identidade_do_membro(request):
    profile = member_profile_for_user(request.user)
    if not profile or not request.user.is_active or profile.status not in {"ATIVO", "PAUSADO"}:
        return Response({"detail": "A conta ainda não está activa."}, status=403)

    pedido = PedidoEntrada.objects.select_for_update().get(pk=profile.pedido_id)
    sessions = VerificacaoIdentidadeNKATA.objects.select_for_update()
    session = sessions.filter(pedido=pedido).first()
    rejected = bool(session and session.status == "REJEITADA")
    correction = pedido.status == "PRECISA_CORRIGIR" and session and session.status in {
        "REPETIR", "EM_CAPTURA", "EXPIRADA", "REVISAO",
    }
    approved = pedido.status == "APROVADO" and (
        pedido.identidade_revogada or rejected or (
            pedido.verificacao_apos_entrada and (profile.status == "ATIVO" or not pedido.documento_confirmado)
        )
    )
    if not (correction or approved):
        return Response({"detail": "A verificação desta conta não está disponível aqui."}, status=403)
    if request.method == "GET":
        return Response(serialize_identity_session(session) if session and not rejected else None)
    if request.data.get("aceita_biometria") is not True:
        return Response({"detail": "Autorize a utilização privada da selfie para verificação do perfil."}, status=400)

    if not correction and not pedido.verificacao_apos_entrada:
        pedido.verificacao_apos_entrada = True
        pedido.documento_confirmado = False
        pedido.save(update_fields=["verificacao_apos_entrada", "documento_confirmado", "atualizado_em"])
    if rejected:
        # Keep the rejected evidence on the previous session.
        session.pedido = None
        session.save(update_fields=["pedido", "atualizado_em"])
    session, created = sessions.get_or_create(
        pedido=pedido,
        defaults={
            "email_hash": identity_email_hash(pedido.email),
            "idade_declarada": pedido.idade,
            "aceita_biometria": True,
            "desafio_selfie": "",
            "etapa_atual": "selfie_ao_vivo",
            "status": "EM_CAPTURA",
        },
    )
    if not pedido_tem_identidade_verificada(pedido) and (
        _needs_capture_restart(session) or (
            session.expirada and session.status in {"INICIADA", "EM_CAPTURA", "REPETIR", "EXPIRADA"}
        )
    ):
        session.token = uuid.uuid4()
        session.expira_em = nkata_id_expires_at()
        session.status = "EM_CAPTURA"
        session.etapa_atual = next_capture(session)
        session.save(update_fields=["token", "expira_em", "status", "etapa_atual", "atualizado_em"])
    return Response(serialize_identity_session(session), status=201 if created else 200)


@api_view(["GET"])
@authentication_classes([])
@permission_classes([permissions.AllowAny])
@throttle_classes([IdentityStatusRateThrottle])
def api_estado_nkata_id(request, token):
    session = VerificacaoIdentidadeNKATA.objects.filter(token=token).first()
    if not session:
        return Response({"detail": "Sessão NKATA ID não encontrada."}, status=404)
    return Response(serialize_identity_session(session))


@api_view(["GET"])
@authentication_classes([])
@permission_classes([permissions.AllowAny])
@throttle_classes([IdentityStatusRateThrottle])
def api_qr_nkata_id(request, token):
    session = VerificacaoIdentidadeNKATA.objects.filter(token=token).first()
    if not session or _expire_if_needed(session):
        return Response({"detail": "Sessão NKATA ID não encontrada."}, status=404)
    qr = qrcode.QRCode(version=None, box_size=8, border=3)
    qr.add_data(_capture_url(request, token))
    qr.make(fit=True)
    image = qr.make_image(fill_color="#241f1d", back_color="#ffffff")
    output = BytesIO()
    image.save(output, format="PNG")
    response = HttpResponse(output.getvalue(), content_type="image/png")
    response["Cache-Control"] = "private, max-age=60"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@api_view(["POST"])
@authentication_classes([])
@permission_classes([permissions.AllowAny])
@throttle_classes([IdentityPreviewRateThrottle])
def api_previsualizar_nkata_id(request, token, capture_type):
    if capture_type not in CAPTURE_ORDER:
        return Response({"detail": "Tipo de captura inválido."}, status=404)
    session = VerificacaoIdentidadeNKATA.objects.filter(token=token).first()
    if not session:
        return Response({"detail": "Sessão NKATA ID não encontrada."}, status=404)
    if _expire_if_needed(session):
        return Response({"detail": "Esta sessão expirou. Inicie uma nova verificação."}, status=410)
    if next_capture(session) != capture_type:
        return Response({"detail": "Esta etapa de captura já mudou."}, status=409)

    upload = request.FILES.get("imagem")
    error = _validar_imagem(upload)
    if error:
        return Response({"detail": error}, status=400)
    try:
        if request.data.get("assisted") == "true":
            # Quality validation is independent of the small-frame contour detector.
            # This token binds the exact image, not proof of identity or liveness.
            safe_upload = sanitized_image_upload(upload)
            quality = inspect_identity_capture(safe_upload, capture_type)
            if not quality["accepted"]:
                failed_checks = [name for name, passed in quality.get("checks", {}).items() if not passed]
                logger.warning("NKATA ID assisted preview rejected stage=%s checks=%s", capture_type, ",".join(failed_checks))
                return Response({"detail": "Repita a fotografia.", "quality": quality}, status=422)
            return Response({
                "ready": True,
                "live_capture_proof": _live_capture_proof(session, capture_type, file_sha256(upload)),
            })
        result = inspect_identity_preview(upload, capture_type)
    except (Image.DecompressionBombError, UnidentifiedImageError, OSError, ValueError):
        return Response({"detail": "Não foi possível analisar a imagem da câmara."}, status=400)

    # A frame de pré-visualização é apenas analisada em memória e nunca é salva.
    if result["ready"]:
        result["live_capture_proof"] = _live_capture_proof(session, capture_type)
    return Response(result)


@api_view(["POST"])
@authentication_classes([])
@permission_classes([permissions.AllowAny])
@throttle_classes([IdentityCaptureRateThrottle])
@transaction.atomic
def api_capturar_nkata_id(request, token, capture_type):
    if capture_type not in CAPTURE_ORDER:
        return Response({"detail": "Tipo de captura inválido."}, status=404)
    session = VerificacaoIdentidadeNKATA.objects.select_for_update().filter(token=token).first()
    if not session:
        return Response({"detail": "Sessão NKATA ID não encontrada."}, status=404)
    if _expire_if_needed(session):
        return Response({"detail": "Esta sessão expirou. Inicie uma nova verificação."}, status=410)
    bound_session_can_recapture = bool(
        session.pedido_id and session.status in {"REPETIR", "EM_CAPTURA"}
    )
    if session.status in {"APROVADA", "REJEITADA"} or (
        session.pedido_id and not bound_session_can_recapture
    ):
        return Response({"detail": "Esta verificação já foi concluída."}, status=409)
    if next_capture(session) != capture_type:
        return Response({"detail": "Esta etapa de captura já mudou."}, status=409)
    if not _valid_live_capture_proof(
        request.data.get("live_capture_proof"),
        session,
        capture_type,
        request.FILES.get("imagem"),
    ):
        return Response({
            "detail": "A fotografia deve ser feita ao vivo pela câmara do NKATA ID."
        }, status=400)

    upload = request.FILES.get("imagem")
    error = _validar_imagem(upload)
    if error:
        return Response({"detail": error}, status=400)
    try:
        safe_upload = sanitized_image_upload(upload)
        result = inspect_identity_capture(safe_upload, capture_type)
    except (Image.DecompressionBombError, UnidentifiedImageError, OSError, ValueError):
        return Response({"detail": "Não foi possível analisar esta imagem."}, status=400)

    if not result["accepted"]:
        failed_checks = [name for name, passed in result.get("checks", {}).items() if not passed]
        logger.warning("NKATA ID capture rejected stage=%s checks=%s", capture_type, ",".join(failed_checks))
        return Response({
            "detail": "A imagem ainda não tem qualidade suficiente.",
            "capture": capture_type,
            "quality": result,
        }, status=422)

    proof_data = signing.loads(str(request.data.get("live_capture_proof")), salt=LIVE_CAPTURE_PROOF_SALT)
    result["assisted"] = bool(proof_data.get("image_hash"))

    previous = getattr(session, capture_type)
    if previous:
        previous.delete(save=False)
    safe_upload.seek(0)
    getattr(session, capture_type).save(safe_upload.name, safe_upload, save=False)
    image_checks = dict(session.verificacoes_imagem or {})
    image_checks[capture_type] = result
    session.verificacoes_imagem = image_checks
    session.status = "EM_CAPTURA"
    session.etapa_atual = next_capture(session)
    # A selfie de verificação nunca deve ser publicada no perfil.
    session.usar_foto_verificada = False
    session.save()

    if session.capturas_completas:
        finalize_identity_analysis(session)
    return Response(serialize_identity_session(session))
