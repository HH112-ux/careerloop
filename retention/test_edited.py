"""Propagate deletions through normal edits of surviving fact versions."""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.http import Http404
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from facts.models import Fact, FactVersion
from facts.services import append_version, change_fact, current_versions
from matching.models import MatchRun
from rewriting.approvals import grant_approval
from rewriting.samples import BASELINE
from rewriting.tests import FakeProvider, RewriteCase
from workspace.models import Resume

from .archive import capture
from .deletion import Plan, StaleImpact, erase
from .models import Deletion
from .tasks import run_tasks
from .test_boundaries import extracted
from .test_lineage import MARK, recover, split
from .test_partitions import partitions
from .tests import PrivateFiles, confirm


def edit(case, fact, text):
    old = fact.versions.first()
    response = case.client.post(reverse("facts:detail", args=[fact.pk]), {
        "action": "edit", "version": old.pk, "category": old.category, "text": text,
    })
    case.assertEqual(response.status_code, 302)
    new = fact.versions.first()
    case.assertEqual(new.text, text)
    return new


class EditedCopies(PrivateFiles, TestCase):
    def setUp(self):
        super().setUp()
        self.owner = get_user_model().objects.create_user("edit-probe")
        self.client.force_login(self.owner)
        self.resume, (self.first, self.middle, self.last), (self.left, self.right) = partitions(self.owner)

    def test_form_edit_after_first_cut_then_delete_and_recover(self):
        first = confirm(self.owner, "fact", self.first.pk)
        self.assertIn([self.right.pk, 1, 2], first.lineage["offsets"])
        previous = self.right.versions.first()
        edited = edit(self, self.right, f"ta{MARK} Extra")
        old_snapshot = capture(self.owner.pk)
        url = f"/retention/fact/{self.last.pk}/"
        preview = self.client.get(url + "impact/").json()
        for _ in range(2):
            response = self.client.post(url + "delete/", {"confirm": True, "token": preview["token"]},
                                        content_type="application/json")
            self.assertEqual(response.json()["status"], "deleted")
        receipt = Deletion.objects.get(kind="fact", resource_id=self.last.pk)
        self.assertIn(f"fact:{self.right.pk}", receipt.affected)
        self.assertNotIn(MARK, str(recover(old_snapshot)))
        with self.subTest("preview"):
            self.assertEqual(preview["impact"]["revised_fact_ids"], [self.right.pk])
            self.assertTrue({edited.pk, previous.pk} <= set(preview["impact"]["split_history_ids"]))
        with self.subTest("versions"):
            self.assertEqual(self.right.versions.first().text, "ta Extra")
            self.assertFalse(self.right.versions.exclude(number=3).exclude(text="").exists())
        with self.subTest("page"):
            page = self.client.get(reverse("facts:detail", args=[self.right.pk]))
            self.assertNotContains(page, MARK)
            self.assertContains(page, "ta Extra")
        with self.subTest("new archive"):
            rows = recover(capture(self.owner.pk))
            self.assertNotIn(MARK, str(rows))
            self.assertIn("ta Extra", str(rows[f"fact:{self.right.pk}"]))

    def test_several_insertions_then_third_cut_preserve_independent_content(self):
        confirm(self.owner, "fact", self.first.pk)
        stale = Plan(self.owner, "fact", self.last.pk)
        versions = [
            edit(self, self.right, f"Before ta{MARK}"),
            edit(self, self.right, f"Before ta{MARK} After"),
            edit(self, self.right, f"Before ta{MARK[:4]}Inside{MARK[4:]} After"),
        ]
        with self.assertRaises(StaleImpact):
            erase(self.owner.pk, "fact", self.last.pk, token=stale.token)
        snapshot = capture(self.owner.pk)
        plan = Plan(self.owner, "fact", self.last.pk)
        self.assertTrue({v.pk for v in versions} <= set(plan.split_history))
        receipt = confirm(self.owner, "fact", self.last.pk)
        self.assertNotIn("Before", str(receipt.lineage))
        self.assertNotIn(MARK, str(receipt.lineage))
        self.assertEqual(self.right.versions.first().text, "Before taInside After")
        self.assertNotIn(f"fact:{self.right.pk}", recover(snapshot))
        edit(self, self.right, "Updated Before taInside After")
        before_last_cut = capture(self.owner.pk)
        confirm(self.owner, "fact", self.middle.pk)
        self.assertEqual(self.right.versions.first().text, "Updated Before Inside After")
        self.assertNotIn(f"fact:{self.right.pk}", recover(before_last_cut))
        new = recover(capture(self.owner.pk))
        self.assertNotIn(MARK, str(new))
        self.assertIn("Updated Before Inside After", str(new[f"fact:{self.right.pk}"]))

    def test_edit_before_first_cut_then_reverse_order_and_independent_twins(self):
        value = f"ta{MARK} Extra"
        manual = Fact.objects.create(source=self.right.source, origin="manual")
        append_version(manual, "skill", value)
        other = Resume.objects.create(user=self.owner, title="independent")
        twin = extracted(self.owner, other, 1)
        edit(self, twin, value)
        edit(self, self.right, value)
        confirm(self.owner, "fact", self.last.pk)
        self.assertEqual(self.right.versions.first().text, "ta Extra")
        edit(self, self.right, "Start ta Extra")
        confirm(self.owner, "fact", self.first.pk)
        self.assertEqual(self.right.versions.first().text, "Start ta Extra")
        confirm(self.owner, "fact", self.middle.pk)
        self.assertEqual(self.right.versions.first().text, "Start  Extra")
        rows = recover(capture(self.owner.pk))
        for fact in (manual, twin):
            self.assertEqual(fact.versions.first().text, value)
            self.assertIn(value, str(rows[f"fact:{fact.pk}"]))

    def test_multiple_shifted_copies_with_different_edits(self):
        third = extracted(self.owner, self.resume, 3, "Keep\nOther\n")
        tail = split(self.owner, third, "Alpha B", f"eta{MARK}")
        confirm(self.owner, "fact", self.first.pk)
        edit(self, self.right, f"prefix ta{MARK}")
        edit(self, tail, f"eta{MARK[:3]}Inserted{MARK[3:]} suffix")
        change_fact(self.owner, tail.pk, tail.versions.first().pk, "confirm", {})
        snapshot = capture(self.owner.pk)
        impact = Plan(self.owner, "fact", self.last.pk).impact
        self.assertEqual(impact["revised_fact_ids"], sorted([self.right.pk, tail.pk]))
        confirm(self.owner, "fact", self.last.pk)
        self.assertEqual(self.right.versions.first().text, "prefix ta")
        self.assertEqual(tail.versions.first().text, "etaInserted suffix")
        self.assertIsNone(tail.versions.first().confirmed_at)
        self.assertEqual(third.versions.first().text, "B")
        self.assertNotIn(MARK, str(recover(snapshot)))
        confirm(self.owner, "fact", self.right.pk)
        self.assertEqual(tail.versions.first().text, "eInserted suffix")
        self.assertEqual(self.middle.versions.first().text, "Be")

    def test_one_edit_with_multiple_additions_and_an_identical_suffix(self):
        confirm(self.owner, "fact", self.first.pk)
        edit(self, self.right, f"Begin ta{MARK[:5]}Middle{MARK[5:]} End Beta")
        confirm(self.owner, "fact", self.last.pk)
        self.assertEqual(self.right.versions.first().text, "Begin taMiddle End Beta")
        # The added Beta never belonged to the original Beta interval.
        confirm(self.owner, "fact", self.middle.pk)
        self.assertEqual(self.right.versions.first().text, "Begin Middle End Beta")
        self.assertIn("Begin Middle End Beta", str(recover(capture(self.owner.pk))))

    def test_erased_source_then_normal_edits_use_numeric_lineage(self):
        confirm(self.owner, "fact", self.first.pk)
        confirm(self.owner, "resume", self.resume.pk)
        edit(self, self.right, f"ta{MARK} Extra")
        confirm(self.owner, "fact", self.last.pk)
        edit(self, self.right, "ta Extra Two")
        confirm(self.owner, "fact", self.middle.pk)
        self.assertEqual(self.right.versions.first().text, "Extra Two")
        self.assertNotIn(MARK, str(recover(capture(self.owner.pk))))

    def test_edit_then_split_only_new_content_out(self):
        confirm(self.owner, "fact", self.first.pk)
        edit(self, self.right, f"ta{MARK} Independent")
        added = split(self.owner, self.right, f"ta{MARK}", "Independent")
        confirm(self.owner, "fact", self.last.pk)
        self.assertEqual(self.right.versions.first().text, "ta")
        self.assertEqual(added.versions.first().text, "Independent")
        current = self.resume.versions.first()
        plan = Plan(self.owner, "fact", added.pk)
        self.assertEqual(plan.impact["source_blocks"], {})
        confirm(self.owner, "fact", added.pk)
        self.assertEqual(self.resume.versions.first(), current)
        self.assertEqual(self.middle.versions.first().text, "Beta")

    def test_edit_split_inside_inserted_content_then_remove_insert_only(self):
        confirm(self.owner, "fact", self.first.pk)
        edit(self, self.right, f"ta{MARK} extra")
        added = split(self.owner, self.right, f"ta{MARK} ex", "tra")
        confirm(self.owner, "fact", added.pk)
        self.assertEqual(self.right.versions.first().text, f"ta{MARK} ex")
        self.assertFalse(self.right.versions.filter(text__contains="extra").exists())
        confirm(self.owner, "fact", self.last.pk)
        self.assertEqual(self.right.versions.first().text, "ta ex")

    def test_expired_part_blocks_edited_copy_even_before_sweep(self):
        confirm(self.owner, "fact", self.first.pk)
        edit(self, self.right, f"ta{MARK} Extra")
        snapshot = capture(self.owner.pk)
        Fact.objects.filter(pk=self.last.pk).update(last_used_at=timezone.now() - timedelta(days=90))
        self.assertFalse(current_versions(self.owner).filter(fact=self.right).exists())
        self.assertNotIn(MARK, str(recover(snapshot)))
        self.assertEqual(run_tasks("expire")["expired"], 1)
        self.assertEqual(self.right.versions.first().text, "ta Extra")
        self.assertNotIn(MARK, str(recover(capture(self.owner.pk))))


