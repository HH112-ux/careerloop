"""Deleting edited additions must not redact the original document or PDF."""
from datetime import timedelta
from pathlib import Path

from django.contrib.auth import get_user_model
from django.http import Http404
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from facts.extraction import extract
from facts.models import Fact, FactVersion
from facts.services import change_fact
from facts.tests import synthetic_pdf
from matching.models import MatchRun
from rewriting.approvals import grant_approval
from rewriting.samples import BASELINE
from rewriting.tests import FakeProvider, RewriteCase
from workspace.models import Resume

from .archive import capture, restored
from .deletion import Plan
from .lifecycle import readable_resumes
from .models import Deletion
from .tasks import run_tasks
from .test_edited import edit
from .test_lineage import recover
from .test_split_edit import form_split
from .tests import PrivateFiles, confirm

ORIGIN = "KeepThisOrigin"


def upload(case, text=ORIGIN):
    case.client.force_login(case.owner)
    response = case.client.post(reverse("new_resume"), {
        "title": "original", "pdf": synthetic_pdf(text=text),
    })
    case.assertEqual(response.status_code, 302)
    resume = Resume.objects.get(user=case.owner, title="original")
    source = resume.versions.get()
    case.assertEqual(source.text, text)
    extract(case.owner, source, "local", {})
    return resume, Fact.objects.get(source=source)


class AdditionCase(PrivateFiles, TestCase):
    def setUp(self):
        super().setUp()
        self.owner = get_user_model().objects.create_user("extras")

    def open_document(self, text=ORIGIN):
        self.resume, self.parent = upload(self, text)
        self.path = Path(self.resume.original.path)
        self.pdf = self.path.read_bytes()
        self.url = reverse("original", args=[self.resume.pk])

    def assert_pdf(self, snapshot, keep=True):
        with restored(snapshot.pk) as directory:
            pdf = directory / f"{self.resume.pk}.pdf"
            self.assertEqual(pdf.exists(), keep)
            if keep:
                self.assertEqual(pdf.read_bytes(), self.pdf)

    def delete(self, fact):
        url = f"/retention/fact/{fact.pk}/"
        data = self.client.get(url + "impact/").json()
        for _ in range(2):
            response = self.client.post(url + "delete/", {"confirm": True, "token": data["token"]},
                                        content_type="application/json")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["status"], "deleted")
        self.assertEqual(self.client.get(reverse("facts:detail", args=[fact.pk])).status_code, 404)
        return data["impact"], Deletion.objects.get(kind="fact", resource_id=fact.pk)


