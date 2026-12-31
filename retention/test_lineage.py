"""Regression probes for nested, branching and repeated fact splits."""
from datetime import timedelta
import json
from pathlib import Path
from unittest.mock import patch
import sqlite3

from django.contrib.auth import get_user_model
from django.http import Http404
from django.test import TestCase
from django.utils import timezone
from django.urls import reverse

from facts.extraction import extract
from facts.models import Fact
from facts.services import append_version, change_fact, current_versions
from facts.tests import synthetic_pdf
from matching.models import MatchRun
from rewriting.approvals import grant_approval
from rewriting.models import RewriteGeneration
from rewriting.services import RewriteUnavailable
from rewriting.tests import FakeProvider, RewriteCase
from workspace.models import Resume

from .archive import capture, path_for, restored
from .deletion import Plan
from .models import Deletion
from .tasks import run_tasks
from .tests import PrivateFiles, confirm

MARK = "QA_ERASE_C"


def split(owner, parent, left, right):
    old = parent.versions.first()
    change_fact(owner, parent.pk, old.pk, "split", {
        "text": left, "category": "skill", "second_text": right, "second_category": "skill",
    })
    return Fact.objects.get(split_from=old)


def recover(snapshot):
    with restored(snapshot.pk) as directory:
        db = sqlite3.connect(directory / "recovered.sqlite3")
        try:
            return {name: json.loads(value) for name, value in db.execute("select * from resources")}
        finally:
            db.close()