class EditedDependencies(PrivateFiles, RewriteCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.owner)
        _, (first, _, self.last), (_, self.right) = partitions(self.owner)
        confirm(self.owner, "fact", first.pk)
        edited = edit(self, self.right, f"ta{MARK} Extra")
        change_fact(self.owner, self.right.pk, edited.pk, "confirm", {})
        self.selection = self.right.versions.first()
        _, _, self.linked = self.make_run_for(BASELINE, extra_facts=(self.selection,))
        self.draft = self.make_draft(self.linked)

    def test_approved_edited_version_and_exports_invalidated(self):
        self.generate(draft=self.draft)
        self.resolve_all(self.draft)
        approval = grant_approval(self.owner, self.draft.pk)
        plan = Plan(self.owner, "fact", self.last.pk)
        self.assertEqual(plan.impact["report_ids"], [self.linked.pk])
        self.assertEqual(plan.impact["drafts"][0]["approval_ids"], [approval.pk])
        snapshot = capture(self.owner.pk)
        confirm(self.owner, "fact", self.last.pk)
        approval.refresh_from_db()
        self.draft.refresh_from_db()
        self.assertEqual(approval.status, "invalidated")
        self.assertEqual(self.draft.state, "needs_review")
        self.assertFalse(self.selection.selections.exists())
        self.assertEqual(self.right.versions.first().text, "ta Extra")
        self.assertIsNone(self.right.versions.first().confirmed_at)
        self.assertNotIn(f"draft:{self.draft.pk}", recover(snapshot))
        self.assertNotIn(MARK, str(recover(capture(self.owner.pk))))
        for name, args in [("matching:report", [self.linked.pk]), ("rewriting:final", [self.draft.pk]),
                           ("rewriting:download", [self.draft.pk, approval.pk])]:
            self.assertEqual(self.client.post(reverse(name, args=args)).status_code, 404)

    def test_inflight_model_cannot_write_back_edited_version(self):
        provider = FakeProvider(hook=lambda verify: confirm(self.owner, "fact", self.last.pk))
        with self.assertRaises(Http404):
            self.generate(draft=self.draft, provider=provider)
        self.assertFalse(self.draft.generations.exists())
        self.assertEqual(MatchRun.objects.get(), self.run)
        self.assertFalse(FactVersion.objects.filter(text__contains=MARK).exists())