class NestedCuts(AdditionCase):
    def nested_cut(self, left_first, *, with_sibling=False):
        base = ORIGIN + "." if with_sibling else ORIGIN
        self.open_document(base)
        parent = self.parent
        if with_sibling:
            edit(self, parent, f"{base} Peer.")
            sibling = form_split(self, parent, base, "Peer.")
        original_history = set(parent.versions.values_list("text", flat=True))
        old = edit(self, parent, f"{base} Extra.")
        left = form_split(self, parent, base, "Extra!")
        response = self.client.post(reverse("facts:detail", args=[left.pk]), {
            "action": "confirm", "version": left.versions.first().pk,
        })
        self.assertEqual(response.status_code, 302)
        self.assertIsNotNone(left.versions.first().confirmed_at)
        right = form_split(self, left, "Ex", "tra!")
        first, second = (left, right) if left_first else (right, left)
        before = capture(self.owner.pk)
        for index, target in enumerate((first, second)):
            impact, receipt = self.delete(target)
            self.assertEqual(impact["source_blocks"], {})
            self.assertEqual(impact["pdf_count"], 0)
            self.assertEqual(impact["resume_ids"], [])
            self.assertEqual(impact["resume_version_ids"], [])
            self.assertEqual(impact["revised_fact_ids"], [])
            self.assertIn(old.pk, impact["split_history_ids"])
            self.assertIn(parent.pk, impact["related_fact_ids"])
            self.assertIn(f"fact:{parent.pk}", receipt.affected)
            self.assertNotIn(f"resume:{self.resume.pk}", receipt.affected)
            self.assertEqual(self.path.read_bytes(), self.pdf)
            self.assertEqual(self.client.get(self.url).content, self.pdf)
            self.assertEqual(parent.versions.first().text, base)
            self.assertEqual(self.resume.versions.get().text, base)
            page = self.client.get(reverse("facts:detail", args=[parent.pk]))
            backlink = reverse("resume_version", args=[self.resume.pk, 1])
            self.assertContains(page, backlink)
            self.assertContains(self.client.get(backlink), base)
            if with_sibling:
                self.assertNotIn(f"fact:{sibling.pk}", receipt.affected)
                self.assertEqual(sibling.versions.get().text, "Peer.")
            if index == 0:
                self.assertNotIn("Extra", str(receipt.lineage))
                self.assertTrue(receipt.lineage["substitutions"])
                self.assertEqual(second.versions.first().text, "tra!" if left_first else "Ex")
                partial = base + (" tra." if left_first else " Ex")
                self.assertEqual(set(parent.versions.values_list("text", flat=True)), original_history | {partial})
                middle = capture(self.owner.pk)
                rows = recover(middle)
                self.assertIn(partial, [v["text"] for v in rows[f"fact:{parent.pk}"]["versions"]])
        with self.subTest("history"):
            self.assertEqual(set(parent.versions.values_list("text", flat=True)), original_history)
        for name, snap in [("before", before), ("middle", middle), ("after", capture(self.owner.pk))]:
            with self.subTest(name):
                self.assert_pdf(snap)
                rows = recover(snap)
                self.assertNotIn(f"fact:{left.pk}", rows)
                self.assertNotIn(f"fact:{right.pk}", rows)
                if with_sibling:
                    self.assertEqual(rows[f"fact:{sibling.pk}"]["versions"][0]["text"], "Peer.")
                key = f"fact:{parent.pk}"
                if name == "after":
                    self.assertEqual({v["text"] for v in rows[key]["versions"]}, original_history)
                else:
                    self.assertNotIn(key, rows)

    def test_nested_cut_left_first(self):
        self.nested_cut(True)

    def test_nested_cut_right_first(self):
        self.nested_cut(False)

    def test_nested_cut_preserves_existing_punctuation_and_sibling(self):
        self.nested_cut(True, with_sibling=True)

    def test_nested_cut_right_first_with_original_punctuation(self):
        self.nested_cut(False, with_sibling=True)


