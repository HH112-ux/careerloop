"""Deletion across the same extracted sentence after a split inside a word."""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.http import Http404
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from facts.extraction import extract
from facts.models import Fact, FactVersion
from facts.services import append_version, change_fact, current_versions
from facts.tests import synthetic_pdf
from matching.models import MatchRun
from rewriting.approvals import grant_approval
from rewriting.models import RewriteGeneration
from rewriting.samples import BASELINE
from rewriting.tests import FakeProvider, RewriteCase
from workspace.models import Resume

from .archive import capture
from .deletion import Plan, StaleImpact, erase
from .models import Deletion
from .tasks import run_tasks
from .test_lineage import MARK, recover, split
from .tests import PrivateFiles, confirm

LINE = f"Alpha Beta{MARK}"


def extracted(owner, resume, n, prefix=""):
    rev = resume.versions.create(number=n, text=prefix + LINE)
    extract(owner, rev, "local", {})
    return Fact.objects.get(source=rev, line=prefix.count("\n") + 1)


def branch(owner, root):
    middle = split(owner, root, "Alpha", f"Beta{MARK}")
    return middle, split(owner, middle, "Beta", MARK)


class SentenceCopies(PrivateFiles, TestCase):
    def setUp(self):
        super().setUp()
        self.owner = get_user_model().objects.create_user("boundary-test")
        self.client.force_login(self.owner)
        response = self.client.post(reverse("new_resume"), {
            "title": "synthetic", "pdf": synthetic_pdf(text=LINE),
        })
        self.assertEqual(response.status_code, 302)
        self.resume = Resume.objects.get(user=self.owner)
        first = self.resume.versions.get()
        self.assertEqual(first.text, LINE)
        extract(self.owner, first, "local", {})
        self.a = Fact.objects.get(source=first)
        self.copy = extracted(self.owner, self.resume, 2, "Keep\n")
        self.b, self.c = branch(self.owner, self.a)

    def test_shifted_copy_preview_online_tombstone_and_restore(self):
        copy_version = self.copy.versions.get()
        snapshot = capture(self.owner.pk)
        url = f"/retention/fact/{self.c.pk}/"
        data = self.client.get(url + "impact/").json()
        impact = data["impact"]
        self.assertEqual(impact["source_blocks"], {
            str(self.a.source_id): ["b1"], str(self.copy.source_id): ["b2"],
        })
        for _ in range(2):
            response = self.client.post(url + "delete/", {"confirm": True, "token": data["token"]},
                                        content_type="application/json")
            self.assertEqual(response.json()["status"], "deleted")
        receipt = Deletion.objects.get()
        with self.subTest("preview"):
            self.assertIn(copy_version.pk, impact["split_history_ids"])
            self.assertEqual(impact["revised_fact_ids"], [self.copy.pk])
        with self.subTest("ledger"):
            self.assertIn(f"fact:{self.copy.pk}", receipt.affected)
        with self.subTest("online"):
            page = self.client.get(reverse("facts:detail", args=[self.copy.pk]))
            self.assertNotContains(page, MARK)
            self.assertContains(page, "Alpha Beta")
            self.assertEqual(self.copy.versions.first().text, "Alpha Beta")
            self.assertEqual(self.resume.versions.first().text.strip(), "Keep\nAlpha Beta")
        with self.subTest("restore"):
            self.assertNotIn(MARK, str(recover(snapshot)))
            self.assertNotIn(MARK, str(recover(capture(self.owner.pk))))

    def test_multiple_partitions_and_unrelated_identical_text(self):
        old = Plan(self.owner, "fact", self.c.pk)
        third = extracted(self.owner, self.resume, 3, f"Unrelated {MARK}\nKeep\n")
        other_line = Fact.objects.get(source=third.source, line=1)
        other_tail = split(self.owner, third, "Alpha Be", f"ta{MARK}")
        fourth = extracted(self.owner, self.resume, 4)
        _, same_leaf = branch(self.owner, fourth)
        other_record = Resume.objects.create(user=self.owner, title="separate")
        other_copy = extracted(self.owner, other_record, 1)
        manual = Fact.objects.create(source=self.a.source, origin="manual")
        append_version(manual, "skill", LINE)
        snapshot = capture(self.owner.pk)
        with self.assertRaises(StaleImpact):
            erase(self.owner.pk, "fact", self.c.pk, token=old.token)
        receipt = confirm(self.owner, "fact", self.c.pk)
        self.assertFalse(Fact.objects.filter(pk=same_leaf.pk).exists())
        self.assertEqual(other_tail.versions.first().text, "ta")
        self.assertEqual(third.versions.first().text, "Alpha Be")
        self.assertEqual(fourth.versions.first().text, "Alpha")
        recovered = recover(snapshot)
        for fact in [other_tail, third, fourth, same_leaf, self.copy]:
            self.assertIn(f"fact:{fact.pk}", receipt.affected)
            self.assertNotIn(f"fact:{fact.pk}", recovered)
            self.assertFalse(fact.versions.filter(text__contains=MARK).exists())
        for unrelated in [other_copy, manual, other_line]:
            self.assertNotIn(f"fact:{unrelated.pk}", receipt.affected)
            self.assertIn(MARK, unrelated.versions.get().text)
            self.assertIn(MARK, str(recovered[f"fact:{unrelated.pk}"]))
        third.source.refresh_from_db()
        self.assertEqual(third.source.text.strip(), f"Unrelated {MARK}\nKeep\nAlpha Beta")

    def test_delete_middle_then_leaf_keeps_the_other_parts(self):
        snapshot = capture(self.owner.pk)
        confirm(self.owner, "fact", self.b.pk)
        self.assertEqual(self.copy.versions.first().text, f"Alpha {MARK}")
        self.assertEqual(self.c.versions.first().text, MARK)
        self.assertNotIn("Beta", str(recover(snapshot)))
        self.assertFalse(FactVersion.objects.filter(text__contains="Beta").exists())
        after_middle = capture(self.owner.pk)
        confirm(self.owner, "fact", self.c.pk)
        self.assertEqual(self.copy.versions.first().text, "Alpha")
        self.assertEqual(self.a.versions.first().text, "Alpha")
        self.assertNotIn(MARK, str(recover(after_middle)))

    def test_delete_root_then_leaf_preserves_middle(self):
        snapshot = capture(self.owner.pk)
        confirm(self.owner, "fact", self.a.pk)
        self.assertEqual(self.copy.versions.first().text, f"Beta{MARK}")
        self.assertNotIn("Alpha", str(recover(snapshot)))
        self.assertFalse(FactVersion.objects.filter(text__contains="Alpha").exists())
        confirm(self.owner, "fact", self.c.pk)
        self.assertEqual(self.copy.versions.first().text, "Beta")
        self.assertEqual(self.b.versions.first().text, "Beta")
        self.assertFalse(FactVersion.objects.filter(text__contains=MARK).exists())

    def test_whole_extraction_deleted_from_shifted_revision(self):
        snapshot = capture(self.owner.pk)
        receipt = confirm(self.owner, "fact", self.copy.pk)
        for fact in [self.a, self.b, self.c, self.copy]:
            self.assertIn(f"fact:{fact.pk}", receipt.affected)
            self.assertFalse(Fact.objects.filter(pk=fact.pk).exists())
        self.assertEqual(FactVersion.objects.get().text, "Keep")
        self.assertNotIn(MARK, str(recover(snapshot)))

    def test_expiry_blocks_current_copy_before_cleanup(self):
        snapshot = capture(self.owner.pk)
        Fact.objects.filter(pk=self.c.pk).update(last_used_at=timezone.now() - timedelta(days=90))
        self.assertFalse(current_versions(self.owner).filter(fact=self.copy).exists())
        self.assertNotIn(MARK, str(recover(snapshot)))
        self.assertEqual(run_tasks("expire")["expired"], 1)
        self.assertEqual(self.copy.versions.first().text, "Alpha Beta")
        self.assertNotIn(MARK, str(recover(snapshot)))

    def test_erased_source_keeps_only_verifiable_extraction_links(self):
        manual = Fact.objects.create(source=self.a.source, origin="manual")
        append_version(manual, "skill", LINE)
        confirm(self.owner, "resume", self.resume.pk)
        snapshot = capture(self.owner.pk)
        receipt = confirm(self.owner, "fact", self.c.pk)
        self.assertIn(f"fact:{self.copy.pk}", receipt.affected)
        self.assertEqual(self.copy.versions.first().text, "Alpha Beta")
        recovered = recover(snapshot)
        self.assertNotIn(f"fact:{self.copy.pk}", recovered)
        self.assertIn(LINE, str(recovered[f"fact:{manual.pk}"]))
        self.assertEqual(manual.versions.get().text, LINE)

    def test_repeated_letters_only_remove_the_proven_interval(self):
        resume = Resume.objects.create(user=self.owner, title="repeat")
        first = resume.versions.create(number=1, text="QAQA")
        second = resume.versions.create(number=2, text="Q\nQAQA")
        for revision in (first, second):
            extract(self.owner, revision, "local", {})
        root = Fact.objects.get(source=first)
        copy = Fact.objects.get(source=second, line=2)
        tail = split(self.owner, root, "QA", "QA")
        confirm(self.owner, "fact", tail.pk)
        self.assertEqual(root.versions.first().text, "QA")
        self.assertEqual(copy.versions.first().text, "QA")
        self.assertEqual(resume.versions.first().text.strip(), "Q\nQA")

    def test_numeric_links_survive_erasing_source_and_intermediate(self):
        confirm(self.owner, "resume", self.resume.pk)
        receipt = confirm(self.owner, "fact", self.b.pk)
        self.assertIn([self.b.pk, self.copy.pk], receipt.lineage["links"])
        self.assertNotIn(MARK, str(receipt.lineage))
        self.assertEqual(self.copy.versions.first().text, f"Alpha {MARK}")
        snapshot = capture(self.owner.pk)
        confirm(self.owner, "fact", self.c.pk)
        self.assertEqual(self.copy.versions.first().text, "Alpha")
        self.assertNotIn(MARK, str(recover(snapshot)))


