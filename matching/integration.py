"""Explicit M4 input-contract checks on the combined M2 + M3 tree (synthetic data only)."""
import re
from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.http import Http404
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from facts.models import Fact, Selection as FactSelection
from facts.services import append_version, change_fact, get_selected_facts
from workspace.discovery.jobs import available_job_versions, get_job_snapshot
from workspace.discovery.refresh import refresh
from workspace.discovery.source import Policy, PURPOSES, SOURCES
from workspace.models import Job, Resume, SearchIntent, SourceGate, SourceRun

from .inputs import InputUnavailable, Selection, read_inputs
from .samples import FEED, J1, J2, JD, MANUAL, RESUME, SUPPLEMENT, fact_sample, job_sample


class CombinedCase(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="synthetic")
        self.client.force_login(self.user)
        self.source = Resume.objects.create(user=self.user, title="source").versions.create(
            number=1, text=RESUME)
        self.resume = self.new_target()
        self.version = self.confirm(self.source)
        response = self.client.post(reverse("new_job"), MANUAL)
        self.assertEqual(response.status_code, 302)
        self.manual = Job.objects.get(user=self.user).versions.get()
        self.j2 = self.select(self.manual)

        def search(topic):
            self.assertEqual(topic, "data")
            return [{"external_id": "7", "expires_at": None,
                     "version": FEED | {"metadata": {"channel": "synthetic"}}}]

        self.policy = Policy(PURPOSES, timezone.localdate() + timedelta(days=1), search)
        self.enterContext(patch.dict(SOURCES, {"fixture": self.policy}, clear=True))
        intent = SearchIntent.objects.create(user=self.user, description="data",
                                             conditions={"topic": "data"})
        run = SourceRun.objects.create(intent=intent, source="fixture")
        refresh(run.pk)
        self.feed = run.matches.get().versions.get()
        self.j1 = self.select(self.feed)

    def new_target(self):
        return Resume.objects.create(user=self.user, title="target").versions.create(
            number=1, text=RESUME)

    def confirm(self, source, manual=False):
        fact = Fact.objects.create(source=source, origin="manual" if manual else "local",
                                   line=None if manual else 1)
        draft = append_version(fact, "contribution" if manual else "skill",
                               SUPPLEMENT if manual else RESUME)
        change_fact(self.user, fact.pk, draft.pk, "confirm", {})
        return fact.versions.first()

    def select(self, jd):
        change_fact(self.user, self.version.fact_id, self.version.pk, "select",
                    {"resume": self.resume.pk, "jd": jd.pk})
        return Selection(jd.record_id, jd.pk, self.resume.pk, frozenset({self.version.pk}))


class VisibilityTests(CombinedCase):
    """Separate gate for M3 selectors, service writes and historical references."""

    def visibility(self):
        response = self.client.get(reverse("facts:detail", args=[self.version.fact_id]))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        options = dict(response.context["select"].fields["jd"].choices)
        history = "".join(re.findall(r"<article>.*?</article>", html, re.S))
        return {
            "option": self.feed.pk in options,
            "history_title": FEED["title"] in history,
            "history_company": FEED["company"] in history,
            "page_title": FEED["title"] in html,
            "page_company": FEED["company"] in html,
            "page_jd": JD in html,
            "manual": self.manual.pk in options and MANUAL["title"] in history,
        }

    def test_display_revoked(self):
        before = self.visibility()
        self.assertTrue(before["option"] and before["history_title"] and before["manual"])
        SOURCES["fixture"] = replace(self.policy, purposes=PURPOSES - {"display"})
        self.assertFalse(available_job_versions(self.user).filter(pk=self.feed.pk).exists())
        with self.assertRaises(Http404):
            get_job_snapshot(self.user, self.feed.record_id, self.feed.pk)
        with self.assertRaises(InputUnavailable):
            read_inputs(self.user, self.j1)
        response = self.client.get(reverse("job", args=[self.feed.record_id]))
        self.assertEqual(response.status_code, 404)
        self.assertFalse(any(s.encode() in response.content for s in FEED.values()))
        actual = self.visibility()
        self.assertEqual(actual, {k: k == "manual" for k in actual})

    def test_previous_revision_after_pause(self):
        self.feed.record.versions.create(number=2, **MANUAL)
        self.assertTrue(self.visibility()["history_title"])
        SourceGate.objects.filter(source="fixture").update(paused=True)
        actual = self.visibility()
        self.assertEqual(actual, {k: k == "manual" for k in actual})

    def test_stale_selection_post_and_service(self):
        SOURCES["fixture"] = replace(self.policy, purposes=PURPOSES - {"store"})
        data = {"resume": self.new_target().pk, "jd": self.feed.pk}
        version = self.version
        response = self.client.post(
            reverse("facts:detail", args=[version.fact_id]),
            data | {"action": "select", "version": version.pk},
        )

        def saved():
            return FactSelection.objects.filter(version=version, **data).exists()

        posted = saved()
        try:
            change_fact(self.user, version.fact_id, version.pk, "select", data)
        except Http404:
            rejected = True
        else:
            rejected = False
        self.assertEqual(
            {
                "status": response.status_code,
                "posted": posted,
                "service_rejected": rejected,
                "saved": saved(),
            },
            {
                "status": 404 if response.status_code == 404 else 200,
                "posted": False,
                "service_rejected": True,
                "saved": False,
            },
        )