class AdditionTests(AdditionCase):
    def setUp(self):
        super().setUp()
        self.open_document()

    def check_added(self, suffix):
        old = edit(self, self.parent, f"{ORIGIN} {suffix}")
        child = form_split(self, self.parent, ORIGIN, "Extra!")
        current = self.parent.versions.first()
        before = capture(self.owner.pk)
        impact, receipt = self.delete(child)
        with self.subTest("preview"):
            self.assertEqual(impact["source_blocks"], {})
            self.assertEqual(impact["resume_ids"], [])
            self.assertEqual(impact["resume_version_ids"], [])
            self.assertEqual(impact["pdf_count"], 0)
            self.assertEqual(impact["split_history_ids"], [old.pk])
            self.assertEqual(impact["related_fact_ids"], [self.parent.pk])
            self.assertEqual(impact["revised_fact_ids"], [])
        with self.subTest("ledger"):
            self.assertEqual(set(receipt.affected), {f"fact:{child.pk}", f"fact:{self.parent.pk}"})
        with self.subTest("history"):
            self.assertEqual(self.parent.versions.first(), current)
            self.assertEqual(set(self.parent.versions.values_list("text", flat=True)), {ORIGIN})
            self.assertNotContains(self.client.get(reverse("facts:detail", args=[self.parent.pk])), "Extra")
        with self.subTest("original"):
            self.assertEqual(list(self.resume.versions.values_list("text", flat=True)), [ORIGIN])
            self.assertEqual(self.parent.quote, ORIGIN)
        with self.subTest("disk"):
            self.assertTrue(self.path.exists())
            self.assertEqual(self.path.read_bytes(), self.pdf)
        with self.subTest("link"):
            response = self.client.get(self.url)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.content, self.pdf)
        for name, snapshot in [("before", before), ("after", capture(self.owner.pk))]:
            with self.subTest(name):
                self.assert_pdf(snapshot)
                self.assertNotIn("Extra", str(recover(snapshot)))

    def test_addition_control(self):
        self.check_added("Extra")

    def test_addition_punctuation_replaced(self):
        self.check_added("Extra.")

    def test_corrected_suffix_matches_inside_original(self):
        old = edit(self, self.parent, f"{ORIGIN} Origi.")
        child = form_split(self, self.parent, ORIGIN, "Origin")
        before = capture(self.owner.pk)
        impact, receipt = self.delete(child)
        with self.subTest("preview"):
            self.assertEqual(impact["source_blocks"], {})
            self.assertEqual(impact["pdf_count"], 0)
            self.assertEqual(impact["split_history_ids"], [old.pk])
            self.assertEqual(impact["revised_fact_ids"], [])
        with self.subTest("source"):
            self.assertNotIn(f"resume:{self.resume.pk}", receipt.affected)
            self.assertEqual(self.client.get(self.url).content, self.pdf)
        with self.subTest("history"):
            self.assertEqual(set(self.parent.versions.values_list("text", flat=True)), {ORIGIN})
        for name, snapshot in [("before", before), ("after", capture(self.owner.pk))]:
            with self.subTest(name):
                self.assert_pdf(snapshot)
                self.assertNotIn("Origi.", str(recover(snapshot)))

    def test_original_deleted_first_preserves_corrected_suffix(self):
        edit(self, self.parent, f"{ORIGIN} Origi.")
        extra = form_split(self, self.parent, ORIGIN, "Origin")
        before = capture(self.owner.pk)
        impact, receipt = self.delete(self.parent)
        self.assertEqual(impact["pdf_count"], 1)
        self.assertNotIn(f"fact:{extra.pk}", receipt.affected)
        self.assertFalse(self.path.exists())
        self.assertEqual(extra.versions.get().text, "Origin")
        for snap in (before, capture(self.owner.pk)):
            self.assert_pdf(snap, keep=False)
            self.assertIn("Origin", str(recover(snap)[f"fact:{extra.pk}"]))

    def test_corrected_prefix_matches_inside_original(self):
        edit(self, self.parent, f"Kee. {ORIGIN}")
        original = form_split(self, self.parent, "Keep", ORIGIN)
        before = capture(self.owner.pk)
        impact, receipt = self.delete(self.parent)
        self.assertEqual(impact["source_blocks"], {})
        self.assertEqual(impact["pdf_count"], 0)
        self.assertNotIn(f"fact:{original.pk}", receipt.affected)
        self.assertEqual(original.versions.get().text, ORIGIN)
        self.assertEqual(self.path.read_bytes(), self.pdf)
        self.assert_pdf(before)
        self.assert_pdf(capture(self.owner.pk))
        self.delete(original)
        self.assertFalse(self.path.exists())

    def test_shortened_suffix_clears_omitted_letters_in_history(self):
        original = edit(self, self.parent, f"{ORIGIN} Extra.")
        extra = form_split(self, self.parent, ORIGIN, "Ext.")
        before = capture(self.owner.pk)
        impact, _ = self.delete(extra)
        self.assertEqual(impact["split_history_ids"], [original.pk])
        self.assertEqual(impact["pdf_count"], 0)
        self.assertEqual(self.path.read_bytes(), self.pdf)
        self.assert_pdf(before)
        after = capture(self.owner.pk)
        self.assert_pdf(after)
        versions = recover(after)[f"fact:{self.parent.pk}"]["versions"]
        self.assertEqual({v["text"] for v in versions}, {ORIGIN})

    def test_both_changed_fields_cannot_share_a_source_interval(self):
        old = edit(self, self.parent, f"{ORIGIN} Origi.")
        extra = form_split(self, self.parent, ORIGIN + "!", "Origin")
        impact, _ = self.delete(extra)
        self.assertEqual(impact["source_blocks"], {})
        self.assertEqual(impact["split_history_ids"], [old.pk])
        self.assertEqual(impact["revised_fact_ids"], [])
        self.assertEqual(self.parent.versions.first().text, ORIGIN + "!")
        self.assertEqual(self.path.read_bytes(), self.pdf)
        self.assertNotIn("Origi.", str(recover(capture(self.owner.pk))))

    def test_corrected_addition_same_as_full_source_in_shifted_copy(self):
        second = self.resume.versions.create(number=2, text=f"Keep\n{ORIGIN}")
        extract(self.owner, second, "local", {})
        copy = Fact.objects.get(source=second, line=2)
        old = edit(self, self.parent, f"{ORIGIN} KeepThisOrigi.")
        extra = form_split(self, self.parent, ORIGIN + "!", ORIGIN)
        before = capture(self.owner.pk)
        impact, receipt = self.delete(extra)
        self.assertEqual(impact["source_blocks"], {})
        self.assertEqual(impact["split_history_ids"], [old.pk])
        self.assertNotIn(f"fact:{copy.pk}", receipt.affected)
        self.assertEqual(self.parent.versions.first().text, ORIGIN + "!")
        self.assertEqual(copy.versions.get().text, ORIGIN)
        self.assert_pdf(before)
        self.assert_pdf(capture(self.owner.pk))
        impact, _ = self.delete(copy)
        self.assertEqual(impact["revised_fact_ids"], [self.parent.pk])
        self.assertEqual(self.parent.versions.first().text, "!")
        self.assertFalse(self.path.exists())

    def test_shortening_one_added_word_preserves_separate_history(self):
        old = edit(self, self.parent, f"{ORIGIN} Extra. Preserve")
        extra = form_split(self, self.parent, ORIGIN, "Ext.")
        self.delete(extra)
        old.refresh_from_db()
        self.assertEqual(old.text.split(), [ORIGIN, "Preserve"])
        self.assertEqual(self.parent.versions.first().text, ORIGIN)
        self.assertEqual(self.path.read_bytes(), self.pdf)

    def test_shortened_suffix_with_punctuation_on_other_side(self):
        old = edit(self, self.parent, f"{ORIGIN} Extra.")
        extra = form_split(self, self.parent, ORIGIN + "!", "Ext.")
        impact, _ = self.delete(extra)
        self.assertEqual(impact["split_history_ids"], [old.pk])
        old.refresh_from_db()
        self.assertEqual(old.text, ORIGIN)
        self.assertEqual(self.parent.versions.first().text, ORIGIN + "!")
        self.assertEqual(self.path.read_bytes(), self.pdf)

    def test_existing_left_punctuation_stays_with_its_verbatim_side(self):
        old = edit(self, self.parent, f"{ORIGIN}! Extra.")
        extra = form_split(self, self.parent, ORIGIN + "!", "Extra!")
        impact, _ = self.delete(extra)
        self.assertEqual(impact["split_history_ids"], [old.pk])
        old.refresh_from_db()
        self.assertEqual(old.text, ORIGIN + "!")
        self.assertEqual(self.parent.versions.first().text, ORIGIN + "!")
        self.assertEqual(self.path.read_bytes(), self.pdf)

    def test_complete_parent_copy_is_still_a_copy_after_an_edit(self):
        old = edit(self, self.parent, f"{ORIGIN} Extra.")
        copy = form_split(self, self.parent, ORIGIN, old.text)
        impact, _ = self.delete(self.parent)
        self.assertEqual(impact["revised_fact_ids"], [copy.pk])
        self.assertEqual(copy.versions.first().text, "Extra.")
        self.assertFalse(self.path.exists())
        self.assertNotIn(ORIGIN, str(recover(capture(self.owner.pk))))

    def test_expiry_of_only_an_addition_does_not_block_the_pdf(self):
        edit(self, self.parent, f"{ORIGIN} Extra.")
        extra = form_split(self, self.parent, ORIGIN, "Extra!")
        before = capture(self.owner.pk)
        expired = timezone.now() - timedelta(days=90)
        Fact.objects.filter(pk=extra.pk).update(last_used_at=expired)
        self.assertTrue(readable_resumes(self.owner.pk).filter(pk=self.resume.pk).exists())
        self.assert_pdf(before)
        self.assertNotIn("Extra", str(recover(before)))
        self.assertEqual(run_tasks("expire")["expired"], 1)
        self.assertEqual(self.path.read_bytes(), self.pdf)
        self.assertEqual(set(self.parent.versions.values_list("text", flat=True)), {ORIGIN})
        Fact.objects.filter(pk=self.parent.pk).update(last_used_at=expired)
        self.assertFalse(readable_resumes(self.owner.pk).filter(pk=self.resume.pk).exists())
        self.assert_pdf(before, keep=False)
        self.assertEqual(run_tasks("expire")["expired"], 1)
        self.assertFalse(self.path.exists())

    def test_deleted_punctuation_in_the_added_text(self):
        edit(self, self.parent, f"{ORIGIN} Extra.")
        extra = form_split(self, self.parent, ORIGIN, "Extra")
        self.delete(extra)
        self.assertEqual(set(self.parent.versions.values_list("text", flat=True)), {ORIGIN})
        self.assertEqual(self.path.read_bytes(), self.pdf)

    def test_both_fields_change_only_added_punctuation(self):
        edit(self, self.parent, f"{ORIGIN} Extra.")
        extra = form_split(self, self.parent, ORIGIN + "!", "Extra?")
        impact, _ = self.delete(extra)
        self.assertEqual(impact["source_blocks"], {})
        self.assertEqual(impact["revised_fact_ids"], [])
        self.assertEqual(self.parent.versions.first().text, ORIGIN + "!")
        self.assertFalse(self.parent.versions.filter(text__contains="Extra").exists())
        self.assertEqual(self.path.read_bytes(), self.pdf)
        self.assertNotIn("Extra", str(recover(capture(self.owner.pk))))

    def test_only_added_branch_is_corrected_across_edit_history(self):
        edit(self, self.parent, f"{ORIGIN} Extra.")
        edit(self, self.parent, f"{ORIGIN} Extra!")
        extra = form_split(self, self.parent, ORIGIN, "Ext.")
        impact, _ = self.delete(extra)
        self.assertEqual(impact["source_blocks"], {})
        self.assertEqual(set(self.parent.versions.values_list("text", flat=True)), {ORIGIN})
        self.assertEqual(self.path.read_bytes(), self.pdf)

    def test_original_removed_first_preserves_edited_addition(self):
        edit(self, self.parent, f"{ORIGIN} Extra.")
        extra = form_split(self, self.parent, ORIGIN, "Extra!")
        before = capture(self.owner.pk)
        impact, receipt = self.delete(self.parent)
        self.assertEqual(impact["source_blocks"], {str(self.parent.source_id): ["b1"]})
        self.assertEqual(impact["pdf_count"], 1)
        self.assertIn(f"resume:{self.resume.pk}", receipt.affected)
        self.assertNotIn(f"fact:{extra.pk}", receipt.affected)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertFalse(self.resume.versions.filter(text__contains=ORIGIN).exists())
        self.assertEqual(extra.versions.get().text, "Extra!")
        for snapshot in (before, capture(self.owner.pk)):
            self.assert_pdf(snapshot, keep=False)
            rows = recover(snapshot)
            self.assertNotIn(ORIGIN, str(rows))
            self.assertIn("Extra!", str(rows[f"fact:{extra.pk}"]))
        self.delete(extra)
        self.assertFalse(Fact.objects.exists())
        self.assertNotIn("Extra", str(recover(before)))

    def test_addition_removed_first_then_original(self):
        edit(self, self.parent, f"{ORIGIN} Extra.")
        extra = form_split(self, self.parent, ORIGIN, "Extra!")
        self.delete(extra)
        self.assertEqual(set(self.parent.versions.values_list("text", flat=True)), {ORIGIN})
        between = capture(self.owner.pk)
        self.assert_pdf(between)
        impact, _ = self.delete(self.parent)
        self.assertEqual(impact["pdf_count"], 1)
        self.assertFalse(self.path.exists())
        self.assert_pdf(between, keep=False)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertNotIn(ORIGIN, str(recover(capture(self.owner.pk))))

    def test_prepend_change_and_delete_retained_left(self):
        edit(self, self.parent, f"Extra. {ORIGIN}")
        original = form_split(self, self.parent, "Extra!", ORIGIN)
        before = capture(self.owner.pk)
        impact, receipt = self.delete(self.parent)
        self.assertEqual(impact["source_blocks"], {})
        self.assertNotIn(f"fact:{original.pk}", receipt.affected)
        self.assertEqual(original.versions.first().text, ORIGIN)
        self.assertEqual(self.client.get(self.url).content, self.pdf)
        self.assert_pdf(before)
        self.assertNotIn("Extra", str(recover(before)))
        self.delete(original)
        self.assertFalse(self.path.exists())

    def test_nested_insertions_and_shifted_extraction_preserve_both_sources(self):
        second = self.resume.versions.create(number=2, text=f"Keep\n{ORIGIN}")
        extract(self.owner, second, "local", {})
        other = Fact.objects.get(source=second, line=2)
        edit(self, other, f"{ORIGIN} Extra.")
        edit(self, self.parent, f"{ORIGIN} Extra.")
        edit(self, self.parent, f"{ORIGIN} Extra?")
        extra = form_split(self, self.parent, ORIGIN, "Extra!")
        edit(self, extra, "Extra! Branch.")
        branch = form_split(self, extra, "Extra!", "Branch!")
        before = capture(self.owner.pk)
        impact, receipt = self.delete(branch)
        self.assertEqual(impact["source_blocks"], {})
        self.assertEqual(impact["related_fact_ids"], [extra.pk])
        self.assertNotIn(f"fact:{other.pk}", receipt.affected)
        self.assertNotIn("Branch", str(recover(before)))
        self.assertFalse(extra.versions.filter(text__contains="Branch").exists())
        self.assertEqual(extra.versions.first().text, "Extra!")
        impact, receipt = self.delete(extra)
        self.assertEqual(impact["source_blocks"], {})
        self.assertEqual(impact["related_fact_ids"], [self.parent.pk])
        self.assertEqual(impact["revised_fact_ids"], [])
        self.assertEqual(set(self.parent.versions.values_list("text", flat=True)), {ORIGIN})
        self.assertEqual(other.versions.first().text, f"{ORIGIN} Extra.")
        self.assertNotIn(f"fact:{other.pk}", receipt.affected)
        self.assertEqual(self.path.read_bytes(), self.pdf)
        self.assert_pdf(before)
        self.assert_pdf(capture(self.owner.pk))
        impact, _ = self.delete(self.parent)
        self.assertEqual(impact["revised_fact_ids"], [other.pk])
        self.assertEqual(other.versions.first().text, "Extra.")
        self.assertFalse(self.path.exists())
        self.assertNotIn(ORIGIN, str(recover(capture(self.owner.pk))))

    def test_addition_corrected_after_split_clears_old_versions(self):
        old = edit(self, self.parent, f"{ORIGIN} Extra.")
        change_fact(self.owner, self.parent.pk, old.pk, "confirm", {})
        selected = self.parent.versions.first()
        extra = form_split(self, self.parent, ORIGIN, "Extra!")
        edit(self, extra, "Extra! Added")
        snapshot = capture(self.owner.pk)
        impact, _ = self.delete(extra)
        self.assertEqual(impact["split_history_ids"], [old.pk, selected.pk])
        selected.refresh_from_db()
        self.assertIsNone(selected.confirmed_at)
        self.assertEqual(selected.text, ORIGIN)
        self.assertNotIn("Extra", str(recover(snapshot)))
        self.assertNotIn("Extra", str(recover(capture(self.owner.pk))))
        self.assertEqual(self.client.get(self.url).content, self.pdf)


