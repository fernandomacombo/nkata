from datetime import timedelta
import hashlib
from types import SimpleNamespace

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from .admin_panel_api import (
    _admin_call_duration_seconds,
    _admin_call_status,
    _locked_access_request_queryset,
)
from .call_models import ChamadaMatchNKATA
from .identity_models import VerificacaoIdentidadeNKATA
from .models import PedidoEntrada, PerfilNKATA, QuestionarioEntrada
from .moments_models import MomentoNKATA
from .posts_models import PublicacaoNKATA
from .user_roles import set_admin_capabilities


def create_request(email, status="APROVADO"):
    return PedidoEntrada.objects.create(
        nome_completo="Membro de Teste",
        email=email,
        telefone=f"84{int(hashlib.sha256(email.encode()).hexdigest()[:8], 16) % 10000000:07d}",
        idade=31,
        cidade="Maputo",
        genero="FEMININO",
        objetivo="RELACIONAMENTO_SERIO",
        aceita_verificacao=True,
        foto_perfil="pedidos/fotos/perfil.jpg",
        foto_extra_1="pedidos/fotos/extra-1.jpg",
        foto_extra_2="pedidos/fotos/extra-2.jpg",
        foto_extra_3="pedidos/fotos/extra-3.jpg",
        bi_frente="pedidos/documentos/frente.jpg",
        bi_verso="pedidos/documentos/verso.jpg",
        selfie_com_bi="pedidos/documentos/selfie.jpg",
        status=status,
    )


class AdminPanelApiTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.staff = User.objects.create_user(
            username="operador",
            email="operador@nkata.test",
            password="senha-segura",
            is_staff=True,
        )
        set_admin_capabilities(
            self.staff,
            ["overview", "access", "members", "content", "reports", "operations", "audit"],
        )
        self.member_user = User.objects.create_user(
            username="membro",
            email="membro@nkata.test",
            password="senha-segura",
        )
        self.request_record = create_request("membro@nkata.test")
        QuestionarioEntrada.objects.create(
            pedido=self.request_record,
            disponibilidade="SIM",
            tem_filhos="NAO",
            aceita_pessoa_com_filhos="SIM",
            cidade_preferida="Maputo",
            faixa_etaria_preferida="28 a 38 anos",
            sobre_si="Uma pessoa tranquila.",
            o_que_valoriza="Respeito.",
            o_que_nao_aceita="Desrespeito.",
            aceita_regras=True,
        )
        self.profile = PerfilNKATA.objects.create(
            pedido=self.request_record,
            usuario=self.member_user,
            nome_publico="Membro",
            cidade="Maputo",
            idade=31,
            genero="FEMININO",
            objetivo="RELACIONAMENTO_SERIO",
            sobre_si="Uma pessoa tranquila.",
            o_que_valoriza="Respeito.",
            o_que_nao_aceita="Desrespeito.",
            status="ATIVO",
            visivel=True,
        )

    def test_registration_queues_follow_admission_account_and_identity(self):
        request_record = self.request_record
        request_record.verificacao_apos_entrada = True
        request_record.status = "PENDENTE"
        request_record.save(update_fields=["status", "verificacao_apos_entrada"])
        self.member_user.set_unusable_password()
        self.member_user.save(update_fields=["password"])
        list_url = reverse("entradas_api:admin_list")

        def check_stage(expected):
            self.client.force_authenticate(self.staff)
            for section, stage in (
                ("access", "entry"), ("access", "questionnaire"), ("identity", "id_capture"),
                ("identity", "id_review"), ("members", "complete"),
            ):
                response = self.client.get(list_url, {"section": section, "stage": stage})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.data["total"], int(stage == expected), stage)
                if stage == expected == "questionnaire":
                    row = response.data["results"][0]
                    self.assertTrue(row["has_questionnaire"])
                    self.assertTrue(row["questionnaire_path"])
                    self.assertFalse(row["has_password"])

        check_stage("entry")
        request_record.status = "APROVADO"
        request_record.save(update_fields=["status"])
        check_stage("questionnaire")
        self.member_user.set_password("senha-segura")
        self.member_user.save(update_fields=["password"])
        check_stage("id_capture")

        verification = VerificacaoIdentidadeNKATA.objects.create(
            pedido=request_record, idade_declarada=request_record.idade, status="EM_CAPTURA",
        )
        account_url = reverse("entradas_api:minha_conta")
        session_url = reverse("entradas_api:sessao_identidade_do_membro")
        check_stage("id_capture")
        self.client.force_authenticate(self.member_user)
        self.assertEqual(self.client.get(account_url).data["identidade_estado"], "POR_VERIFICAR")

        verification.status = "REVISAO"
        verification.save(update_fields=["status"])
        check_stage("id_capture")
        self.client.force_authenticate(self.member_user)
        self.assertEqual(self.client.get(account_url).data["identidade_estado"], "POR_VERIFICAR")
        self.assertTrue(self.client.get(session_url).data["needs_capture_restart"])
        resumed = self.client.post(session_url, {"aceita_biometria": True}, format="json")
        self.assertEqual(resumed.status_code, 200)
        self.assertEqual(resumed.data["status"], "EM_CAPTURA")
        self.assertFalse(resumed.data["needs_capture_restart"])

        verification.status = "REVISAO"
        verification.bi_frente = "nkata-id/documentos/frente.jpg"
        verification.bi_verso = "nkata-id/documentos/verso.jpg"
        verification.selfie_ao_vivo = "nkata-id/selfies/frontal.jpg"
        verification.save(update_fields=["status", "bi_frente", "bi_verso", "selfie_ao_vivo"])
        check_stage("id_review")
        self.client.force_authenticate(self.member_user)
        self.assertEqual(self.client.get(account_url).data["identidade_estado"], "EM_REVISAO")

        verification.status = "APROVADA"
        verification.save(update_fields=["status"])
        request_record.documento_confirmado = True
        request_record.save(update_fields=["documento_confirmado"])
        check_stage("complete")

        verification.status = "REJEITADA"
        verification.save(update_fields=["status"])
        check_stage("id_capture")

    def test_approved_entry_without_started_identity_is_pending(self):
        # Entry approval is separate from completed NKATA ID verification.
        self.request_record.verificacao_apos_entrada = True
        self.request_record.documento_confirmado = False
        self.request_record.save(update_fields=["verificacao_apos_entrada", "documento_confirmado"])
        self.client.force_authenticate(self.staff)
        detail = self.client.get(
            reverse("entradas_api:admin_access_detail", kwargs={"pedido_id": self.request_record.id}),
        )
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.data["status"], "APROVADO")
        self.assertEqual(detail.data["display_status"], "EM_ANALISE")
        self.assertEqual(detail.data["identity"]["status_label"], "Por iniciar")
        pending = self.client.get(
            reverse("entradas_api:admin_list"),
            {"section": "identity"},
        )
        self.assertEqual(pending.status_code, 200)
        self.assertNotIn(self.request_record.id, [row["id"] for row in pending.data["results"]])
        finished = self.client.get(
            reverse("entradas_api:admin_list"),
            {"section": "access", "status": "APROVADO"},
        )
        self.assertEqual(finished.status_code, 200)
        self.assertIn(self.request_record.id, [row["id"] for row in finished.data["results"]])
        summary = self.client.get(reverse("entradas_api:admin_summary"))
        self.assertEqual(summary.status_code, 200)
        self.assertEqual(summary.data["metrics"]["access_pending"], 0)
        self.assertEqual(summary.data["metrics"]["identity_pending"], 0)

    def test_regular_member_cannot_access_panel(self):
        self.client.force_authenticate(self.member_user)
        response = self.client.get(reverse("entradas_api:admin_summary"))
        self.assertEqual(response.status_code, 403)

        detail = self.client.get(
            reverse(
                "entradas_api:admin_access_detail",
                kwargs={"pedido_id": self.request_record.id},
            )
        )
        self.assertEqual(detail.status_code, 403)

    def test_staff_session_exposes_admin_capability(self):
        self.client.force_authenticate(self.staff)
        response = self.client.get(reverse("entradas_api:session"))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["user"]["is_staff"])
        self.assertFalse(response.data["user"]["is_superuser"])

    def test_access_action_locks_only_the_request_row(self):
        """Evita FOR UPDATE no LEFT JOIN opcional rejeitado pelo PostgreSQL."""
        queryset = _locked_access_request_queryset()

        self.assertEqual(queryset.query.select_for_update_of, ("self",))

    def test_staff_can_read_summary_and_members(self):
        self.client.force_authenticate(self.staff)
        summary = self.client.get(reverse("entradas_api:admin_summary"))
        members = self.client.get(
            reverse("entradas_api:admin_list"),
            {"section": "members"},
        )
        self.assertEqual(summary.status_code, 200)
        self.assertEqual(summary.data["metrics"]["members_total"], 1)
        self.assertEqual(members.status_code, 200)
        self.assertEqual(members.data["total"], 1)
        self.assertEqual(members.data["results"][0]["name"], "Membro")
        self.assertEqual(members.data["results"][0]["gender_label"], "Feminino")
        self.assertEqual(
            members.data["results"][0]["objective_label"],
            "Relacionamento sério",
        )

    def test_staff_can_pause_member(self):
        self.client.force_authenticate(self.staff)
        response = self.client.post(
            reverse("entradas_api:admin_action"),
            {"resource": "member", "action": "pause", "id": self.profile.id},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.status, "PAUSADO")
        self.assertFalse(self.profile.visivel)

        audit = self.client.get(
            reverse("entradas_api:admin_list"),
            {"section": "audit", "status": "ALTERACAO"},
        )
        self.assertEqual(audit.status_code, 200)
        self.assertEqual(audit.data["total"], 1)
        entry = audit.data["results"][0]
        self.assertEqual(entry["operation_type"], "AUDIT")
        self.assertEqual(entry["status"], "ALTERACAO")
        self.assertEqual(entry["operator"], self.staff.email)
        self.assertIn("Membro pausado", entry["detail"])

    def test_staff_can_approve_access_request(self):
        pending = create_request("candidato@nkata.test", status="PENDENTE")
        pending.verificacao_apos_entrada = True
        pending.save(update_fields=["verificacao_apos_entrada"])
        self.client.force_authenticate(self.staff)
        response = self.client.post(
            reverse("entradas_api:admin_action"),
            {"resource": "access", "action": "approve_entry", "id": pending.id},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        pending.refresh_from_db()
        self.assertEqual(pending.status, "APROVADO")
        self.assertFalse(pending.documento_confirmado)

    def test_profile_approval_requires_selfie(self):
        pending = create_request("sem-numero@nkata.test", status="PENDENTE")
        self.client.force_authenticate(self.staff)
        response = self.client.post(reverse("entradas_api:admin_action"),
            {"resource":"access", "action":"approve", "id":pending.id}, format="json")
        self.assertEqual(response.status_code, 400)
        pending.refresh_from_db()
        self.assertEqual(pending.status, "PENDENTE")
        self.assertFalse(pending.documento_confirmado)

    def test_staff_can_review_private_identity_evidence_in_panel(self):
        pending = create_request("identidade@nkata.test", status="PENDENTE")
        verification = VerificacaoIdentidadeNKATA.objects.create(
            pedido=pending,
            email_hash="a" * 64,
            idade_declarada=pending.idade,
            aceita_biometria=True,
            desafio_selfie="Vire o rosto para a direita.",
            status="REVISAO",
            risco="MEDIO",
            pontuacao_risco=35,
            bi_frente="nkata-id/documentos/frente.jpg",
            bi_verso="nkata-id/documentos/verso.jpg",
            selfie_ao_vivo="nkata-id/selfies/frontal.jpg",
            selfie_desafio="nkata-id/selfies/desafio.jpg",
            vivacidade_confirmada=True,
            verificacoes_imagem={
                "bi_frente": {"accepted": True, "score": 94, "messages": []},
                "bi_verso": {"accepted": True, "score": 92, "messages": []},
                "selfie_ao_vivo": {"accepted": True, "score": 96, "messages": []},
                "selfie_desafio": {"accepted": True, "score": 95, "messages": []},
            },
            sinais_risco={
                "documento_reutilizado": False,
                "sequencia_ao_vivo": True,
                "selfies_diferentes": True,
                "comparacao_facial_disponivel": False,
            },
        )
        self.client.force_authenticate(self.staff)

        response = self.client.get(
            reverse(
                "entradas_api:admin_access_detail",
                kwargs={"pedido_id": pending.id},
            )
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data["profile_media"]), 4)
        self.assertEqual(len(response.data["identity_media"]), 1)
        self.assertTrue(all(item["available"] for item in response.data["identity_media"]))
        self.assertEqual(response.data["identity"]["id"], verification.id)
        self.assertEqual(response.data["identity"]["status"], "REVISAO")
        self.assertTrue(response.data["identity"]["liveness_confirmed"])
        self.assertNotIn("documento_sha256", response.data["identity"])

    def test_approving_reviewed_nkata_id_approves_identity_and_request(self):
        pending = create_request("decisao@nkata.test", status="EM_ANALISE")
        verification = VerificacaoIdentidadeNKATA.objects.create(
            pedido=pending,
            email_hash="b" * 64,
            idade_declarada=pending.idade,
            aceita_biometria=True,
            desafio_selfie="Vire o rosto.",
            status="REVISAO",
            bi_frente="nkata-id/documentos/frente.jpg",
            bi_verso="nkata-id/documentos/verso.jpg",
            selfie_ao_vivo="nkata-id/selfies/frontal.jpg",
            selfie_desafio="nkata-id/selfies/desafio.jpg",
        )
        self.client.force_authenticate(self.staff)

        response = self.client.post(
            reverse("entradas_api:admin_action"),
            {"resource": "access", "action": "approve", "id": pending.id, "document_number": "110100000001A"},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        pending.refresh_from_db()
        verification.refresh_from_db()
        self.assertEqual(pending.status, "APROVADO")
        self.assertEqual(verification.status, "APROVADA")
        self.assertEqual(verification.decisao_origem, "HUMANA")
        self.assertEqual(verification.analisado_por, self.staff)

    def test_incomplete_nkata_id_cannot_be_approved(self):
        pending = create_request("incompleto@nkata.test", status="PENDENTE")
        VerificacaoIdentidadeNKATA.objects.create(
            pedido=pending,
            email_hash="c" * 64,
            idade_declarada=pending.idade,
            aceita_biometria=True,
            desafio_selfie="Vire o rosto.",
            status="REVISAO",
        )
        self.client.force_authenticate(self.staff)

        response = self.client.post(
            reverse("entradas_api:admin_action"),
            {"resource": "access", "action": "approve", "id": pending.id, "document_number": "110100000001A"},
            format="json",
        )

        self.assertEqual(response.status_code, 400)
        pending.refresh_from_db()
        self.assertEqual(pending.status, "PENDENTE")

    def test_rejection_requires_an_internal_reason(self):
        pending = create_request("motivo@nkata.test", status="EM_ANALISE")
        self.client.force_authenticate(self.staff)
        response = self.client.post(
            reverse("entradas_api:admin_action"),
            {"resource": "access", "action": "reject", "id": pending.id},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
        pending.refresh_from_db()
        self.assertEqual(pending.status, "EM_ANALISE")

    def test_requesting_new_captures_resets_identity_safely(self):
        reason = "A selfie está desfocada; repetir todas as capturas."
        pending = create_request("repetir@nkata.test", status="EM_ANALISE")
        verification = VerificacaoIdentidadeNKATA.objects.create(
            pedido=pending,
            email_hash="e" * 64,
            idade_declarada=pending.idade,
            aceita_biometria=True,
            desafio_selfie="Vire o rosto.",
            status="REVISAO",
            bi_frente="nkata-id/documentos/frente.jpg",
            bi_verso="nkata-id/documentos/verso.jpg",
            selfie_ao_vivo="nkata-id/selfies/frontal.jpg",
            selfie_desafio="nkata-id/selfies/desafio.jpg",
            vivacidade_confirmada=True,
            pontuacao_risco=35,
        )
        self.client.force_authenticate(self.staff)

        response = self.client.post(
            reverse("entradas_api:admin_action"),
            {
                "resource": "access",
                "action": "correction",
                "id": pending.id,
                "note": reason,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        pending.refresh_from_db()
        verification.refresh_from_db()
        self.assertEqual(pending.status, "PRECISA_CORRIGIR")
        self.assertEqual(verification.status, "REJEITADA")
        self.assertTrue(verification.capturas_completas)
        self.assertTrue(verification.bi_frente)
        self.assertTrue(verification.selfie_ao_vivo)
        self.assertEqual(verification.pontuacao_risco, 35)
        self.assertEqual(verification.analisado_por, self.staff)
        self.assertEqual(verification.nota_interna, reason)

    def test_questionnaire_link_is_exposed_only_for_approved_pending_response(self):
        waiting = create_request("aguarda@nkata.test", status="APROVADO")
        pending = create_request("pendente@nkata.test", status="PENDENTE")
        self.client.force_authenticate(self.staff)

        response = self.client.get(
            reverse("entradas_api:admin_list"),
            {"section": "access"},
        )

        self.assertEqual(response.status_code, 200)
        rows = {item["email"]: item for item in response.data["results"]}
        self.assertEqual(
            rows[waiting.email]["questionnaire_path"],
            f"/questionario/{waiting.token}/",
        )
        self.assertEqual(rows[pending.email]["questionnaire_path"], "")
        self.assertEqual(
            rows[self.request_record.email]["questionnaire_path"],
            "",
        )

    def test_approved_request_with_identity_in_review_stays_in_work_queue(self):
        waiting = create_request("revisao-antiga@nkata.test", status="APROVADO")
        VerificacaoIdentidadeNKATA.objects.create(
            pedido=waiting,
            email_hash="f" * 64,
            idade_declarada=waiting.idade,
            aceita_biometria=True,
            desafio_selfie="Olhe para a câmara.",
            status="REVISAO",
            bi_frente="nkata-id/documentos/frente.jpg",
            bi_verso="nkata-id/documentos/verso.jpg",
            selfie_ao_vivo="nkata-id/selfies/frontal.jpg",
            selfie_desafio="nkata-id/selfies/desafio.jpg",
        )
        self.client.force_authenticate(self.staff)

        summary = self.client.get(reverse("entradas_api:admin_summary"))
        queue = self.client.get(
            reverse("entradas_api:admin_list"),
            {"section": "identity"},
        )
        detail = self.client.get(
            reverse(
                "entradas_api:admin_access_detail",
                kwargs={"pedido_id": waiting.id},
            )
        )

        self.assertEqual(summary.status_code, 200)
        self.assertEqual(summary.data["metrics"]["access_pending"], 0)
        self.assertEqual(summary.data["metrics"]["identity_pending"], 1)
        self.assertEqual(queue.status_code, 200)
        row = next(item for item in queue.data["results"] if item["id"] == waiting.id)
        self.assertEqual(row["display_status"], "EM_ANALISE")
        self.assertEqual(row["display_status_label"], "Verificação de perfil pendente")
        self.assertTrue(row["questionnaire_path"])
        self.assertEqual(detail.data["display_status"], "EM_ANALISE")
        self.assertTrue(detail.data["questionnaire_path"])

    def test_legacy_approval_can_be_revoked_without_changing_entry(self):
        from .identity_models import pedido_tem_identidade_verificada

        item = create_request("legacy-approved@nkata.test", status="APROVADO")
        self.assertTrue(pedido_tem_identidade_verificada(item))
        self.client.force_authenticate(self.staff)
        response = self.client.post(reverse("entradas_api:admin_action"), {
            "resource": "access", "action": "reject_identity", "id": item.pk,
            "note": "Documento requer nova revisão.",
        }, format="json")
        self.assertEqual(response.status_code, 200)
        item.refresh_from_db()
        self.assertEqual(item.status, "APROVADO")
        self.assertFalse(pedido_tem_identidade_verificada(item))

    def test_verified_identity_can_be_reviewed_and_revoked_without_refusing_entry(self):
        item = create_request("identidade-verificada@nkata.test", status="APROVADO")
        item.verificacao_apos_entrada = True
        item.documento_confirmado = True
        item.save(update_fields=["verificacao_apos_entrada", "documento_confirmado"])
        verification = VerificacaoIdentidadeNKATA.objects.create(
            pedido=item, email_hash="a" * 64, idade_declarada=item.idade,
            status="APROVADA", aceita_biometria=True, desafio_selfie="Olhe para a câmara.",
        )
        self.client.force_authenticate(self.staff)
        list_url = reverse("entradas_api:admin_list")
        action_url = reverse("entradas_api:admin_action")
        action = {"resource": "access", "action": "reject_identity", "id": item.pk}
        verified = self.client.get(list_url, {"section": "identity", "status": "VERIFICADAS"})
        self.assertIn(item.pk, [row["id"] for row in verified.data["results"]])
        self.assertEqual(self.client.post(action_url, action, format="json").status_code, 400)
        action["note"] = "Os dados do documento não correspondem."
        self.assertEqual(self.client.post(action_url, action, format="json").status_code, 200)
        item.refresh_from_db()
        verification.refresh_from_db()
        self.assertEqual(item.status, "APROVADO")
        self.assertFalse(item.documento_confirmado)
        self.assertEqual(verification.status, "REJEITADA")
        rejected = self.client.get(list_url, {"section": "identity", "status": "REJEITADAS"})
        self.assertIn(item.pk, [row["id"] for row in rejected.data["results"]])

    def test_staff_can_approve_pending_content(self):
        publication = PublicacaoNKATA.objects.create(
            perfil=self.profile,
            usuario=self.member_user,
            media="posts/2026/08/09/publicacao.jpg",
            tipo_media="IMAGEM",
            legenda="Um bom momento.",
            visibilidade="TODOS",
            moderacao_status="PENDENTE",
        )
        self.client.force_authenticate(self.staff)
        response = self.client.post(
            reverse("entradas_api:admin_action"),
            {
                "resource": "content",
                "content_type": "PUBLICACAO",
                "action": "approve",
                "id": publication.id,
            },
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        publication.refresh_from_db()
        self.assertEqual(publication.moderacao_status, "APROVADO")
        self.assertIsNotNone(publication.moderado_em)

    def test_approving_a_moment_starts_a_fresh_visibility_window(self):
        expired_at = timezone.now() - timedelta(hours=2)
        moment = MomentoNKATA.objects.create(
            perfil=self.profile,
            usuario=self.member_user,
            tipo_media="TEXTO",
            texto="Um momento tranquilo.",
            visibilidade="TODOS",
            moderacao_status="PENDENTE",
            expira_em=expired_at,
        )
        self.client.force_authenticate(self.staff)

        response = self.client.post(
            reverse("entradas_api:admin_action"),
            {
                "resource": "content",
                "content_type": "MOMENTO",
                "action": "approve",
                "id": moment.id,
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        moment.refresh_from_db()
        self.assertEqual(moment.moderacao_status, "APROVADO")
        self.assertGreater(moment.expira_em, timezone.now() + timedelta(hours=23))

    def test_rejecting_content_requires_a_moderation_reason(self):
        publication = PublicacaoNKATA.objects.create(
            perfil=self.profile,
            usuario=self.member_user,
            media="posts/2026/08/09/rejeitar.jpg",
            tipo_media="IMAGEM",
            legenda="Conteúdo para decisão.",
            visibilidade="TODOS",
            moderacao_status="PENDENTE",
        )
        self.client.force_authenticate(self.staff)

        without_reason = self.client.post(
            reverse("entradas_api:admin_action"),
            {
                "resource": "content",
                "content_type": "PUBLICACAO",
                "action": "reject",
                "id": publication.id,
            },
            format="json",
        )
        with_reason = self.client.post(
            reverse("entradas_api:admin_action"),
            {
                "resource": "content",
                "content_type": "PUBLICACAO",
                "action": "reject",
                "id": publication.id,
                "note": "Apresenta contacto pessoal no conteúdo.",
            },
            format="json",
        )

        self.assertEqual(without_reason.status_code, 400)
        self.assertEqual(with_reason.status_code, 200)
        publication.refresh_from_db()
        self.assertEqual(publication.moderacao_status, "REJEITADO")
        self.assertEqual(
            publication.moderacao_motivo,
            "Apresenta contacto pessoal no conteúdo.",
        )

    def test_staff_content_queue_exposes_private_publications_and_moments_for_review(self):
        publication = PublicacaoNKATA.objects.create(
            perfil=self.profile,
            usuario=self.member_user,
            media=SimpleUploadedFile(
                "publicacao-pendente.jpg",
                b"nkata-private-image",
                content_type="image/jpeg",
            ),
            tipo_media="IMAGEM",
            legenda="Publicação que precisa de revisão.",
            visibilidade="TODOS",
            moderacao_status="PENDENTE",
        )
        moment = MomentoNKATA.objects.create(
            perfil=self.profile,
            usuario=self.member_user,
            media=SimpleUploadedFile(
                "momento-pendente.mp4",
                b"nkata-private-video",
                content_type="video/mp4",
            ),
            tipo_media="VIDEO",
            texto="Momento que precisa de revisão.",
            visibilidade="MATCHES",
            moderacao_status="PENDENTE",
        )
        self.addCleanup(publication.media.storage.delete, publication.media.name)
        self.addCleanup(moment.media.storage.delete, moment.media.name)
        self.client.force_authenticate(self.staff)

        queue = self.client.get(
            reverse("entradas_api:admin_list"),
            {"section": "content", "status": "PENDENTE"},
        )

        self.assertEqual(queue.status_code, 200)
        rows = {
            (item["content_type"], item["id"]): item
            for item in queue.data["results"]
        }
        post_row = rows[("PUBLICACAO", publication.id)]
        moment_row = rows[("MOMENTO", moment.id)]
        self.assertEqual(post_row["media_type"], "IMAGEM")
        self.assertEqual(moment_row["media_type"], "VIDEO")
        self.assertEqual(post_row["analysis_status_label"], "Não realizada")
        self.assertIsNotNone(moment_row["expires_at"])

        post_media = self.client.get(post_row["media_url"])
        moment_media = self.client.get(moment_row["media_url"])
        self.assertEqual(post_media.status_code, 200)
        self.assertEqual(moment_media.status_code, 200)
        self.assertEqual(post_media["Cache-Control"], "private, max-age=120")
        self.assertEqual(moment_media["Cache-Control"], "private, max-age=120")
        self.assertEqual(post_media["X-Robots-Tag"], "noindex, noimageindex, noarchive")
        self.assertEqual(moment_media["X-Robots-Tag"], "noindex, noimageindex, noarchive")

        outsider = User.objects.create_user(
            username="outro-membro",
            email="outro@nkata.test",
            password="senha-segura",
        )
        self.client.force_authenticate(outsider)
        self.assertEqual(self.client.get(post_row["media_url"]).status_code, 404)
        self.assertEqual(self.client.get(moment_row["media_url"]).status_code, 404)


class AdminCallPresentationTests(SimpleTestCase):
    def test_connected_call_shows_only_real_connected_duration(self):
        ended_at = timezone.now()
        call = SimpleNamespace(
            estado=ChamadaMatchNKATA.ESTADO_TERMINADA,
            atendida_em=ended_at - timedelta(seconds=18),
            terminada_em=ended_at,
            get_estado_display=lambda: "Terminada",
        )

        self.assertEqual(_admin_call_duration_seconds(call), 18)
        self.assertEqual(_admin_call_status(call), ("TERMINADA", "Terminada"))

    def test_ended_call_without_connection_is_not_presented_as_completed(self):
        call = SimpleNamespace(
            estado=ChamadaMatchNKATA.ESTADO_TERMINADA,
            atendida_em=None,
            terminada_em=timezone.now(),
            get_estado_display=lambda: "Terminada",
        )

        self.assertEqual(_admin_call_duration_seconds(call), 0)
        self.assertEqual(
            _admin_call_status(call),
            ("SEM_ATENDIMENTO", "Sem atendimento"),
        )