class LineageTests(PrivateFiles, TestCase):
    def setUp(self):
        super().setUp()
        self.owner = get_user_model().objects.create_user("split-probe")
        self.client.force_login(self.owner)
        result = self.client.post(reverse("new_resume"), {
            "title": "synthetic", "pdf": synthetic_pdf(text=f"Alpha Beta {MARK}"),
        })
        self.assertEqual(result.status_code, 302)
        self.resume = Resume.objects.get(user=self.owner)
        self.rev = self.resume.versions.get()
        self.assertEqual(self.rev.text, f"Alpha Beta {MARK}")
        extract(self.owner, self.rev, "local", {})
        self.root_fact = Fact.objects.get(source=self.rev)

    def test_nested_leaf_online_preview_tombstone_and_recovery(self):
        path = Path(self.resume.original.path)
        a = self.root_fact
        b = split(self.owner, a, "Alpha", f"Beta {MARK}")
        c = split(self.owner, b, "Beta", MARK)
        old = sorted([a.versions.last().pk, b.versions.last().pk])
        snapshot = capture(self.owner.pk)
        url = f"/retention/fact/{c.pk}/"
        preview = self.client.get(url + "impact/").json()
        data = {"confirm": True, "token": preview["token"]}
        for _ in range(2):
            response = self.client.post(url + "delete/", data, content_type="application/json")
            self.assertEqual(response.json()["status"], "deleted")
        receipt = Deletion.objects.get()
        self.assertFalse(path.exists())
        with self.subTest("preview"):
            self.assertEqual(preview["impact"]["split_history_ids"], old)
        with self.subTest("ledger"):
            self.assertTrue({f"fact:{f.pk}" for f in (a, b, c)} <= set(receipt.affected))
        for fact, value in [(a, "Alpha"), (b, "Beta")]:
            with self.subTest("online", fact=fact.pk):
                page = self.client.get(reverse("facts:detail", args=[fact.pk]))
                self.assertContains(page, value)
                self.assertNotContains(page, MARK)
        self.assertEqual(self.client.get(reverse("facts:detail", args=[c.pk])).status_code, 404)
        with self.subTest("restore"):
            self.assertNotIn(MARK, str(recover(snapshot)))

    def test_deep_manual_chain_preserves_pre_edit_history_and_sibling(self):
        root = Fact.objects.create(source=self.rev, origin="manual")
        independent = append_version(root, "skill", "unrelated earlier wording")
        parts = [f"part{i}" for i in range(25)] + [MARK]
        change_fact(self.owner, root.pk, independent.pk, "edit",
                    {"category": "skill", "text": " ".join(parts)})
        left = root
        affected = []
        ancestors = []
        for i in range(len(parts) - 1):
            ancestors.append(left)
            affected.append(left.versions.first().pk)
            left = split(self.owner, left, parts[i], " ".join(parts[i + 1:]))
        sibling = split(self.owner, root, "short", f"{MARK}_KEEP")
        manual = Fact.objects.create(source=self.rev, origin="manual")
        append_version(manual, "skill", MARK)
        other = get_user_model().objects.create_user("foreign")
        foreign = Resume.objects.create(user=other, title="foreign").versions.create(number=1, text=MARK)
        independent_fact = Fact.objects.create(source=foreign, origin="local", line=1)
        append_version(independent_fact, "skill", MARK)
        plan = Plan(self.owner, "fact", left.pk)
        self.assertEqual(plan.split_history, sorted(affected))
        archive = capture(self.owner.pk)
        receipt = confirm(self.owner, "fact", left.pk)
        self.assertEqual(set(receipt.affected), {f"fact:{f.pk}" for f in [left, *ancestors]})
        independent.refresh_from_db()
        self.assertEqual(independent.text, "unrelated earlier wording")
        self.assertEqual(self.rev.text, f"Alpha Beta {MARK}")
        self.assertEqual(sibling.versions.get().text, f"{MARK}_KEEP")
        self.assertEqual(independent_fact.versions.get().text, MARK)
        self.assertEqual(manual.versions.get().text, MARK)
        rows = recover(archive)
        self.assertIn(f"fact:{sibling.pk}", rows)
        self.assertIn(f"fact:{manual.pk}", rows)
        self.assertFalse(set(rows).intersection(receipt.affected))
        self.assertEqual(root.versions.first().text, "short")

    def test_severed_manual_branch_and_affected_current_copy(self):
        a = Fact.objects.create(source=self.rev, origin="manual")
        append_version(a, "skill", f"Alpha Beta {MARK}")
        b = split(self.owner, a, "Alpha", f"Beta {MARK}")
        c = split(self.owner, b, "Beta", MARK)
        d = split(self.owner, a, "Alpha", f"Also {MARK}")
        e = split(self.owner, d, f"Also {MARK}", "clean branch")
        old = d.versions.first()
        change_fact(self.owner, d.pk, old.pk, "confirm", {})
        selected = d.versions.first()
        confirm(self.owner, "fact", b.pk)
        c.refresh_from_db()
        self.assertIsNone(c.split_from_id)
        self.assertEqual(d.versions.first(), selected)
        old_snapshot = capture(self.owner.pk)
        preview = Plan(self.owner, "fact", c.pk)
        self.assertEqual(preview.impact["revised_fact_ids"], [d.pk])
        self.assertEqual(preview.impact["related_fact_ids"], [d.pk])
        confirm(self.owner, "fact", c.pk)
        self.assertEqual(d.versions.first().text, "Also")
        self.assertIsNone(d.versions.first().confirmed_at)
        self.assertFalse(d.versions.filter(text__contains=MARK).exists())
        self.assertEqual(e.versions.first().text, "clean branch")
        stale = self.client.post(reverse("facts:detail", args=[d.pk]), {
            "action": "edit", "version": selected.pk, "text": selected.text, "category": "skill",
        })
        self.assertEqual(stale.status_code, 409)
        self.assertNotIn(MARK.encode(), stale.content)
        self.assertNotIn(f"fact:{d.pk}", recover(old_snapshot))

    def test_cross_revision_copy_and_expired_leaf_do_not_return(self):
        a = self.root_fact
        b = split(self.owner, a, "Alpha", f"Beta {MARK}")
        c = split(self.owner, b, "Beta", MARK)
        v2 = self.resume.versions.create(number=2, text=f"Keep line\nAlpha Beta {MARK}")
        extract(self.owner, v2, "local", {})
        keep = Fact.objects.get(source=v2, line=1)
        copy = Fact.objects.get(source=v2, line=2)
        snapshot = capture(self.owner.pk)
        Fact.objects.filter(pk=c.pk).update(last_used_at=timezone.now() - timedelta(days=90))
        self.assertNotIn(MARK, str(recover(snapshot)))
        self.assertFalse(current_versions(self.owner).filter(fact=copy).exists())
        self.assertTrue(current_versions(self.owner).filter(fact=keep).exists())
        self.assertEqual(run_tasks("expire")["expired"], 1)
        self.assertNotIn(MARK, str(recover(snapshot)))
        self.assertFalse(self.resume.versions.filter(text__contains=MARK).exists())
        self.assertEqual(copy.versions.first().text, "Alpha Beta")
        v2.refresh_from_db()
        self.assertEqual(v2.text.strip(), "Keep line\nAlpha Beta")
        self.assertEqual(keep.versions.get().text, "Keep line")
        self.assertNotIn(f"fact:{keep.pk}", Deletion.objects.get().affected)
        self.assertEqual(run_tasks("expire")["expired"], 0)

    def test_legacy_receipt_repairs_ancestors_and_newer_contaminated_archives(self):
        a = self.root_fact
        b = split(self.owner, a, "Alpha", f"Beta {MARK}")
        c = split(self.owner, b, "Beta", MARK)
        before = capture(self.owner.pk)
        # Reproduce the previous release after it erased only the direct parent.
        b.versions.filter(number=1).update(text="")
        self.rev.text = "\n"
        self.rev.save(update_fields=["text"])
        self.resume.original.delete()
        deleted_pk = c.pk
        c.delete()
        receipt = Deletion.objects.create(
            owner_id=self.owner.pk, kind="fact", resource_id=deleted_pk, reason="confirmed",
            affected=[f"fact:{deleted_pk}", f"fact:{b.pk}", f"resume:{self.resume.pk}"],
            purge_by=timezone.now() + timedelta(days=30), purged_at=timezone.now(),
        )
        with patch("retention.archive.reconcile"):
            after = capture(self.owner.pk)
        self.assertEqual(after.watermark, receipt.pk)
        self.assertNotIn(MARK, str(recover(after)))
        self.assertNotIn(MARK, str(recover(before)))
        page = self.client.get(reverse("facts:detail", args=[a.pk]))
        self.assertNotContains(page, MARK)
        self.assertContains(page, "Alpha")
        receipt.refresh_from_db()
        self.assertIn(f"fact:{a.pk}", receipt.affected)
        self.assertIsNone(receipt.purged_at)
        self.assertFalse(Deletion.objects.exclude(pk=receipt.pk).exists())
        clean = capture(self.owner.pk)
        self.assertEqual(run_tasks("purge")["purged_archives"], 2)
        self.assertFalse(path_for(before).exists() or path_for(after).exists())
        self.assertEqual(run_tasks("purge")["purged_archives"], 0)
        self.assertIn(f"fact:{a.pk}", recover(clean))