class CopyDependencies(PrivateFiles, RewriteCase):
    def setUp(self):
        super().setUp()
        resume = Resume.objects.create(user=self.owner, title="source")
        root = extracted(self.owner, resume, 1)
        copy = extracted(self.owner, resume, 2, "Keep\n")
        _, self.leaf = branch(self.owner, root)
        change_fact(self.owner, copy.pk, copy.versions.get().pk, "confirm", {})
        self.selected = copy.versions.first()
        _, _, self.linked = self.make_run_for(BASELINE, extra_facts=(self.selected,))
        self.draft = self.make_draft(self.linked)

    def test_copy_selection_approval_and_export_revoked(self):
        self.generate(draft=self.draft)
        self.resolve_all(self.draft)
        approval = grant_approval(self.owner, self.draft.pk)
        snapshot = capture(self.owner.pk)
        plan = Plan(self.owner, "fact", self.leaf.pk)
        self.assertIn(self.selected.pk, plan.split_history)
        self.assertEqual(plan.impact["report_ids"], [self.linked.pk])
        self.assertEqual(plan.impact["drafts"][0]["approval_ids"], [approval.pk])
        receipt = confirm(self.owner, "fact", self.leaf.pk)
        approval.refresh_from_db()
        self.draft.refresh_from_db()
        self.assertEqual(approval.status, "invalidated")
        self.assertEqual(self.draft.state, "needs_review")
        self.assertNotIn(self.selected.pk, self.draft.fact_version_ids)
        self.assertFalse(self.selected.selections.exists())
        self.assertIsNone(self.selected.fact.versions.first().confirmed_at)
        self.assertEqual(MatchRun.objects.get(), self.run)
        self.assertIn(f"draft:{self.draft.pk}", receipt.affected)
        self.assertNotIn(f"draft:{self.draft.pk}", recover(snapshot))
        for name, args in [("matching:report", [self.linked.pk]), ("rewriting:final", [self.draft.pk]),
                           ("rewriting:download", [self.draft.pk, approval.pk])]:
            self.assertEqual(self.client.post(reverse(name, args=args)).status_code, 404)

    def test_late_generation_cannot_republish_copy(self):
        provider = FakeProvider(hook=lambda verify: confirm(self.owner, "fact", self.leaf.pk))
        with self.assertRaises(Http404):
            self.generate(draft=self.draft, provider=provider)
        self.assertFalse(RewriteGeneration.objects.exists())
        self.assertEqual(MatchRun.objects.get(), self.run)
        self.assertFalse(FactVersion.objects.filter(text__contains=MARK).exists())
