import json
from datetime import date, timedelta
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from entradas.discovery_api import maputo_today
from entradas.models import PerguntaDiariaNKATA, VotoPerguntaDiaria


class Command(BaseCommand):
    help = "Importa perguntas bilingues para datas futuras sem substituir perguntas ou votos."

    def add_arguments(self, parser):
        parser.add_argument("--start", required=True, help="Primeira data (AAAA-MM-DD), posterior ao dia actual em Maputo.")
        parser.add_argument("--apply", action="store_true", help="Grava na base de dados; sem esta opção apenas valida.")

    @transaction.atomic
    def handle(self, *args, **options):
        try:
            start = date.fromisoformat(options["start"])
        except ValueError as exc:
            raise CommandError("Data inválida.") from exc
        if start <= maputo_today():
            raise CommandError("A data inicial deve ser posterior ao dia actual em Maputo.")
        path = Path(__file__).resolve().parents[2] / "daily_question_bank.json"
        rows = json.loads(path.read_text(encoding="utf-8"))
        seen = {"pt": set(), "en": set()}
        for row in rows:
            question, choices = row["question"], row["options"]
            if not 2 <= len(choices) <= 6:
                raise CommandError("Cada pergunta deve ter entre 2 e 6 opções.")
            for lang in ("pt", "en"):
                value = question[lang].strip()
                key = value.casefold()
                if not value or len(value) > 300 or key in seen[lang]:
                    raise CommandError(f"Pergunta inválida ou duplicada: {value}")
                seen[lang].add(key)
                answers = [choice[lang].strip().casefold() for choice in choices]
                if any(not answer for answer in answers) or len(set(answers)) != len(answers):
                    raise CommandError(f"Opções inválidas: {value}")
        if len(rows) < 365:
            raise CommandError(f"Banco incompleto: {len(rows)} perguntas; mínimo 365.")
        end = start + timedelta(days=len(rows) - 1)
        if VotoPerguntaDiaria.objects.filter(data__range=(start, end)).exists():
            raise CommandError("Existem votos no intervalo. Nenhuma pergunta foi alterada.")
        existing = dict((item.data, item) for item in PerguntaDiariaNKATA.objects.filter(data__range=(start, end)))
        pending = []
        for index, row in enumerate(rows):
            day = start + timedelta(days=index)
            fields = dict(pergunta_pt=row["question"]["pt"], pergunta_en=row["question"]["en"], opcoes=row["options"])
            if day in existing:
                if any(getattr(existing[day], key) != value for key, value in fields.items()):
                    raise CommandError(f"Já existe uma pergunta diferente em {day}. Importação cancelada.")
                continue
            pending.append(PerguntaDiariaNKATA(data=day, **fields))
        if options["apply"]:
            PerguntaDiariaNKATA.objects.bulk_create(pending)
        self.stdout.write(self.style.SUCCESS(
            f"{'Importadas' if options['apply'] else 'Validadas'}: {len(pending)}; existentes: {len(existing)}; intervalo: {start} a {end}."
        ))
