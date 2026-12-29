from dataclasses import replace
from datetime import date
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.http import Http404
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from facts.models import Fact, Selection
from facts.services import append_version, change_fact, get_selected_facts
from workspace.models import Job, Resume, SearchIntent, SourceGate, SourceRun
from .jobs import CACHE
from .refresh import ingest
from .source import SOURCE, SOURCES, posting


class ReferenceTests(TestCase):
    def test_derived_filter_reparse_keeps_version_and_reference(self):
        policy = replace(SOURCES[SOURCE], review_by=date.max)
        self.enterContext(patch.dict(SOURCES, {SOURCE: policy}))
        user = get_user_model().objects.create_user("owner")
        resume = Resume.objects.create(user=user, title="合成简历").versions.create(number=1, text="SQL")
        fact = Fact.objects.create(source=resume, origin="manual")
        fact_version = append_version(fact, "skill", "SQL", action="confirm")
        intent = SearchIntent.objects.create(user=user, description="合成", conditions={})
        run = SourceRun.objects.create(intent=intent, source=SOURCE)
        raw = {
            "id": "101",
            "webpage_url": "https://arbetsformedlingen.se/platsbanken/annonser/101",
            "headline": "合成分析岗", "employer": {"name": "合成星河"},
            "description": {"text": "要求每周至少四天，每周至少三天。"},
            "workplace_address": {"municipality": "Lund"},
            "workplace_model": {"label": "Hybridarbete"},
            "salary_description": None, "source_type": "VIA_JOBPOSTING",
        }
        old = posting(raw)
        old["version"]["metadata"].update(days=3, days_quote=raw["description"]["text"])
        now = timezone.now()
        ingest(run, [old], now)
        job = Job.objects.get(user=user, source=SOURCE)
        version = job.versions.get()
        change_fact(user, fact.pk, fact_version.pk, "select",
                    {"resume": resume.pk, "jd": version.pk})
        self.assertEqual(version.metadata["days"], 3)
        self.assertEqual(get_selected_facts(user, resume.pk, version.pk)[0]["fact_version_id"],
                         fact_version.pk)

        ingest(run, [posting(raw)], now)
        version.refresh_from_db()
        self.assertEqual((Job.objects.count(), job.versions.count()), (1, 1))
        self.assertNotIn("days", version.metadata)
        self.assertEqual((run.batches, run.progress["new"], run.progress["changed"]), (2, 0, 0))
        self.assertEqual(get_selected_facts(user, resume.pk, version.pk)[0]["fact_version_id"],
                         fact_version.pk)

        ingest(run, [posting(raw)], now)
        self.assertEqual((job.versions.count(), job.versions.get().pk), (1, version.pk))
        self.assertEqual(run.batches, 3)

        raw["description"]["text"] = "要求 SQL，每周至少四天。"
        ingest(run, [posting(raw)], now)
        latest = job.versions.first()
        self.assertEqual((job.versions.count(), latest.number, latest.text, latest.metadata["days"]),
                         (2, 2, raw["description"]["text"], 4))
        self.assertEqual((run.progress["new"], run.progress["changed"]), (0, 1))
        self.assertRaises(Http404, get_selected_facts, user, resume.pk, version.pk)

    def test_unavailable_source_removed_from_choices_and_history(self):
        policy = replace(SOURCES[SOURCE], review_by=date.max)
        self.enterContext(patch.dict(SOURCES, {SOURCE: policy}))
        user = get_user_model().objects.create_user("owner")
        self.client.force_login(user)
        resume = Resume.objects.create(user=user, title="合成简历").versions.create(number=1, text="SQL")
        job = Job.objects.create(user=user, source=SOURCE, external_id="1", verified_at=timezone.now())
        jd = job.versions.create(number=1, title="受限标题", company="受限公司", text="受限原文")
        Job.objects.create(user=user).versions.create(number=1, title="合成手贴", company="手贴", text="JD")
        fact = Fact.objects.create(source=resume, origin="manual")
        version = append_version(fact, "skill", "SQL", action="confirm")
        url = reverse("facts:detail", args=[fact.pk])
        data = {"resume": resume.pk, "jd": jd.pk}
        self.assertEqual(get_selected_facts(user, resume.pk, jd.pk), [])
        change_fact(user, fact.pk, version.pk, "select", data)
        self.assertEqual(get_selected_facts(user, resume.pk, jd.pk)[0]["fact_version_id"], version.pk)
        page = self.client.get(url)
        self.assertContains(page, "受限标题", count=2)
        for href in ("/facts/", "/discover/"):
            self.assertContains(page, f'href="{href}"')
        gate = SourceGate.objects.create(source=SOURCE)
        for reason in ("expired", "stale", "paused", "analysis", "display", "store"):
            with self.subTest(reason=reason):
                job.expires_at = timezone.now() if reason == "expired" else None
                job.verified_at = timezone.now() - CACHE if reason == "stale" else timezone.now()
                job.save()
                gate.paused = reason == "paused"
                gate.save()
                SOURCES[SOURCE] = replace(policy, purposes=policy.purposes - {reason})
                page = self.client.get(url)
                self.assertContains(page, "引用不可用")
                self.assertContains(page, "合成手贴")
                for value in ("受限标题", "受限公司", "受限原文", "已选用"):
                    self.assertNotContains(page, value)
                self.assertRaises(Http404, get_selected_facts, user, resume.pk, jd.pk)
                self.assertRaises(Http404, change_fact, user, fact.pk, version.pk, "select", data)
        reference = Selection.objects.get()
        second = Resume.objects.create(user=user, title="另一稿").versions.create(number=1, text="SQL")
        self.client.post(url, {"action": "select", "jd": jd.pk, "version": version.pk, "resume": second.pk})
        self.assertEqual(Selection.objects.count(), 1)
        job.versions.create(number=2, title="新版标题", company="受限公司", text="新版原文")
        SOURCES[SOURCE] = policy
        page = self.client.get(url)
        self.assertContains(page, "受限标题", count=1)
        self.assertContains(page, "简历或 JD 已换版")
        gate.paused = True
        gate.save()
        page = self.client.get(url)
        for value in ("受限标题", "受限公司", "受限原文", "新版标题", "新版原文"):
            self.assertNotContains(page, value)
        self.assertContains(page, "取消选用")
        self.client.post(url, {"action": "remove", "version": version.pk, "reference": reference.pk})
        self.assertFalse(Selection.objects.exists())
