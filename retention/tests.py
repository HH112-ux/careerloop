"""Offline M7 contract and integration drills using only synthetic data."""
import io
import json
from datetime import timedelta
from pathlib import Path
import sqlite3
import tempfile
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.core.files.storage import FileSystemStorage
from django.core.management import call_command
from django.http import Http404
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from facts.extraction import ParseError, save_lines
from facts.models import Fact, ParseConsent, Selection
from facts.services import append_version, change_fact
from facts.tests import synthetic_pdf
from matching.inputs import InputUnavailable, read_inputs
from matching.models import MatchRun
from matching.services import selection_for_run
from rewriting.approvals import grant_approval
from rewriting.models import RewriteApproval, RewriteDraft, RewriteGeneration
from rewriting.samples import BASELINE, DETAIL, ROSTER, SUMMARY, no_changes_json
from rewriting.services import accept_proposal, start_generation
from rewriting.tests import FakeProvider, RewriteCase
from workspace.discovery.refresh import finish
from workspace.models import Job, ModelConfig, Resume, SearchIntent, SourceGate, SourceRun

from .archive import capture, path_for, restored
from .deletion import Plan, erase
from .lifecycle import LIFETIME
from .models import Archive, Deletion, Reminder
from .tasks import run_tasks


def confirm(owner, kind, pk):
    return erase(owner.pk, kind, pk, token=Plan(owner, kind, pk).token)


class PrivateFiles:
    def setUp(self):
        super().setUp()
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(self.settings(PRIVATE_DIR=self.root, RETENTION_ARCHIVE_DIR=self.root / "vault"))
        self.storage = FileSystemStorage(location=self.root / "originals")
        self.enterContext(patch.object(Resume._meta.get_field("original"), "storage", self.storage))

    def original(self, resume):
        resume.original.storage = self.storage
        resume.original.save("example.pdf", synthetic_pdf())
        return Path(resume.original.path)


