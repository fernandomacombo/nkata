from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("entradas", "0060_envio_momento_credito")]

    operations = [
        migrations.CreateModel(
            name="PerguntaDiariaNKATA",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("data", models.DateField(unique=True)),
                ("pergunta_pt", models.CharField(max_length=300)),
                ("pergunta_en", models.CharField(max_length=300)),
                ("opcoes", models.JSONField(default=list)),
            ],
            options={
                "ordering": ["data"],
                "verbose_name": "Pergunta do dia",
                "verbose_name_plural": "Perguntas do dia",
            },
        ),
        migrations.RemoveConstraint(
            model_name="votoperguntadiaria",
            name="nkata_voto_diario_valido",
        ),
        migrations.AddConstraint(
            model_name="votoperguntadiaria",
            constraint=models.CheckConstraint(
                condition=models.Q(opcao__gte=0, opcao__lte=5),
                name="nkata_voto_diario_valido",
            ),
        ),
    ]
