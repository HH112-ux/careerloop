"""Successive deletions must compose across independently partitioned revisions."""
from datetime import timedelta
from itertools import permutations

from django.contrib.auth import get_user_model
from django.http import Http404
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from facts.extraction import extract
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
from .test_boundaries import LINE, branch, extracted
from .test_lineage import MARK, recover, split
from .tests import PrivateFiles, confirm


def partitions(owner):
    resume = Resume.objects.create(user=owner, title="partitions")
    first = extracted(owner, resume, 1)
    second = extracted(owner, resume, 2, "Keep\n")
    middle, last = branch(owner, first)
    right = split(owner, second, "Alpha Be", f"ta{MARK}")
    return resume, (first, middle, last), (second, right)


class PartitionTests(PrivateFiles, TestCase):
    def setUp(self):
        super().setUp()
        self.owner = get_user_model().objects.create_user("partition")
        self.client.force_login(self.owner)

    def delete_twice(self, fact):
        url = f"/retention/fact/{fact.pk}/"
        data = self.client.get(url + "impact/").json()
        for _ in range(2):
            response = self.client.post(url + "delete/", {"confirm": True, "token": data["token"]},
                                        content_type="application/json")
            self.assertEqual(response.json()["status"], "deleted")
        self.assertEqual(self.client.get(url + "status/").json()["status"], "deleted")
        self.assertEqual(self.client.get(reverse("facts:detail", args=[fact.pk])).status_code, 404)
        return data["impact"], Deletion.objects.get(kind="fact", resource_id=fact.pk)

    def test_sequential_partition(self):
        resume, (first, middle, last), (second, right) = partitions(self.owner)
        old_preview = Plan(self.owner, "fact", last.pk)
        first_impact, first_receipt = self.delete_twice(first)
        self.assertEqual(first_impact["revised_fact_ids"], [second.pk])
        self.assertNotIn(f"fact:{right.pk}", first_receipt.affected)
        self.assertEqual(second.versions.first().text, "Be")
        self.assertEqual(right.versions.first().text, f"ta{MARK}")
        snapshot = capture(self.owner.pk)
        with self.assertRaises(StaleImpact):
            erase(self.owner.pk, "fact", last.pk, token=old_preview.token)
        old_version = right.versions.first()
        impact, receipt = self.delete_twice(last)
        with self.subTest("preview"):
            self.assertEqual(impact["revised_fact_ids"], [right.pk])
            self.assertIn(old_version.pk, impact["split_history_ids"])
        with self.subTest("ledger"):
            self.assertIn(f"fact:{right.pk}", receipt.affected)
            self.assertNotIn(f"fact:{second.pk}", receipt.affected)
        with self.subTest("online"):
            self.assertEqual(right.versions.first().text, "ta")
            self.assertNotContains(self.client.get(reverse("facts:detail", args=[right.pk])), MARK)
            self.assertEqual(middle.versions.first().text, "Beta")
            self.assertEqual(resume.versions.first().text.strip(), "Keep\nBeta")
        with self.subTest("restore"):
            self.assertNotIn(MARK, str(recover(snapshot)))
            self.assertNotIn(MARK, str(recover(capture(self.owner.pk))))

    def test_every_order_preserves_exact_remaining_fragments(self):
        for order in permutations(range(3)):
            with self.subTest(order=order):
                resume, parts, (left, right) = partitions(self.owner)
                remaining = set(order)
                for index in order:
                    remaining.remove(index)
                    confirm(self.owner, "fact", parts[index].pk)
                    alpha = "Alpha " if 0 in remaining else ""
                    beta = "Beta" if 1 in remaining else ""
                    tail = MARK if 2 in remaining else ""
                    self.assertEqual(resume.versions.first().text.strip(),
                                     ("Keep\n" + alpha + beta + tail).strip())
                    for fact, value in [(left, (alpha + beta[:2]).strip()), (right, beta[2:] + tail)]:
                        if value:
                            self.assertEqual(fact.versions.first().text, value)
                        else:
                            self.assertFalse(Fact.objects.filter(pk=fact.pk).exists())

    def test_second_cut_due_before_sweep_blocks_only_affected_versions(self):
        _, (first, middle, last), (second, right) = partitions(self.owner)
        confirm(self.owner, "fact", first.pk)
        snapshot = capture(self.owner.pk)
        Fact.objects.filter(pk=last.pk).update(last_used_at=timezone.now() - timedelta(days=90))
        active = set(current_versions(self.owner).values_list("fact_id", flat=True))
        self.assertTrue({middle.pk, second.pk} <= active)
        self.assertFalse({right.pk, last.pk} & active)
        self.assertNotIn(MARK, str(recover(snapshot)))
        self.assertEqual(run_tasks("expire")["expired"], 1)
        self.assertEqual(right.versions.first().text, "ta")
        self.assertEqual(run_tasks("expire")["expired"], 0)
        self.assertNotIn(MARK, str(recover(snapshot)))

    def test_alternating_trees_nested_repeated_text_and_source_erasure(self):
        # The same "QA" occurs three times. Choose cuts in different trees,
        # including a cut through an item already reduced by two earlier cuts.
        line = "QAQAQAxyz"
        for erase_source in (False, True):
            with self.subTest(erase_source=erase_source):
                resume = Resume.objects.create(user=self.owner, title="repeat")
                intervals = {}
                groups = []
                for number, cuts in enumerate([(2, 4, 6), (1, 3, 7), (3, 5, 8)], 1):
                    revision = resume.versions.create(number=number, text="\n" * number + line)
                    extract(self.owner, revision, "local", {})
                    parent = Fact.objects.get(source=revision)
                    start = 0
                    group = []
                    for end in cuts:
                        child = split(self.owner, parent, line[start:end], line[end:])
                        group.append(parent)
                        intervals[parent.pk] = range(start, end)
                        start, parent = end, child
                    group.append(parent)
                    intervals[parent.pk] = range(start, len(line))
                    groups.append(group)
                if erase_source:
                    confirm(self.owner, "resume", resume.pk)
                deleted = set()
                for tree, index in [(0, 1), (1, 0), (2, 2), (1, 2), (0, 0), (2, 3)]:
                    target = groups[tree][index]
                    self.assertTrue(set(intervals[target.pk]) - deleted)
                    confirm(self.owner, "fact", target.pk)
                    deleted.update(intervals[target.pk])
                    for pk, positions in intervals.items():
                        value = "".join(line[i] for i in positions if i not in deleted)
                        latest = FactVersion.objects.filter(fact_id=pk).first()
                        self.assertEqual(latest.text if latest else "", value, (tree, index, pk))
                    if not erase_source:
                        expected = "".join(c for i, c in enumerate(line) if i not in deleted)
                        self.assertEqual(resume.versions.first().text.strip(), expected)

    def test_new_confirmation_and_split_after_first_cut(self):
        resume, (first, middle, last), (second, right) = partitions(self.owner)
        confirm(self.owner, "fact", first.pk)
        child = split(self.owner, right, "t", f"a{MARK}")
        change_fact(self.owner, child.pk, child.versions.first().pk, "confirm", {})
        snapshot = capture(self.owner.pk)
        receipt = confirm(self.owner, "fact", last.pk)
        self.assertIn(f"fact:{child.pk}", receipt.affected)
        # Its old composite version is scrubbed, its current "t" is unchanged.
        self.assertIn(f"fact:{right.pk}", receipt.affected)
        self.assertFalse(right.versions.filter(text__contains=MARK).exists())
        self.assertEqual(child.versions.first().text, "a")
        self.assertIsNone(child.versions.first().confirmed_at)
        self.assertEqual(right.versions.first().text, "t")
        self.assertNotIn(MARK, str(recover(snapshot)))
        confirm(self.owner, "fact", child.pk)
        self.assertEqual(middle.versions.first().text, "Bet")
        self.assertEqual(resume.versions.first().text.strip(), "Keep\nBet")

    def test_independent_text_equal_to_residue_stays_independent(self):
        resume, (first, middle, last), (second, right) = partitions(self.owner)
        unrelated = resume.versions.create(number=3, text=f"Beta{MARK}\n{LINE}")
        extract(self.owner, unrelated, "local", {})
        independent = Fact.objects.get(source=unrelated, line=1)
        manual = Fact.objects.create(source=unrelated, origin="manual")
        append_version(manual, "skill", f"ta{MARK}")
        other = Resume.objects.create(user=self.owner, title="unrelated")
        other_fact = extracted(self.owner, other, 1)
        confirm(self.owner, "fact", first.pk)
        snapshot = capture(self.owner.pk)
        receipt = confirm(self.owner, "fact", last.pk)
        rows = recover(snapshot)
        for item in [manual, independent, other_fact]:
            self.assertNotIn(f"fact:{item.pk}", receipt.affected)
            self.assertIn(MARK, item.versions.get().text)
            self.assertIn(MARK, str(rows[f"fact:{item.pk}"]))
        self.assertEqual(resume.versions.first().text.strip(), f"Beta{MARK}\nBeta")
        self.assertEqual(right.versions.first().text, "ta")

    def test_previous_links_only_receipt_with_intact_residual_partition(self):
        resume, (first, middle, last), (second, right) = partitions(self.owner)
        receipt = confirm(self.owner, "fact", first.pk)
        Deletion.objects.filter(pk=receipt.pk).update(lineage={"links": receipt.lineage["links"]})
        before = capture(self.owner.pk)
        confirm(self.owner, "fact", last.pk)
        self.assertEqual(second.versions.first().text, "Be")
        self.assertEqual(right.versions.first().text, "ta")
        self.assertNotIn(MARK, str(recover(before)))

    def test_new_revision_reextracted_and_split_between_cuts(self):
        resume, (first, middle, last), (second, right) = partitions(self.owner)
        confirm(self.owner, "fact", first.pk)
        new = resume.versions.create(number=4, text=f"Keep\nOther\nBeta{MARK}")
        extract(self.owner, new, "local", {})
        copy = Fact.objects.get(source=new, line=3)
        leaf = split(self.owner, copy, "B", f"eta{MARK}")
        snapshot = capture(self.owner.pk)
        confirm(self.owner, "fact", last.pk)
        self.assertEqual(leaf.versions.first().text, "eta")
        self.assertEqual(right.versions.first().text, "ta")
        self.assertNotIn(MARK, str(recover(snapshot)))
        confirm(self.owner, "fact", right.pk)
        self.assertEqual(middle.versions.first().text, "Be")
        self.assertEqual(leaf.versions.first().text, "e")
        self.assertEqual(resume.versions.first().text.strip(), "Keep\nOther\nBe")


