from datetime import date, datetime, timedelta, timezone as utc_timezone
from unittest.mock import patch
from io import StringIO
from django.core.management import call_command
from django.core.management.base import CommandError

from django.test import TestCase
from django.utils import timezone

from .models import AcaoPerfil, QuestionarioEntrada, PerguntaDiariaNKATA, VotoPerguntaDiaria
from .discovery_api import QUESTIONS, maputo_today, question_on


class MaputoClockTests(TestCase):
    def test_actual_timezone_boundary(self):
        for hour, minute, expected in [(21, 59, date(2027, 1, 1)), (22, 0, date(2027, 1, 2))]:
            with patch("entradas.discovery_api.timezone.now", return_value=datetime(2027, 1, 1, hour, minute, tzinfo=utc_timezone.utc)):
                self.assertEqual(maputo_today(), expected)
from .test_governance_rules import create_member


class DiscoveryTests(TestCase):
    def setUp(self):
        self.member, self.profile = create_member()
        self.client.force_login(self.member)

    def test_suggestions_rank_preferences_and_respect_blocks(self):
        QuestionarioEntrada.objects.create(
            pedido=self.profile.pedido,
            cidade_preferida="Mápúto",
            faixa_etaria_preferida="29 a 35 anos",
        )
        _, weaker = create_member("far@example.test")
        weaker.cidade = "Beira"
        weaker.save(update_fields=["cidade"])
        _, preferred = create_member("preferred@example.test")
        blocked_user, _ = create_member("blocked@example.test")
        AcaoPerfil.objects.create(usuario=blocked_user, perfil=self.profile, tipo="BLOQUEIO")
        response = self.client.get("/api/descoberta/sugestoes/")
        self.assertEqual(response.status_code, 200)
        results = response.json()["results"]
        self.assertEqual([item["id"] for item in results], [preferred.pk, weaker.pk])
        self.assertEqual(results[0]["reasons"], ["same_goal", "preferred_city", "preferred_age"])
        self.assertNotIn("email", results[0])
        self.assertIn("no-store", response["Cache-Control"])

    def test_poll_only_shows_totals_after_vote_and_keeps_first_choice(self):
        url = "/api/descoberta/pergunta/"
        today = maputo_today()
        response = self.client.get(url)
        self.assertIsNone(response.json()["counts"])
        stale = self.client.post(url, {"date": (today - timedelta(days=1)).isoformat(), "option": 1}, content_type="application/json")
        self.assertEqual(stale.status_code, 409)

        for option in (0, 1):
            response = self.client.post(url, {"date": today.isoformat(), "option": option}, content_type="application/json")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["choice"], 0)
            self.assertEqual(response.json()["counts"], [1, 0])

        other, _ = create_member("another-voter@example.test")
        self.client.force_login(other)
        self.assertIsNone(self.client.get(url).json()["counts"])

    def test_shared_question_and_participant_privacy(self):
        voter, voter_profile = create_member("visible-voter@example.test")
        url = "/api/descoberta/pergunta/"
        day = maputo_today().isoformat()
        self.client.force_login(voter)
        vote = self.client.post(url, {"date": day, "option": 0, "show_participation": True}, content_type="application/json")
        self.assertEqual(vote.status_code, 200)
        self.client.force_login(self.member)
        data = self.client.get(url).json()
        self.assertEqual([p["id"] for p in data["participants"]], [voter_profile.pk])
        self.assertEqual(set(data["participants"][0]), {"id", "name", "photo"})
        self.client.post(url, {"date": day, "option": 1}, content_type="application/json")
        self.client.force_login(voter)
        self.assertEqual(self.client.get(url).json()["participants"], [])
        AcaoPerfil.objects.create(usuario=self.member, perfil=voter_profile, tipo="BLOQUEIO")
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(url).json()["participants"], [])
        self.client.logout()
        shared = self.client.get(f"/pergunta-do-dia/{day}/")
        self.assertContains(shared, data["question"]["pt"])
        self.assertNotContains(shared, "visible-voter@example.test")

    def schedule(self, day, title):
        return PerguntaDiariaNKATA.objects.create(
            data=day, pergunta_pt=title, pergunta_en="EN " + title,
            opcoes=[{"pt": f"Opção {i}", "en": f"Option {i}"} for i in range(6)],
        )

    def test_six_options_and_invalid_vote(self):
        day = maputo_today()
        self.schedule(day, "Pergunta programada")
        url = "/api/descoberta/pergunta/"
        self.assertEqual(len(self.client.get(url).json()["options"]), 6)
        for invalid in (-1, 6, True, "5"):
            response = self.client.post(url, {"date": day.isoformat(), "option": invalid}, content_type="application/json")
            self.assertEqual(response.status_code, 400)
        for choice in (5, 0):
            response = self.client.post(url, {"date": day.isoformat(), "option": choice}, content_type="application/json")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["choice"], 5)
            self.assertEqual(response.json()["counts"], [0, 0, 0, 0, 0, 1])
        self.assertEqual(VotoPerguntaDiaria.objects.filter(data=day, usuario=self.member).count(), 1)

    def test_maputo_midnight_switch_and_preserve_previous_vote(self):
        first = date(2027, 1, 1)
        second = first + timedelta(days=1)
        self.schedule(first, "Primeira pergunta")
        self.schedule(second, "Segunda pergunta")
        url = "/api/descoberta/pergunta/"
        with patch("entradas.discovery_api.maputo_today", return_value=first):
            before = self.client.get(url).json()
            self.assertEqual(before["date"], first.isoformat())
            self.assertEqual(before["next_refresh_at"], "2027-01-02T00:00:00+02:00")
            self.assertEqual(self.client.post(url, {"date": first.isoformat(), "option": 5}, content_type="application/json").status_code, 200)
        with patch("entradas.discovery_api.maputo_today", return_value=second):
            after = self.client.get(url).json()
            self.assertEqual(after["date"], second.isoformat())
            self.assertEqual(after["question"]["pt"], "Segunda pergunta")
            self.assertIsNone(after["choice"])
            self.assertIsNone(after["counts"])
            self.assertEqual(self.client.post(url, {"date": first.isoformat(), "option": 0}, content_type="application/json").status_code, 409)
            self.assertEqual(VotoPerguntaDiaria.objects.get(data=first, usuario=self.member).opcao, 5)

    def test_historical_fallback_unchanged(self):
        day = date(2026, 11, 23)
        VotoPerguntaDiaria.objects.create(data=day, usuario=self.member, opcao=1)
        self.assertEqual(question_on(day), QUESTIONS[2])
        self.assertEqual(VotoPerguntaDiaria.objects.get(data=day, usuario=self.member).opcao, 1)

    def test_import_dry_run_and_idempotency(self):
        start = maputo_today() + timedelta(days=1)
        out = StringIO()
        call_command("importar_perguntas_diarias", start=start.isoformat(), stdout=out)
        self.assertEqual(PerguntaDiariaNKATA.objects.count(), 0)
        call_command("importar_perguntas_diarias", start=start.isoformat(), apply=True, stdout=out)
        self.assertEqual(PerguntaDiariaNKATA.objects.count(), 365)
        call_command("importar_perguntas_diarias", start=start.isoformat(), apply=True, stdout=out)
        self.assertEqual(PerguntaDiariaNKATA.objects.count(), 365)
        with self.assertRaises(CommandError):
            call_command("importar_perguntas_diarias", start=maputo_today().isoformat(), apply=True, stdout=out)

    def test_import_rejects_conflict_without_partial_writes(self):
        start = maputo_today() + timedelta(days=1)
        self.schedule(start + timedelta(days=2), "Pergunta existente")
        with self.assertRaises(CommandError):
            call_command("importar_perguntas_diarias", start=start.isoformat(), apply=True, stdout=StringIO())
        self.assertEqual(PerguntaDiariaNKATA.objects.count(), 1)
