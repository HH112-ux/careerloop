from datetime import timedelta
from unittest.mock import patch

from django.test import Client
from django.urls import reverse
from django.utils import timezone

from .consent import AuthorizationChanged, authorize_rewrite, revoke_rewrite_consents
from .models import RewriteConsent, RewriteDraft, RewriteGeneration
from .samples import BASELINE
from .services import edit_draft_text, sync_draft
from .tests import FakeProvider, RewriteCase


class RewriteRetryConsentTests(RewriteCase):
    def test_both_actions_require_one_current_scope_and_preserve_success(self):
        url = reverse("rewriting:workbench", args=[self.run.pk])
        success, _, draft = self.generate()
        self.assertEqual(success.status, RewriteGeneration.Status.SUCCEEDED)
        old_scope = success.consent_scope
        revoke_rewrite_consents(self.owner, draft=draft)
        current = sync_draft(self.owner, draft).scope
        self.assertNotEqual(current, old_scope)
        provider = FakeProvider()

        def snapshot():
            return (
                list(RewriteConsent.objects.order_by("pk").values()),
                list(draft.generations.order_by("pk").values()),
                list(draft.proposals.order_by("pk").values()),
            )

        before = snapshot()
        with patch("rewriting.services.get_provider", return_value=provider):
            for action in ("authorize", "generate"):
                for case, fields in (
                    ("missing", {}), ("empty", {"scope": ""}), ("blank", {"scope": " "}),
                    ("revoked", {"scope": old_scope}),
                    ("duplicate", {"scope": [current, current]}),
                    ("conflict", {"scope": [old_scope, current]}),
                    ("ambiguous consent", {"scope": current, "consent": ["off", "on"]}),
                    ("ambiguous action", {"scope": current, "action": ["revoke", action]}),
                ):
                    with self.subTest(action=action, case=case):
                        data = dict(action=action, consent="on", request_token=self.fake_token())
                        page = self.client.post(url, data | fields, follow=True)
                        self.assertContains(page, "请重新核对并授权")
                        self.assertEqual(len(provider.calls), 0)
                        self.assertTrue(snapshot() == before)
            self.client.post(url, dict(action="authorize", scope=current, consent="on",
                                       request_token=self.fake_token()))
            self.assertEqual(len(provider.calls), 0)
            self.assertEqual(RewriteConsent.objects.filter(revoked_at=None).count(), 1)
            self.assertEqual(draft.generations.count(), 1)
            self.client.post(url, dict(action="generate", scope=current,
                                       request_token=self.fake_token()))
            self.assertEqual(len(provider.calls), 1)
            self.assertEqual(draft.generations.count(), 2)
            self.assertEqual(draft.generations.latest("pk").status, RewriteGeneration.Status.SUCCEEDED)

    def test_grant_rechecks_saved_snapshot_before_writing(self):
        draft = self.make_draft()
        state = sync_draft(self.owner, draft)
        args = (self.owner, state.inputs, state.config, self.run, draft, state.payload)
        with self.assertRaises(AuthorizationChanged):
            authorize_rewrite(*args)
        edit_draft_text(
            self.owner, draft.pk, BASELINE + "\n补充合成段落。",
            expected_body_version=draft.body_version, request_token=self.fake_token(),
        )
        with self.assertRaises(AuthorizationChanged):
            authorize_rewrite(*args, expected_scope=state.scope)
        self.assertFalse(RewriteConsent.objects.exists())
        self.assertFalse(draft.generations.exists())

    def test_expired_draft_cannot_grant_from_an_earlier_preview(self):
        draft = self.make_draft()
        state = sync_draft(self.owner, draft)
        RewriteDraft.objects.filter(pk=draft.pk).update(
            last_used_at=timezone.now() - timedelta(days=91)
        )
        with self.assertRaises(AuthorizationChanged):
            authorize_rewrite(
                self.owner, state.inputs, state.config, self.run, draft, state.payload,
                expected_scope=state.scope,
            )
        self.assertFalse(RewriteConsent.objects.exists())
        self.assertFalse(draft.generations.exists())

    def test_prechecked_failed_retry_cannot_restore_revoked_consent(self):
        url = reverse("rewriting:workbench", args=[self.run.pk])
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.owner)
        draft = self.make_draft()
        failed, _, _ = self.generate(draft=draft, response="invalid")
        self.assertEqual(failed.status, RewriteGeneration.Status.FAILED)
        provider = FakeProvider()

        def form(page):
            return {
                "csrfmiddlewaretoken": str(page.context["csrf_token"]),
                "scope": page.context["state"].scope,
                "request_token": page.context["generation_token"],
                "consent": "on",
            }

        with patch("rewriting.services.get_provider", return_value=provider):
            for _ in range(2):
                page = client.get(url)
                self.assertContains(page, 'name="consent" value="on" checked')
                old = form(page)
                self.client.post(url, {
                    "action": "revoke",
                    "request_token": self.client.get(url).context["revoke_token"],
                })
                active = RewriteConsent.objects.filter(user=self.owner, revoked_at=None)
                self.assertFalse(active.exists())
                for action in ("generate", "authorize"):
                    response = client.post(url, {**old, "action": action}, follow=True)
                    self.assertFalse(active.exists())
                    self.assertContains(response, "请重新核对并授权")
                    self.assertEqual(provider.calls, [])
                    self.assertEqual(draft.generations.count(), 1)
                draft.refresh_from_db()
                self.assertEqual(draft.body_text, BASELINE)
                current = client.get(url)
                self.assertFalse(current.context["state"].granted)
                self.assertNotEqual(form(current)["scope"], old["scope"])
                client.post(url, {**form(current), "action": "authorize"})
                self.assertTrue(active.exists())

            # Ordinary reuse still works after a fresh, explicit grant.
            retry = form(client.get(url))
            retry.pop("consent")
            client.post(url, {**retry, "action": "generate"})
            self.assertEqual(len(provider.calls), 1)
            self.assertEqual(draft.generations.latest("pk").status, RewriteGeneration.Status.SUCCEEDED)
