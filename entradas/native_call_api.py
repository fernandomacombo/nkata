"""Experimental browser call lifecycle; no browser-controlled billing."""
from urllib.parse import urlsplit
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from django.db.models import Q

from .media_gateway_api import enabled, reply
from .native_call_service import (
    prepare_call, decide_call, end_call, _locked_session, _allowed, _ring_allowed, LIVE,
)
from .models import ChamadaConversaCreditoNKATA as Session, PerfilNKATA
from .chat_permissions import chat_requires_identity
from .wallet_service import WalletError, credit_balance, credit_spending_enabled, welcome_eligible


def gate(request):
    if not enabled():
        return reply({"detail": "Chamadas indisponíveis."}, 404)
    if not request.is_secure():
        return reply({"detail": "Ligação segura necessária."}, 403)
    return None


def serialize(session, user):
    now = timezone.now()
    state = session.estado
    if state in LIVE and session.expira_em <= now:
        state = "EXPIRADA" if state != "ATIVA" else "TERMINADA"
    payer = session.iniciador_id == user.pk
    return {"id": str(session.pk), "conversation_id": session.conversa_id,
            "kind": session.tipo, "state": state, "payer": payer,
            "rate": session.custo_minuto, "max_minutes": session.max_minutos,
            "paid_minutes": session.minutos_pagos, "paid_until": session.pago_ate,
            "expires_at": session.expira_em, "server_time": now,
            "identity_required_to_accept": not payer and chat_requires_identity(user),
            "balance": credit_balance(user) if payer else None}


def authorized(session_id, user):
    session, chat, profiles, users = _locked_session(session_id)
    if (user.pk not in (session.iniciador_id, session.destinatario_id)
            or {u.pk for u in users} != {session.iniciador_id, session.destinatario_id}
            or not (_ring_allowed(chat, profiles, users, session.iniciador_id)
                    if session.estado == "CHAMANDO" else _allowed(chat, profiles, users))):
        raise WalletError("Chamada indisponível.")
    return session


@api_view(["POST"])
@permission_classes([IsAuthenticated])
@transaction.atomic
def start(request, conversation_id):
    error = gate(request)
    if error is not None:
        return error
    data = request.data
    if not isinstance(data, dict) or set(data) != {"key", "kind", "expected_rate", "max_minutes"}:
        return reply({"detail": "Pedido inválido."}, 400)
    try:
        session = prepare_call(conversation_id, caller_id=request.user.pk,
            key=data["key"], kind=data["kind"], expected_rate=data["expected_rate"],
            max_minutes=data["max_minutes"])
    except WalletError as exc:
        return reply({"detail": str(exc)}, 409)
    return reply(serialize(session, request.user), 201)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
@transaction.atomic
def current(request):
    error = gate(request)
    if error is not None:
        return error
    sid = Session.objects.filter(
        Q(iniciador_id=request.user.pk) | Q(destinatario_id=request.user.pk),
        estado__in=LIVE, expira_em__gt=timezone.now()
    ).order_by("-criada_em").values_list("pk", flat=True).first()
    if not sid or not credit_spending_enabled():
        return reply({"call": None})
    try:
        session = authorized(sid, request.user)
    except WalletError:
        return reply({"call": None})
    return reply({"call": serialize(session, request.user)})


@api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
@transaction.atomic
def detail(request, session_id):
    error = gate(request)
    if error is not None:
        return error
    action = None
    if request.method == "POST":
        data = request.data
        if not isinstance(data, dict) or set(data) != {"action"}:
            return reply({"detail": "Pedido inválido."}, 400)
        if hasattr(data, "getlist") and len(data.getlist("action")) != 1:
            return reply({"detail": "Pedido inválido."}, 400)
        action = data.get("action")
        if action not in ("accept", "decline", "end"):
            return reply({"detail": "Pedido inválido."}, 400)
    # Ending remains available to a participant even after blocking or revocation.
    if action == "end":
        try:
            session = end_call(session_id, actor_id=request.user.pk)
        except WalletError:
            return reply({"detail": "Chamada indisponível."}, 404)
        return reply({"id": str(session.pk), "state": session.estado})
    try:
        session = authorized(session_id, request.user)
    except WalletError:
        return reply({"detail": "Chamada indisponível."}, 404)
    if request.method == "POST":
        if request.user.pk != session.destinatario_id:
            return reply({"detail": "Chamada indisponível."}, 404)
        if action == "accept" and chat_requires_identity(request.user):
            return reply({"detail": "Verifique o seu perfil para atender chamadas.",
                          "code": "chat_identity_required"}, 403)
        try:
            session = decide_call(session_id, recipient_id=request.user.pk, accept=action == "accept")
        except WalletError:
            return reply({"detail": "Chamada indisponível."}, 404)
    return reply(serialize(session, request.user))


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def browser_config(request):
    error = gate(request)
    if error is not None:
        return error
    if not settings.NKATA_MEDIA_BROWSER_TEST_ENABLED or not credit_spending_enabled():
        return reply({"enabled": False})
    profile = PerfilNKATA.objects.filter(usuario=request.user).select_related("usuario", "pedido").first()
    if not welcome_eligible(profile):
        return reply({"enabled": False})
    signal = settings.NKATA_MEDIA_STAGING_SIGNAL_URL
    try:
        url = urlsplit(signal)
        host = url.hostname or ""
        if (url.scheme != "wss" or not host or url.username or url.password
                or url.path != "/signal" or url.query or url.fragment
                or host == "nkata.date" or (host.endswith(".nkata.date") and not host.startswith("staging."))):
            return reply({"enabled": False})
        if url.port not in (None, 443):
            return reply({"enabled": False})
    except ValueError:
        return reply({"enabled": False})
    if (len(settings.NKATA_WEBRTC_TURN_SHARED_SECRET) < 32
            or settings.NKATA_WEBRTC_TURN_SHARED_SECRET == settings.NKATA_MEDIA_GATEWAY_SECRET
            or not any(x.startswith("turns:") for x in settings.NKATA_WEBRTC_TURN_URLS)):
        return reply({"enabled": False})
    return reply({"enabled": True, "signal_url": signal})
