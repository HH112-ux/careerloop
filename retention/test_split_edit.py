"""A form split must preserve each proven branch even if its sibling changes."""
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

from .archive import capture
from .deletion import Plan, StaleImpact, erase
from .models import Deletion
from .tasks import run_tasks
from .test_edited import edit
from .test_lineage import MARK, recover
from .test_partitions import partitions
from .tests import PrivateFiles, confirm

RIGHT = f"ta{MARK}"


def form_split(case, parent, left, right):
    previous = parent.versions.first()
    response = case.client.post(reverse("facts:detail", args=[parent.pk]), {
        "action": "split", "version": previous.pk, "category": "skill",
        "text": left, "second_category": "skill", "second_text": right,
    })
    case.assertEqual(response.status_code, 302)
    case.assertEqual(parent.versions.first().text, left)
    child = Fact.objects.get(split_from=previous)
    case.assertEqual(child.versions.get().text, right)
    return child


class SplitEdits(PrivateFiles, TestCase):
    def setUp(self):
        super().setUp()
        self.owner = get_user_model().objects.create_user("split-edit")
        self.client.force_login(self.owner)
        self.resume, (self.first, self.middle, self.last), (_, self.item) = partitions(self.owner)
        confirm(self.owner, "fact", self.first.pk)

    def check_split(self, extra):
        parent = edit(self, self.item, f"{RIGHT} Extra")
        child = form_split(self, self.item, RIGHT, extra)
        left = self.item.versions.first()
        before = capture(self.owner.pk)
        url = f"/retention/fact/{self.last.pk}/"
        data = self.client.get(url + "impact/").json()
        for _ in range(2):
            response = self.client.post(url + "delete/", {"confirm": True, "token": data["token"]},
                                        content_type="application/json")
            self.assertEqual(response.json()["status"], "deleted")
        receipt = Deletion.objects.get(kind="fact", resource_id=self.last.pk)
        self.assertIn(f"fact:{self.item.pk}", receipt.affected)
        self.assertNotIn(f"fact:{child.pk}", receipt.affected)
        self.assertEqual(child.versions.get().text, extra)
        self.assertNotIn(MARK, str(recover(before)))
        with self.subTest("preview"):
            self.assertEqual(data["impact"]["revised_fact_ids"], [self.item.pk])
            self.assertTrue({parent.pk, left.pk} <= set(data["impact"]["split_history_ids"]))
        with self.subTest("versions"):
            self.assertEqual(self.item.versions.first().text, "ta")
            self.assertFalse(self.item.versions.filter(text__contains=MARK).exists())
        with self.subTest("detail"):
            self.assertNotContains(self.client.get(reverse("facts:detail", args=[self.item.pk])), MARK)
        with self.subTest("new archive"):
            rows = recover(capture(self.owner.pk))
            self.assertNotIn(MARK, str(rows))
            self.assertIn(extra, str(rows[f"fact:{child.pk}"]))

    def test_exact_split_control(self):
        self.check_split("Extra")

    def test_only_right_punctuation_changes(self):
        self.check_split("Extra!")

    def test_exact_right_survives_left_change_and_later_deletion(self):
        edit(self, self.item, f"Extra {RIGHT}")
        right = form_split(self, self.item, "Extra!", RIGHT)
        snapshot = capture(self.owner.pk)
        plan = Plan(self.owner, "fact", self.last.pk)
        self.assertEqual(plan.impact["revised_fact_ids"], [right.pk])
        confirm(self.owner, "fact", self.last.pk)
        self.assertEqual(right.versions.first().text, "ta")
        self.assertEqual(self.item.versions.first().text, "Extra!")
        self.assertNotIn(MARK, str(recover(snapshot)))
        self.assertNotIn(MARK, str(recover(capture(self.owner.pk))))
        confirm(self.owner, "fact", self.middle.pk)
        self.assertFalse(Fact.objects.filter(pk=right.pk).exists())
        self.assertEqual(self.item.versions.first().text, "Extra!")

    def test_whole_parent_in_either_field_is_still_a_copy(self):
        for keep_left in (True, False):
            with self.subTest(keep_left=keep_left):
                _, (first, middle, last), (_, item) = partitions(self.owner)
                confirm(self.owner, "fact", first.pk)
                fields = (RIGHT, "Added!") if keep_left else ("Added!", RIGHT)
                child = form_split(self, item, *fields)
                original, inserted = (item, child) if keep_left else (child, item)
                self.assertEqual(Plan(self.owner, "fact", last.pk).impact["revised_fact_ids"],
                                 [original.pk])
                confirm(self.owner, "fact", last.pk)
                self.assertEqual(original.versions.first().text, "ta")
                self.assertEqual(inserted.versions.first().text, "Added!")
                self.assertEqual(Plan(self.owner, "fact", inserted.pk).impact["source_blocks"], {})
                self.assertEqual(middle.versions.first().text, "Beta")

    def test_changed_branch_keeps_its_new_punctuation(self):
        edit(self, self.item, f"{RIGHT} Extra")
        extra = form_split(self, self.item, RIGHT + "!", "Extra")
        confirm(self.owner, "fact", self.last.pk)
        self.assertEqual(self.item.versions.first().text, "ta!")
        confirm(self.owner, "fact", self.middle.pk)
        self.assertEqual(self.item.versions.first().text, "!")
        self.assertEqual(extra.versions.first().text, "Extra")

    def test_insertions_in_both_fields_keep_their_own_origins(self):
        edit(self, self.item, f"{RIGHT} Extra")
        extra = form_split(self, self.item, RIGHT + "!", "Extra?")
        snapshot = capture(self.owner.pk)
        confirm(self.owner, "fact", self.last.pk)
        self.assertEqual(self.item.versions.first().text, "ta!")
        self.assertEqual(extra.versions.first().text, "Extra?")
        self.assertNotIn(MARK, str(recover(snapshot)))
        confirm(self.owner, "fact", self.middle.pk)
        self.assertEqual(self.item.versions.first().text, "!")
        self.assertEqual(extra.versions.first().text, "Extra?")

    def test_independent_rewrite_does_not_discard_verbatim_sibling(self):
        edit(self, self.item, f"{RIGHT} Extra")
        extra = form_split(self, self.item, RIGHT, "Different independent wording")
        confirm(self.owner, "fact", self.last.pk)
        self.assertEqual(self.item.versions.first().text, "ta")
        self.assertEqual(extra.versions.first().text, "Different independent wording")

    def test_nested_split_and_edit_after_old_preview(self):
        manual = Fact.objects.create(source=self.item.source, origin="manual")
        append_version(manual, "skill", RIGHT)
        edit(self, self.item, f"{RIGHT} Extra")
        old = Plan(self.owner, "fact", self.last.pk)
        extra = form_split(self, self.item, RIGHT, "Extra!")
        edit(self, self.item, f"Note {RIGHT}")
        branch = form_split(self, self.item, "Note?", RIGHT)
        edit(self, branch, f"{RIGHT} Tail")
        tail = form_split(self, branch, RIGHT, "Tail!")
        with self.assertRaises(StaleImpact):
            erase(self.owner.pk, "fact", self.last.pk, token=old.token)
        before = capture(self.owner.pk)
        plan = Plan(self.owner, "fact", self.last.pk)
        self.assertEqual(plan.impact["revised_fact_ids"], [branch.pk])
        receipt = confirm(self.owner, "fact", self.last.pk)
        for fact in [self.item, branch]:
            self.assertIn(f"fact:{fact.pk}", receipt.affected)
            self.assertFalse(fact.versions.filter(text__contains=MARK).exists())
        self.assertEqual(self.item.versions.first().text, "Note?")
        self.assertEqual(branch.versions.first().text, "ta")
        self.assertEqual(extra.versions.first().text, "Extra!")
        self.assertEqual(tail.versions.first().text, "Tail!")
        for snapshot in [before, capture(self.owner.pk)]:
            rows = recover(snapshot)
            self.assertIn(RIGHT, str(rows.pop(f"fact:{manual.pk}")))
            self.assertNotIn(MARK, str(rows))
        edit(self, branch, "ta Final")
        final = form_split(self, branch, "ta", "Final!")
        confirm(self.owner, "fact", self.middle.pk)
        self.assertFalse(Fact.objects.filter(pk=branch.pk).exists())
        self.assertEqual(final.versions.first().text, "Final!")
        self.assertEqual(manual.versions.get().text, RIGHT)

    def test_delete_other_fragment_first_then_remove_mark(self):
        edit(self, self.item, f"{RIGHT} Extra")
        extra = form_split(self, self.item, RIGHT, "Extra!")
        confirm(self.owner, "fact", self.middle.pk)
        self.assertEqual(self.item.versions.first().text, MARK)
        snapshot = capture(self.owner.pk)
        confirm(self.owner, "fact", self.last.pk)
        self.assertFalse(Fact.objects.filter(pk=self.item.pk).exists())
        self.assertEqual(extra.versions.first().text, "Extra!")
        self.assertNotIn(MARK, str(recover(snapshot)))
        self.assertNotIn(MARK, str(recover(capture(self.owner.pk))))

    def test_delete_added_sibling_before_original_fragment(self):
        edit(self, self.item, f"{RIGHT} Extra")
        extra = form_split(self, self.item, RIGHT, "Extra!")
        latest = self.resume.versions.first()
        self.assertEqual(Plan(self.owner, "fact", extra.pk).impact["source_blocks"], {})
        receipt = confirm(self.owner, "fact", extra.pk)
        self.assertEqual(self.resume.versions.first(), latest)
        self.assertEqual(self.item.versions.first().text, RIGHT)
        self.assertIn([self.item.pk, self.item.versions.first().number, 2], receipt.lineage["offsets"])
        before = capture(self.owner.pk)
        confirm(self.owner, "fact", self.last.pk)
        self.assertEqual(self.item.versions.first().text, "ta")
        self.assertNotIn(MARK, str(recover(before)))
        self.assertNotIn(MARK, str(recover(capture(self.owner.pk))))

    def test_expiry_before_cleanup_blocks_only_matching_child(self):
        edit(self, self.item, f"{RIGHT} Extra")
        extra = form_split(self, self.item, RIGHT, "Extra!")
        before = capture(self.owner.pk)
        Fact.objects.filter(pk=self.last.pk).update(last_used_at=timezone.now() - timedelta(days=90))
        self.assertFalse(current_versions(self.owner).filter(fact=self.item).exists())
        self.assertTrue(current_versions(self.owner).filter(fact=extra).exists())
        self.assertNotIn(MARK, str(recover(before)))
        self.assertEqual(run_tasks("expire")["expired"], 1)
        self.assertEqual(self.item.versions.first().text, "ta")
        self.assertEqual(extra.versions.first().text, "Extra!")


