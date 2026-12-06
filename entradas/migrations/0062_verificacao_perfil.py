from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("entradas", "0061_perguntas_diarias")]
    operations = [
        migrations.AlterField(
            model_name="verificacaoidentidadenkata",
            name="etapa_atual",
            field=models.CharField(default="selfie_ao_vivo", max_length=24),
        ),
        migrations.AlterField(
            model_name="verificacaoidentidadenkata",
            name="status",
            field=models.CharField(
                max_length=16, default="INICIADA", db_index=True,
                choices=[
                    ("INICIADA", "Iniciada"),
                    ("EM_CAPTURA", "Em captura"),
                    ("A_ANALISAR", "A analisar"),
                    ("APROVADA", "Aprovada"),
                    ("REVISAO", "Revisão humana necessária"),
                    ("REPETIR", "Nova captura necessária"),
                    ("REJEITADA", "Rejeitada"),
                    ("EXPIRADA", "Expirada"),
                ],
            ),
        ),
    ]