class LineageDependencies(PrivateFiles, RewriteCase):
    def branch(self):
        b = split(self.owner, self.f2.fact, "独立核对重复报名记录", "并向负责人解释口径。")
        return split(self.owner, b, "并向负责人", "解释口径。")

    def test_historical_ancestor_reference_blocks_approval_export_and_model_reuse(self):
        _, _, draft = self.generate()
        self.resolve_all(draft)
        approval = grant_approval(self.owner, draft.pk)
        c = self.branch()
        snapshot = capture(self.owner.pk)
        preview = Plan(self.owner, "fact", c.pk)
        self.assertIn(self.f2.pk, preview.split_history)
        self.assertEqual(preview.impact["report_ids"], [self.run.pk])
        self.assertEqual(preview.impact["drafts"][0]["approval_ids"], [approval.pk])
        receipt = confirm(self.owner, "fact", c.pk)
        approval.refresh_from_db()
        draft.refresh_from_db()
        self.assertEqual(approval.status, "invalidated")
        self.assertEqual(draft.state, "needs_review")
        self.assertFalse(draft.generations.exists() or draft.proposals.exists())
        self.assertNotIn(self.f2.pk, draft.fact_version_ids)
        self.assertIn(f"draft:{draft.pk}", receipt.affected)
        self.assertNotIn(f"draft:{draft.pk}", recover(snapshot))
        self.assertFalse(self.f2.selections.exists())
        for name, args in [("matching:report", [self.run.pk]), ("rewriting:final", [draft.pk]),
                           ("rewriting:download", [draft.pk, approval.pk])]:
            self.assertEqual(self.client.post(reverse(name, args=args)).status_code, 404)
        self.assertRaises(RewriteUnavailable, self.make_draft, self.run)

    def test_inflight_generation_cannot_publish_from_ancestor(self):
        draft = self.make_draft()
        def delete_leaf(verify):
            leaf = self.branch()
            confirm(self.owner, "fact", leaf.pk)
        self.assertRaises(Http404, self.generate, draft=draft, provider=FakeProvider(hook=delete_leaf))
        self.assertFalse(RewriteGeneration.objects.exists() or MatchRun.objects.exists())