class SplitDependencies(PrivateFiles, RewriteCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.owner)
        _, (first, _, self.last), (_, self.item) = partitions(self.owner)
        confirm(self.owner, "fact", first.pk)
        edit(self, self.item, f"{RIGHT} Extra")
        self.extra = form_split(self, self.item, RIGHT, "Extra!")
        self.linked, self.draft = self.selected_draft(self.item)

    def selected_draft(self, fact):
        change_fact(self.owner, fact.pk, fact.versions.first().pk, "confirm", {})
        _, _, run = self.make_run_for(BASELINE, extra_facts=(fact.versions.first(),))
        return run, self.make_draft(run)

    def test_only_matching_child_loses_approval_and_export(self):
        other, independent = self.selected_draft(self.extra)
        approvals = []
        for draft in [self.draft, independent]:
            self.generate(draft=draft)
            self.resolve_all(draft)
            approvals.append(grant_approval(self.owner, draft.pk))
        plan = Plan(self.owner, "fact", self.last.pk)
        self.assertEqual(plan.impact["report_ids"], [self.linked.pk])
        self.assertEqual(plan.impact["drafts"][0]["approval_ids"], [approvals[0].pk])
        snapshot = capture(self.owner.pk)
        receipt = confirm(self.owner, "fact", self.last.pk)
        for approval in approvals:
            approval.refresh_from_db()
        self.assertEqual([a.status for a in approvals], ["invalidated", "valid"])
        self.assertTrue(MatchRun.objects.filter(pk=other.pk).exists())
        self.assertNotIn(f"draft:{independent.pk}", receipt.affected)
        self.assertNotIn(f"draft:{self.draft.pk}", recover(snapshot))
        self.assertIsNone(self.item.versions.first().confirmed_at)
        self.assertTrue(self.extra.versions.first().confirmed_at)
        for name, args in [("matching:report", [self.linked.pk]), ("rewriting:final", [self.draft.pk]),
                           ("rewriting:download", [self.draft.pk, approvals[0].pk])]:
            self.assertEqual(self.client.post(reverse(name, args=args)).status_code, 404)

    def test_late_generation_cannot_publish(self):
        provider = FakeProvider(hook=lambda verify: confirm(self.owner, "fact", self.last.pk))
        with self.assertRaises(Http404):
            self.generate(draft=self.draft, provider=provider)
        self.assertFalse(self.draft.generations.exists())
        self.assertEqual(MatchRun.objects.get(), self.run)
        self.assertFalse(FactVersion.objects.filter(text__contains=MARK).exists())