class LifecycleTests(PrivateFiles, TestCase):
    def setUp(self):
        super().setUp()
        self.owner = get_user_model().objects.create_user("test-owner")
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.owner)
        self.start = timezone.now()
        self.resume = Resume.objects.create(user=self.owner, title="synthetic", last_used_at=self.start)
        self.version = self.resume.versions.create(text=SUMMARY, number=1)
        self.url = f"/retention/resume/{self.resume.pk}/"
        self.csrf = self.client.get("/retention/").json()["csrf_token"]

    def post(self, url, **data):
        return self.client.post(url, data, content_type="application/json", HTTP_X_CSRFTOKEN=self.csrf)

    def test_windows_retain_stale_job_and_retries(self):
        before = self.start + timedelta(days=83)
        self.assertEqual(run_tasks(now=before - timedelta(microseconds=1))["reminders"], 0)
        for day, count in [(83, 1), (83, 0), (88, 0), (89, 1), (89, 0)]:
            self.assertEqual(run_tasks(now=self.start + timedelta(days=day))["reminders"], count)
        self.assertEqual({r["days"] for r in self.client.get("/retention/").json()["reminders"]}, {1, 7})
        now = self.start + timedelta(days=89, seconds=1)
        with patch("django.utils.timezone.now", return_value=now):
            self.client.force_login(self.owner)
            self.assertEqual(self.post(self.url + "renew/").status_code, 200)
        self.assertFalse(Reminder.objects.exists())
        self.assertEqual(run_tasks(now=self.start + LIFETIME)["expired"], 0)
        self.assertIsNone(erase(self.owner.pk, "resume", self.resume.pk,
                                expired=True, now=self.start + LIFETIME))
        self.assertEqual(run_tasks(now=now + timedelta(days=89))["reminders"], 1)
        self.assertEqual(Reminder.objects.get().days, 1)
        self.assertEqual(run_tasks(now=now + LIFETIME)["expired"], 1)
        self.assertEqual(run_tasks(now=now + LIFETIME)["expired"], 0)
        self.assertFalse(Reminder.objects.exists())

    def test_csrf_isolation_preview_and_receipt(self):
        url = self.url + "delete/"
        preview = self.client.get(self.url + "impact/").json()
        for target in [url, self.url + "renew/", "/retention/account/close/"]:
            response = self.client.post(target, {}, content_type="application/json")
            self.assertEqual(response.json()["error"]["code"], "csrf_failed")
        for confirm_value in [False, "true", 1]:
            self.assertEqual(self.post(url, token=preview["token"], confirm=confirm_value).status_code, 400)
        other = get_user_model().objects.create_user("other")
        foreign = Client()
        foreign.force_login(other)
        self.assertEqual(foreign.get(self.url + "impact/").status_code, 404)
        self.assertEqual(foreign.post(url, {"confirm": True, "token": preview["token"]},
                                      content_type="application/json").status_code, 404)
        self.assertEqual(Client().get(self.url).status_code, 401)
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertEqual(self.post(url, confirm=True, token="stale").status_code, 409)
        for _ in range(2):
            self.assertEqual(self.post(url, confirm=True, token=preview["token"]).json()["status"], "deleted")
        self.assertEqual(Deletion.objects.count(), 1)
        self.assertEqual(foreign.get(self.url + "status/").status_code, 404)
        self.assertEqual(self.client.get(self.url + "status/").status_code, 200)
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_view_background_edit_and_exact_expiry(self):
        self.original(self.resume)
        with patch("django.utils.timezone.now", return_value=self.start + timedelta(days=3)):
            self.assertEqual(self.client.get(reverse("resume", args=[self.resume.pk])).status_code, 200)
            save_lines(self.version, {1: ("skill", SUMMARY, "local")})
            self.resume.refresh_from_db()
            self.assertEqual(self.resume.last_used_at, self.start)
            response = self.client.post(reverse("edit_resume", args=[self.resume.pk]),
                                        dict(version=1, text=ROSTER), HTTP_X_CSRFTOKEN=self.csrf)
            self.assertEqual(response.status_code, 302)
            self.resume.refresh_from_db()
            self.assertEqual(self.resume.last_used_at, timezone.now())
        expiry = self.resume.last_used_at + LIFETIME
        with patch("django.utils.timezone.now", return_value=expiry):
            self.client.force_login(self.owner)
            self.assertEqual(self.client.get(self.url).json()["status"], "expired")
            self.assertEqual(self.post(self.url + "renew/").status_code, 410)
            self.assertRaises(ParseError, save_lines, self.version, {})
            for name in ["resume", "original", "edit_resume"]:
                self.assertEqual(self.client.get(reverse(name, args=[self.resume.pk])).status_code, 404)
            self.assertFalse(Path(self.resume.original.path).exists())

    def test_archive_commands_fail_closed_on_tampering(self):
        from django.core.management.base import CommandError
        self.original(self.resume)
        output = io.StringIO()
        call_command("retention_archive", "capture", str(self.owner.pk), stdout=output)
        snapshot = json.loads(output.getvalue())["snapshot"]
        output = io.StringIO()
        call_command("retention_archive", "verify", snapshot, stdout=output)
        self.assertEqual(json.loads(output.getvalue()), {"resources": 1, "files": 1})
        path_for(Archive.objects.get()).write_bytes(b"corrupt")
        with self.assertRaises(CommandError):
            call_command("retention_archive", "verify", snapshot)

    def test_storage_failure_retries_after_revocation(self):
        original = self.original(self.resume)
        token = self.client.get(self.url + "impact/").json()["token"]
        with patch.object(self.storage, "delete", side_effect=OSError):
            result = self.post(self.url + "delete/", confirm=True, token=token)
            self.assertEqual(result.status_code, 202)
            self.assertEqual(result.json()["status"], "files_pending")
        self.assertEqual(self.client.get(reverse("original", args=[self.resume.pk])).status_code, 404)
        output = io.StringIO()
        call_command("retention", "purge", stdout=output)
        self.assertEqual(json.loads(output.getvalue())["files_retried"], 1)
        self.assertFalse(original.exists())
        self.assertEqual(self.client.get(self.url + "status/").json()["backup"], "purged")

    def test_independent_fact_survives_source_without_quote(self):
        fact = Fact.objects.create(source=self.version, line=1, origin="local")
        v = append_version(fact, "project", ROSTER, action="confirm")
        confirm(self.owner, "resume", self.resume.pk)
        fact.refresh_from_db()
        self.assertEqual(fact.versions.get(), v)
        self.assertFalse(fact.source.text)
        self.assertIsNone(fact.quote)
        self.assertEqual(self.client.get(reverse("facts:source", args=[self.version.pk])).status_code, 404)
        self.assertNotContains(self.client.get(reverse("facts:detail", args=[fact.pk])), SUMMARY)
        confirm(self.owner, "fact", fact.pk)
        self.assertFalse(Resume.objects.exists())


    def test_redacting_an_old_line_does_not_revise_an_independent_current_target(self):
        fact = Fact.objects.create(source=self.version, origin="local", line=1)
        append_version(fact, "project", SUMMARY)
        current = self.resume.versions.create(number=2, text=ROSTER)
        confirm(self.owner, "fact", fact.pk)
        self.assertEqual(self.resume.versions.first(), current)
        self.assertEqual(self.resume.versions.first().text, ROSTER)
        self.assertFalse(self.resume.versions.filter(text__contains=SUMMARY).exists())

    def test_deleting_split_child_removes_combined_history_and_old_forms(self):
        self.version.text = SUMMARY + DETAIL
        self.version.save(update_fields=["text"])
        fact = Fact.objects.create(source=self.version, origin="local", line=1)
        old = append_version(fact, "project", self.version.text)
        change_fact(self.owner, fact.pk, old.pk, "split", {
            "text": SUMMARY, "category": "skill", "second_text": DETAIL,
            "second_category": "project",
        })
        child = Fact.objects.get(split_from=old)
        archive = capture(self.owner.pk)
        confirm(self.owner, "fact", child.pk)
        self.assertEqual(fact.versions.first().text, SUMMARY)
        self.assertFalse(fact.versions.filter(text__contains=DETAIL).exists())
        self.assertNotContains(self.client.get(reverse("facts:detail", args=[fact.pk])), DETAIL)
        old_form = self.client.post(reverse("edit_resume", args=[self.resume.pk]),
                                    {"version": "1", "text": self.version.text},
                                    HTTP_X_CSRFTOKEN=self.csrf)
        self.assertEqual(old_form.status_code, 409)
        self.assertNotIn(DETAIL.encode(), old_form.content)
        with restored(archive.pk) as root:
            db = sqlite3.connect(root / "recovered.sqlite3")
            self.assertEqual(list(db.execute("select * from resources")), [])
            db.close()
        self.assertEqual(run_tasks()["purged_archives"], 1)


