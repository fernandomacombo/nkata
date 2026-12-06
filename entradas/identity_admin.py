from django.contrib import admin
from django.urls import reverse
from django.utils.html import format_html

from .identity_models import VerificacaoIdentidadeNKATA


@admin.register(VerificacaoIdentidadeNKATA)
class VerificacaoIdentidadeNKATAAdmin(admin.ModelAdmin):
    list_display = (
        "codigo_curto",
        "pedido",
        "status",
        "risco",
        "pontuacao_risco",
        "correspondencia_facial",
        "vivacidade_confirmada",
        "atualizado_em",
    )
    list_filter = (
        "status",
        "risco",
        "decisao_origem",
        "vivacidade_confirmada",
        "criado_em",
    )
    search_fields = (
        "token",
        "pedido__nome_completo",
        "pedido__email",
    )
    readonly_fields = (
        "token",
        "email_hash",
        "bi_frente_preview",
        "bi_verso_preview",
        "selfie_ao_vivo_preview",
        "selfie_desafio_preview",
        "verificacoes_imagem",
        "sinais_risco",
        "criado_em",
        "atualizado_em",
        "consentido_em",
    )
    actions = None

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        # Decisions are centralized in the existing member moderation panel.
        return False

    def has_delete_permission(self, request, obj=None):
        return False
    fieldsets = (
        ("Verificação de perfil", {"fields": (
            "token", "pedido", "status", "etapa_atual", "expira_em",
            "aceita_biometria",
        )}),
        ("Evidências privadas", {"fields": (
            "selfie_ao_vivo_preview",
        )}),
        ("Análise automática", {"fields": (
            "risco", "pontuacao_risco", "provedor_biometrico",
            "correspondencia_facial", "vivacidade_confirmada",
            "verificacoes_imagem", "sinais_risco",
        )}),
        ("Decisão", {"fields": (
            "decisao_origem", "nota_interna", "analisado_por", "analisado_em",
        )}),
        ("Datas e privacidade", {"fields": (
            "email_hash", "consentido_em", "criado_em", "atualizado_em",
        )}),
    )

    def codigo_curto(self, obj):
        return str(obj.token)[:8]

    codigo_curto.short_description = "Código"

    def _preview(self, obj, field_name):
        field = getattr(obj, field_name)
        if not field:
            return "Ainda não enviada"
        url = reverse(
            "entradas_api:nkata_id_media_admin",
            kwargs={"verification_id": obj.pk, "field_name": field_name},
        )
        return format_html(
            '<a href="{0}" target="_blank"><img src="{0}" '
            'style="max-width:260px;max-height:260px;object-fit:cover;'
            'border-radius:14px;border:1px solid #ddd;padding:4px;background:#fff" /></a>',
            url,
        )

    def bi_frente_preview(self, obj):
        return self._preview(obj, "bi_frente")

    def bi_verso_preview(self, obj):
        return self._preview(obj, "bi_verso")

    def selfie_ao_vivo_preview(self, obj):
        return self._preview(obj, "selfie_ao_vivo")

    def selfie_desafio_preview(self, obj):
        return self._preview(obj, "selfie_desafio")