class PartitionDependencies(PrivateFiles, RewriteCase):
    def setUp(self):
        super().setUp()
        _, (first, middle, self.last), (second, self.right) = partitions(self.owner)
        change_fact(self.owner, self.right.pk, self.right.versions.first().pk, "confirm", {})
        self.selected = self.right.versions.first()
        _, _, self.linked = self.make_run_for(BASELINE, extra_facts=(self.selected,))
        self.draft = self.make_draft(self.linked)
        self.first = first

    def test_only_second_cut_revokes_right_branch_approval(self):
        self.generate(draft=self.draft)
        self.resolve_all(self.draft)
        approval = grant_approval(self.owner, self.draft.pk)
        first = confirm(self.owner, "fact", self.first.pk)
        self.assertNotIn(f"draft:{self.draft.pk}", first.affected)
        approval.refresh_from_db()
        self.assertEqual(approval.status, "valid")
        snapshot = capture(self.owner.pk)
        impact = Plan(self.owner, "fact", self.last.pk).impact
        self.assertEqual(impact["report_ids"], [self.linked.pk])
        self.assertEqual(impact["drafts"][0]["approval_ids"], [approval.pk])
        confirm(self.owner, "fact", self.last.pk)
        approval.refresh_from_db()
        self.draft.refresh_from_db()
        self.assertEqual(approval.status, "invalidated")
        self.assertEqual(self.draft.state, "needs_review")
        self.assertFalse(self.draft.generations.exists() or self.selected.selections.exists())
        self.assertEqual(self.right.versions.first().text, "ta")
        self.assertIsNone(self.right.versions.first().confirmed_at)
        self.assertEqual(MatchRun.objects.get(), self.run)
        self.assertNotIn(f"draft:{self.draft.pk}", recover(snapshot))
        for name, args in [("matching:report", [self.linked.pk]), ("rewriting:final", [self.draft.pk]),
                           ("rewriting:download", [self.draft.pk, approval.pk])]:
            self.assertEqual(self.client.post(reverse(name, args=args)).status_code, 404)

    def test_late_result_cannot_republish_after_second_cut(self):
        confirm(self.owner, "fact", self.first.pk)
        provider = FakeProvider(hook=lambda verify: confirm(self.owner, "fact", self.last.pk))
        with self.assertRaises(Http404):
            self.generate(draft=self.draft, provider=provider)
        self.assertEqual(MatchRun.objects.get(), self.run)
        self.assertFalse(self.draft.generations.exists())
        self.assertFalse(FactVersion.objects.filter(text__contains=MARK).exists())