class PropagationTests(PrivateFiles, RewriteCase):
    def edited(self, run):
        _, _, draft = self.generate(draft=self.make_draft(run))
        self.resolve_all(draft)
        approval = grant_approval(self.owner, draft.pk)
        return draft, approval

    def test_multiple_versions_unrelated_version_and_late_reference(self):
        first, approval = self.edited(self.run)
        other_job = Job.objects.create(user=self.owner)
        jd = other_job.versions.create(number=1, text=self.job_version.text, title="合成", company="样例")
        url = f"/retention/fact/{self.f2.fact_id}/"
        old = self.client.get(url + "impact/").json()
        run = self.make_run_for(BASELINE, job=other_job, job_version=jd)[2]
        second, other_approval = self.edited(run)
        self.assertEqual(self.client.post(url + "delete/", {"confirm": True, "token": old["token"]},
                                          content_type="application/json").status_code, 409)
        unrelated = Resume.objects.create(user=self.owner, title="独立").versions.create(number=1, text=BASELINE)
        facts = (self.f1, self.f3)
        self.select_facts(unrelated, self.job_version, facts)
        isolated = self.make_draft(self.make_match_run(unrelated, self.job, self.job_version, facts))
        untouched = isolated.updated_at
        original = self.original(self.source_resume)
        ParseConsent.objects.create(source=self.source_version, scope="synthetic")
        temp = self.root / "work" / str(self.owner.pk) / f"draft-{first.pk}" / "render"
        temp.mkdir(parents=True)
        (temp / "temp.pdf").write_bytes(b"%PDF-1.4")
        preview = self.client.get(url + "impact/").json()
        self.assertEqual({d["id"] for d in preview["impact"]["drafts"]}, {first.pk, second.pk})
        self.assertEqual(preview["impact"]["pdf_count"], 1)
        self.assertEqual(self.client.post(url + "delete/", {"confirm": True, "token": preview["token"]},
                                          content_type="application/json").status_code, 200)
        self.assertFalse(original.exists())
        self.assertFalse(temp.exists())
        self.assertFalse(ParseConsent.objects.exists())
        self.assertFalse(self.source_resume.versions.filter(text__contains=DETAIL).exists())
        self.assertFalse(Selection.objects.filter(version_id=self.f2.pk).exists())
        for draft, old in [(first, approval), (second, other_approval)]:
            draft.refresh_from_db()
            old.refresh_from_db()
            self.assertEqual(draft.state, "needs_review")
            self.assertEqual(old.status, "invalidated")
            self.assertIn(ROSTER, draft.body_text)
            self.assertIn(SUMMARY, draft.body_text)
            self.assertNotIn("重复报名", str(draft.blocks))
            self.assertFalse(draft.baseline_text or draft.decisions.exists() or draft.generations.exists())
            for name, args in [("final", [draft.pk]), ("download", [draft.pk, old.pk])]:
                self.assertEqual(self.client.post(reverse("rewriting:" + name, args=args)).status_code, 404)
            self.assertEqual(self.client.get(f"/retention/draft/{draft.pk}/").json()["remaining_text"],
                             draft.body_text)
        isolated.refresh_from_db()
        self.assertEqual(isolated.updated_at, untouched)
        self.assertEqual(isolated.body_text, BASELINE)
        self.assertTrue(MatchRun.objects.filter(pk=isolated.source_run_id).exists())
        self.assertRaises(ParseError, save_lines, self.source_version, {2: ("skill", DETAIL, "local")})

    def test_delete_during_pdf_render_discards_valid_bytes(self):
        run = self.make_run_for(SUMMARY + "\n" + ROSTER)[2]
        _, _, draft = self.generate(draft=self.make_draft(run), response=no_changes_json())
        url = reverse("rewriting:final", args=[draft.pk])
        snapshot = self.client.get(url).context["review"].token
        data = {"action": "confirm", "confirm": "yes", "body": draft.body_text, "snapshot": snapshot}
        self.assertEqual(self.client.post(url, data).status_code, 302)
        approval = draft.approvals.get(status="valid")
        download = reverse("rewriting:download", args=[draft.pk, approval.pk])

        def render(text):
            confirm(self.owner, "draft", draft.pk)
            return synthetic_pdf().read()

        with patch("rewriting.final_views.render_pdf", side_effect=render) as renderer:
            result = self.client.post(download, data)
            renderer.assert_called_once()
        self.assertNotIn(b"%PDF-", result.content)
        self.assertEqual(self.client.post(download, data).status_code, 404)
        self.assertFalse(RewriteApproval.objects.filter(pk=approval.pk).exists())

    def test_expired_draft_cannot_be_approved_reopened_or_exported(self):
        draft, approval = self.edited(self.run)
        RewriteDraft.objects.filter(pk=draft.pk).update(last_used_at=timezone.now() - LIFETIME)
        self.assertRaises(Http404, grant_approval, self.owner, draft.pk)
        with patch("rewriting.final_views.render_pdf") as render:
            url = reverse("rewriting:download", args=[draft.pk, approval.pk])
            self.assertEqual(self.client.post(url).status_code, 404)
            render.assert_not_called()
        self.assertFalse(RewriteDraft.objects.filter(pk=draft.pk).exists())
        self.assertFalse(RewriteApproval.objects.exists())
        self.assertEqual(self.client.get(reverse("rewriting:workbench", args=[self.run.pk])).status_code, 404)

    def test_resume_deletion_releases_only_the_affected_bindings(self):
        draft, approval = self.edited(self.run)
        pdf = self.original(self.target_resume)
        receipt = confirm(self.owner, "resume", self.target_resume.pk)
        self.assertFalse(pdf.exists())
        self.assertFalse(receipt.pending_files)
        self.assertFalse(MatchRun.objects.exists())
        draft.refresh_from_db()
        approval.refresh_from_db()
        self.assertEqual(approval.status, "invalidated")
        self.assertFalse(draft.body_text)
        self.assertTrue(Fact.objects.filter(pk=self.f2.fact_id).exists())
        self.assertTrue(Resume.objects.filter(pk=self.source_resume.pk).exists())

    def test_no_recreation_after_model_or_old_link(self):
        draft = self.make_draft()
        def remove(verify):
            confirm(self.owner, "draft", draft.pk)
        provider = FakeProvider(hook=remove)
        with self.assertRaises(Http404):
            self.generate(draft=draft, provider=provider)
        self.assertFalse(RewriteGeneration.objects.exists())
        self.assertFalse(RewriteDraft.objects.exists())
        self.assertEqual(self.client.get(reverse("rewriting:workbench", args=[self.run.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("matching:report", args=[self.run.pk])).status_code, 404)
        self.assertRaises(Http404, self.make_draft, self.run)

    def test_no_expired_input_provider_or_approval_with_sweeper_delayed(self):
        draft = self.make_draft()
        provider = FakeProvider()
        now = timezone.now()
        Fact.objects.filter(pk=self.f2.fact_id).update(last_used_at=now - LIFETIME)
        self.assertRaises(InputUnavailable, read_inputs, self.owner, selection_for_run(self.run))
        self.assertRaises(Http404, start_generation, self.owner, draft.pk,
                          consent=True, request_token=self.fake_token(), provider_factory=lambda _: provider)
        self.assertRaises(Http404, grant_approval, self.owner, draft.pk)
        self.assertFalse(provider.calls)
        self.assertTrue(Fact.objects.filter(pk=self.f2.fact_id).exists())
        self.assertEqual(run_tasks()["expired"], 1)
        self.assertEqual(self.client.get(reverse("rewriting:final", args=[draft.pk])).status_code, 404)

    def test_explicit_match_reuse_is_distinct_from_retries(self):
        from matching.services import start_run
        from rewriting.samples import match_analysis_json

        def run(token, explicit_reuse):
            return start_run(self.owner, selection_for_run(self.run), request_token=token,
                             explicit_reuse=explicit_reuse, consent=True, provider_factory=lambda config:
                             FakeProvider(match_analysis_json(self.f1.pk, self.f2.pk)))

        now = timezone.now() + timedelta(days=3)
        token = self.fake_token()
        with patch("django.utils.timezone.now", return_value=now):
            run(token, True)
        with patch("django.utils.timezone.now", return_value=now + timedelta(days=1)):
            run(token, True)
            run(self.fake_token(), False)
        self.target_resume.refresh_from_db()
        self.assertEqual(self.target_resume.last_used_at, now)
        self.assertEqual(Fact.objects.get(pk=self.f2.fact_id).last_used_at, now)
        self.assertNotEqual(self.source_resume.last_used_at, now)

    def test_only_edits_or_explicit_reuse_reset_clock(self):
        draft = self.make_draft()
        initial = draft.last_used_at
        fact = self.f1.fact
        fact.refresh_from_db()
        earlier = fact.last_used_at
        later = timezone.now() + timedelta(days=5)
        with patch("django.utils.timezone.now", return_value=later):
            self.generate(draft=draft)
            draft.refresh_from_db()
            self.assertEqual(draft.last_used_at, initial)
            accept_proposal(self.owner, draft.proposals.get(kind="modify").pk, request_token=self.fake_token())
            draft.refresh_from_db()
            self.assertEqual(draft.last_used_at, later)
            fact.refresh_from_db()
            self.assertEqual(fact.last_used_at, earlier)
            change_fact(self.owner, fact.pk, self.f1.pk, "withdraw", {})
            fact.refresh_from_db()
            self.assertEqual(fact.last_used_at, earlier)
            change_fact(self.owner, fact.pk, fact.versions.first().pk, "edit", dict(category="skill", text=ROSTER))
            fact.refresh_from_db()
            self.assertEqual(fact.last_used_at, later)

    def test_archive_replay_mixed_snapshot_expiration_and_deadline(self):
        draft, approval = self.edited(self.run)
        original = self.original(self.source_resume)
        other = self.original(self.target_resume)
        archived = capture(self.owner.pk)
        self.assertNotIn(b"%PDF-", path_for(archived).read_bytes())
        with restored(archived.pk) as root:
            self.assertEqual((root / f"{self.source_resume.pk}.pdf").read_bytes(), original.read_bytes())
        receipt = confirm(self.owner, "fact", self.f2.fact_id)
        self.assertFalse(original.exists())
        self.assertTrue(other.exists())
        self.assertTrue(path_for(archived).exists())
        self.assertEqual(receipt.purge_by, receipt.deleted_at + timedelta(days=30))
        Fact.objects.filter(pk=self.f3.fact_id).update(last_used_at=timezone.now() - LIFETIME)
        with restored(archived.pk) as root:
            with sqlite3.connect(root / "recovered.sqlite3") as db:
                data = dict(db.execute("select * from resources"))
                self.assertEqual(list(db.execute("select name from sqlite_master where type='table'")),
                                 [("resources",)])
            db.close()
            self.assertNotIn(f"fact:{self.f2.fact_id}", data)
            self.assertNotIn(f"fact:{self.f3.fact_id}", data)
            self.assertNotIn(f"draft:{draft.pk}", data)
            self.assertIn(f"fact:{self.f1.fact_id}", data)
            self.assertFalse((root / f"{self.source_resume.pk}.pdf").exists())
            self.assertEqual((root / f"{self.target_resume.pk}.pdf").read_bytes(), other.read_bytes())
        self.assertFalse(root.exists())
        self.assertEqual(run_tasks("purge", now=receipt.purge_by)["purged_archives"], 1)
        self.assertFalse(path_for(archived).exists())
        self.assertFalse(Archive.objects.exists())
        self.assertEqual(run_tasks("purge")["purged_archives"], 0)

    def test_closure_all_sessions_files_credentials_jobs_and_restore(self):
        self.edited(self.run)
        path = self.original(self.target_resume)
        second = Client()
        second.force_login(self.owner)
        other_id = self.other.pk
        intent = SearchIntent.objects.create(user=self.owner, description="synthetic", conditions={})
        attempt = SourceRun.objects.create(intent=intent, source="fixture")
        SourceGate.objects.create(source="fixture")
        Reminder.objects.create(owner_id=self.owner.pk, kind="draft", resource_id=1,
                                expires_at=timezone.now(), days=1)
        archive = capture(self.owner.pk)
        url = "/retention/account/"
        token = self.client.get(url + "impact/").json()["token"]
        self.assertEqual(self.client.post(url + "close/", {"token": token, "confirm": True},
                                          content_type="application/json").json()["status"], "deleted")
        self.assertFalse(path.exists())
        self.assertFalse(Session.objects.exists())
        self.assertEqual(second.get("/retention/").status_code, 401)
        self.assertEqual(list(get_user_model().objects.values_list("pk", flat=True)), [other_id])
        finish(attempt, [])
        for model in [SourceRun, ModelConfig, Job, Resume, Fact, MatchRun, RewriteGeneration,
                      RewriteApproval, RewriteDraft, Reminder]:
            self.assertFalse(model.objects.exists(), model)
        self.assertTrue(SourceGate.objects.exists())
        with restored(archive.pk) as root:
            self.assertFalse(list(root.glob("*.pdf")))
            db = sqlite3.connect(root / "recovered.sqlite3")
            self.assertEqual(list(db.execute("select * from resources")), [])
            db.close()
        self.assertEqual(run_tasks()["purged_archives"], 1)