class InputTests(CombinedCase):
    def test_same_evidence_on_two_independently_selected_entries(self):
        manual = read_inputs(self.user, self.j2)
        automatic = read_inputs(self.user, self.j1)
        self.assertEqual(
            (manual.job["source"], manual.job["status"], manual.job["link"]),
            ("用户提供", "外部未核验", None),
        )
        self.assertEqual(
            (
                automatic.job["source"],
                automatic.job["source_id"],
                automatic.job["source_time"],
            ),
            ("fixture", "7", None),
        )
        self.assertIsNotNone(automatic.job["verified_at"])
        self.assertIsNotNone(automatic.job["fetched_at"])
        for inputs, sample in ((manual, J2), (automatic, J1)):
            self.assertEqual(inputs.job.keys(), job_sample(sample).keys())
            self.assertEqual(inputs.job["text"], JD)
            self.assertEqual(inputs.resume_text, RESUME)
            (fact,) = inputs.facts
            self.assertEqual(fact.keys(), fact_sample(sample).keys())
            self.assertEqual(
                (fact["fact_version_id"], fact["resume_version_id"], fact["line"]),
                (self.version.pk, self.source.pk, 1),
            )
            self.assertEqual(fact["target_resume_version_id"], self.resume.pk)
            self.assertEqual(fact["jd_version_id"], inputs.job["jd_version_id"])
            self.assertNotIn("quote", fact)
        with self.assertRaises(InputUnavailable):
            read_inputs(self.user, self.j2, expected=automatic.binding)

    def test_withdraw_one_selection_and_reselect(self):
        binding = read_inputs(self.user, self.j2).binding
        reference = FactSelection.objects.get(jd=self.manual)
        response = self.client.post(
            reverse("facts:detail", args=[self.version.fact_id]),
            {
                "action": "remove",
                "version": self.version.pk,
                "reference": reference.pk,
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(FactSelection.objects.filter(pk=reference.pk).exists())
        with self.assertRaises(InputUnavailable):
            read_inputs(self.user, self.j2, expected=binding)
        self.assertFalse(
            read_inputs(self.user, replace(self.j2, fact_version_ids=frozenset())).facts
        )
        self.assertEqual(len(read_inputs(self.user, self.j1).facts), 1)
        self.assertEqual(read_inputs(self.user, self.select(self.manual)).binding, binding)

    def test_account_and_relationships(self):
        other = get_user_model().objects.create_user(username="other")
        foreign = Resume.objects.create(user=other, title="other").versions.create(
            number=1, text=RESUME
        )
        fact = Fact.objects.create(source=foreign, origin="manual")
        private = append_version(fact, "skill", RESUME, "confirm")
        for user, selection in (
            (other, self.j1),
            (other, self.j2),
            (self.user, replace(self.j1, job_id=self.manual.record_id)),
            (self.user, replace(self.j1, resume_version_id=foreign.pk)),
            (self.user, replace(self.j1, fact_version_ids=frozenset({private.pk}))),
            (self.user, replace(self.j1, resume_version_id=self.new_target().pk)),
        ):
            with self.subTest(selection=selection), self.assertRaises(InputUnavailable):
                read_inputs(user, selection)
        self.client.force_login(other)
        response = self.client.get(reverse("facts:detail", args=[self.version.fact_id]))
        self.assertEqual(response.status_code, 404)
        self.assertFalse(
            any(s.encode() in response.content for s in (*FEED.values(), RESUME))
        )

    def test_permission_recheck_and_recovery(self):
        binding = read_inputs(self.user, self.j1).binding
        for purpose in ("display", "store", "analysis"):
            SOURCES["fixture"] = replace(self.policy, purposes=PURPOSES - {purpose})
            with self.subTest(missing=purpose), self.assertRaises(InputUnavailable):
                read_inputs(self.user, self.j1, expected=binding)
        SOURCES["fixture"] = replace(self.policy, review_by=timezone.localdate())
        with self.assertRaises(InputUnavailable):
            read_inputs(self.user, self.j1)
        SOURCES["fixture"] = self.policy
        SourceGate.objects.filter(source="fixture").update(paused=True)
        with self.assertRaises(InputUnavailable):
            read_inputs(self.user, self.j1)
        self.assertEqual(read_inputs(self.user, self.j2).job["source_type"], "manual")
        SourceGate.objects.filter(source="fixture").update(paused=False)
        self.assertEqual(
            read_inputs(self.user, self.j1, expected=binding).binding,
            binding,
        )

    def test_expiry_and_old_verification(self):
        binding = read_inputs(self.user, self.j1).binding
        feed = self.feed.record
        feed.expires_at = timezone.now()
        feed.save()
        with self.assertRaises(InputUnavailable):
            read_inputs(self.user, self.j1, expected=binding)
        feed.expires_at = None
        feed.verified_at = timezone.now() - timedelta(hours=24)
        feed.save()
        with self.assertRaises(InputUnavailable):
            read_inputs(self.user, self.j1, expected=binding)

    def test_new_jd_and_resume_require_fresh_selection(self):
        newer = self.manual.record.versions.create(number=2, **MANUAL)
        with self.assertRaises(InputUnavailable):
            read_inputs(self.user, self.j2)
        with self.assertRaises(InputUnavailable):
            read_inputs(self.user, replace(self.j2, jd_version_id=newer.pk))
        self.assertEqual(
            read_inputs(self.user, self.select(newer)).job["jd_version_id"],
            newer.pk,
        )
        latest = self.resume.record.versions.create(number=2, text=RESUME)
        with self.assertRaises(InputUnavailable):
            read_inputs(self.user, self.j1)
        with self.assertRaises(InputUnavailable):
            read_inputs(self.user, replace(self.j1, resume_version_id=latest.pk))

    def test_extra_draft_confirmation_and_withdrawal(self):
        binding = read_inputs(self.user, self.j2).binding
        extra = self.confirm(self.source, manual=True)
        draft = extra.fact.versions.get(number=1)
        for version in (draft, extra):
            with self.assertRaises(InputUnavailable):
                read_inputs(
                    self.user,
                    replace(
                        self.j2,
                        fact_version_ids=frozenset({self.version.pk, version.pk}),
                    ),
                )
        change_fact(
            self.user,
            extra.fact_id,
            extra.pk,
            "select",
            {"resume": self.resume.pk, "jd": self.manual.pk},
        )
        with self.assertRaises(InputUnavailable):
            read_inputs(self.user, self.j2, expected=binding)
        both = replace(
            self.j2,
            fact_version_ids=frozenset({self.version.pk, extra.pk}),
        )
        values = read_inputs(self.user, both)
        supplement = next(
            f for f in values.facts if f["fact_version_id"] == extra.pk
        )
        self.assertIsNone(supplement["line"])
        self.assertEqual(supplement["text"], SUPPLEMENT)
        self.assertEqual(len(read_inputs(self.user, self.j1).facts), 1)
        change_fact(self.user, extra.fact_id, extra.pk, "withdraw", {})
        with self.assertRaises(InputUnavailable):
            read_inputs(self.user, both, expected=values.binding)
        self.assertEqual(len(read_inputs(self.user, self.j2).facts), 1)

    def test_reconfirmation_does_not_replace_or_reselect_old_fact(self):
        version = self.version
        change_fact(
            self.user,
            version.fact_id,
            version.pk,
            "edit",
            {"category": "skill", "text": RESUME},
        )
        edited = version.fact.versions.first()
        change_fact(self.user, version.fact_id, edited.pk, "confirm", {})
        self.version = version.fact.versions.first()
        with self.assertRaises(InputUnavailable):
            read_inputs(self.user, self.j1)
        self.assertFalse(get_selected_facts(self.user, self.resume.pk, self.feed.pk))
        updated = self.select(self.feed)
        self.assertNotEqual(updated, self.j1)
        self.assertEqual(
            read_inputs(self.user, updated).facts[0]["fact_version_id"],
            self.version.pk,
        )

    def test_cancel_unavailable_history_without_unmasking_it(self):
        ref = FactSelection.objects.get(jd=self.feed)
        self.feed.record.versions.create(number=2, **FEED)
        SourceGate.objects.filter(source="fixture").update(paused=True)
        url = reverse("facts:detail", args=[self.version.fact_id])
        with self.assertRaises(Http404):
            get_selected_facts(self.user, self.resume.pk, self.feed.pk)
        before = self.client.get(url)
        self.assertTrue(f'name="reference" value="{ref.pk}"'.encode() in before.content)
        response = self.client.post(
            url,
            {
                "action": "remove",
                "version": self.version.pk,
                "reference": ref.pk,
            },
            follow=True,
        )
        for page in (before, response):
            self.assertEqual(page.status_code, 200)
            self.assertFalse(
                any(s.encode() in page.content for s in FEED.values())
            )
        self.assertFalse(FactSelection.objects.filter(pk=ref.pk).exists())
        self.assertEqual(
            read_inputs(self.user, self.j2).facts[0]["fact_version_id"],
            self.version.pk,
        )