class AdditionDependencies(PrivateFiles, RewriteCase):
    def setUp(self):
        super().setUp()
        self.resume, self.parent = upload(self)
        self.path = Path(self.resume.original.path)
        self.pdf = self.path.read_bytes()
        edit(self, self.parent, f"{ORIGIN} Extra.")
        self.extra = form_split(self, self.parent, ORIGIN, "Extra!")
        self.linked, self.draft = self.select_draft(self.extra)

    def select_draft(self, fact):
        change_fact(self.owner, fact.pk, fact.versions.first().pk, "confirm", {})
        _, _, run = self.make_run_for(BASELINE, extra_facts=(fact.versions.first(),))
        return run, self.make_draft(run)

    def test_approval_scope_and_restore_for_addition_only(self):
        other, independent = self.select_draft(self.parent)
        approvals = []
        for draft in [self.draft, independent]:
            self.generate(draft=draft)
            self.resolve_all(draft)
            approvals.append(grant_approval(self.owner, draft.pk))
        old = capture(self.owner.pk)
        plan = Plan(self.owner, "fact", self.extra.pk)
        self.assertEqual(plan.impact["report_ids"], [self.linked.pk])
        self.assertEqual(plan.impact["drafts"][0]["approval_ids"], [approvals[0].pk])
        self.assertEqual(plan.impact["pdf_count"], 0)
        receipt = confirm(self.owner, "fact", self.extra.pk)
        self.assertNotIn(f"draft:{independent.pk}", receipt.affected)
        for approval in approvals:
            approval.refresh_from_db()
        self.assertEqual([a.status for a in approvals], ["invalidated", "valid"])
        self.assertTrue(MatchRun.objects.filter(pk=other.pk).exists())
        self.assertTrue(self.parent.versions.first().confirmed_at)
        self.assertEqual(self.path.read_bytes(), self.pdf)
        for snap in [old, capture(self.owner.pk)]:
            rows = recover(snap)
            self.assertNotIn("Extra", str(rows))
            self.assertIn(f"resume:{self.resume.pk}", rows)
            with restored(snap.pk) as directory:
                self.assertEqual((directory / f"{self.resume.pk}.pdf").read_bytes(), self.pdf)
        for name, args in [("matching:report", [self.linked.pk]), ("rewriting:final", [self.draft.pk]),
                           ("rewriting:download", [self.draft.pk, approvals[0].pk])]:
            self.assertEqual(self.client.post(reverse(name, args=args)).status_code, 404)

    def test_inflight_task_cannot_publish_deleted_addition(self):
        provider = FakeProvider(hook=lambda verify: confirm(self.owner, "fact", self.extra.pk))
        with self.assertRaises(Http404):
            self.generate(draft=self.draft, provider=provider)
        self.assertFalse(self.draft.generations.exists())
        self.assertEqual(MatchRun.objects.get(), self.run)
        self.assertFalse(FactVersion.objects.filter(text__contains="Extra").exists())
        self.assertEqual(self.path.read_bytes(), self.pdf)
