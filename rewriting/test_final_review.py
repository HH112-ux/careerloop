import hashlib
import io
import json
import re
from unittest import skipUnless
from unittest.mock import patch

from django.conf import settings
from django.test import Client, SimpleTestCase
from django.urls import reverse
from pypdf import PdfReader

from facts.models import Fact
from facts.services import append_version, change_fact
from workspace.models import Resume, SearchIntent

from .approvals import grant_approval
from .blocks import content_hash
from .consent import revoke_rewrite_consents
from .models import RewriteApproval
from .pdf import ExportError, render_pdf
from .samples import (
    BASELINE,
    DETAIL,
    EXTRA,
    ROSTER,
    SUMMARY,
    four_proposals_json,
    no_changes_json,
)
from .services import accept_proposal, reject_proposal
from .tests import RewriteCase


class FinalReviewTests(RewriteCase):
    def setUp(self):
        super().setUp()
        self.client = Client(enforce_csrf_checks=True)
        self.client.force_login(self.owner)
        self.run = self.make_run_for(SUMMARY + "\n" + ROSTER)[2]
        self.gen, _, self.draft = self.generate(
            draft=self.make_draft(self.run), response=no_changes_json(),
        )
        self.url = reverse("rewriting:final", args=[self.draft.pk])

    def form(self):
        page = self.client.get(self.url)
        html = page.content.decode()
        return {
            "csrfmiddlewaretoken": re.search('name="csrfmiddlewaretoken" value="([^"]+)"', html)[1],
            "snapshot": re.search('name="snapshot" value="([^"]+)"', html)[1],
            "body": page.context["draft"].body_text,
            "confirm": "yes", "action": "confirm",
        }

    def approve(self):
        form = self.form()
        self.assertEqual(self.client.post(self.url, form).status_code, 302)
        approval = self.draft.approvals.get(status="valid")
        url = reverse("rewriting:download", args=[self.draft.pk, approval.pk])
        self.assertContains(self.client.get(self.url), url)
        return form, url

    def modify_response(self, *, suggested=None):
        proposal = json.loads(
            four_proposals_json(self.f1.pk, self.f2.pk, self.f3.pk)
        )["proposals"][0]
        if suggested is not None:
            proposal["suggested_text"] = suggested
        return json.dumps({
            "proposals": [proposal],
            "no_changes_reason": None,
            "hints": [],
        }, ensure_ascii=False)

    def split_facts(self, original, pieces, *, confirm=(True, True)):
        resume = Resume.objects.create(user=self.owner, title="同行拆分来源")
        version = resume.versions.create(number=1, text=original)
        fact = Fact.objects.create(source=version, line=1, origin="local")
        whole = append_version(fact, "project", original)
        change_fact(
            self.owner,
            fact.pk,
            whole.pk,
            "split",
            {
                "category": "project",
                "text": pieces[0],
                "second_category": "contribution",
                "second_text": pieces[1],
            },
        )
        second = Fact.objects.get(split_from=whole)
        confirmed = []
        for row, allowed in zip((fact, second), confirm):
            if allowed:
                change_fact(self.owner, row.pk, row.versions.first().pk, "confirm", {})
                confirmed.append(row.versions.first())
        return confirmed

    def test_original_requires_current_success_reason_coverage_and_explicit_confirmation(self):
        form = self.form()
        self.assertContains(self.client.get(self.url), self.gen.no_changes_reason)
        for change in ({"confirm": ""}, {"body": "未保存"}, {"snapshot": ""}):
            self.assertEqual(self.client.post(self.url, form | change).status_code, 409)
        self.assertEqual(self.client.post(self.url, form | {"csrfmiddlewaretoken": ""}).status_code, 403)
        for status, reason in [("succeeded", " "), ("failed", "失败"), ("processing", "尚未完成")]:
            self.gen.status, self.gen.no_changes_reason = status, reason
            self.gen.save()
            self.assertEqual(self.client.post(self.url, self.form()).status_code, 409)
        self.assertFalse(RewriteApproval.objects.exists())

    def test_unconfirmed_original_line_blocks_even_if_other_facts_selected(self):
        run = self.make_run_for(BASELINE)[2]
        self.generate(draft=self.make_draft(run), response=no_changes_json())
        self.url = reverse("rewriting:final", args=[self.make_draft(run).pk])
        self.assertContains(self.client.get(self.url), "第 3 段缺少")
        self.assertEqual(self.client.post(self.url, self.form()).status_code, 409)

    def test_split_facts_verbatim_cover_line_and_bind_both_versions(self):
        pieces = ("参与校园活动，", "整理社团名单。")
        first, second = self.split_facts("".join(pieces), pieces)
        run = self.make_run_for(
            "\n".join((SUMMARY, "".join(pieces), ROSTER)),
            extra_facts=[first, second],
        )[2]
        self.draft = self.make_draft(run)
        self.generate(draft=self.draft, response=no_changes_json())
        self.url = reverse("rewriting:final", args=[self.draft.pk])
        _, url = self.approve()
        approval = self.draft.approvals.get(status="valid")
        self.assertTrue({first.pk, second.pk} <= set(approval.fact_version_ids))
        page = self.client.get(self.url).content.decode()
        self.assertIn(pieces[0], page)
        self.assertIn(pieces[1], page)
        self.assertIn(url, page)

    def test_split_coverage_rejects_missing_changed_reordered_or_unconfirmed_parts(self):
        pieces = ("参与校园活动，", "整理社团名单。")
        confirmed = self.split_facts("".join(pieces), pieces)
        partial = self.split_facts("".join(pieces), pieces, confirm=(True, False))
        self.assertEqual(len(partial), 1)
        cases = (
            ("".join(pieces), partial),
            (pieces[0] + "整理社团名。", confirmed),
            (pieces[0] + "整理社团名单？", confirmed),
            (pieces[1] + pieces[0], confirmed),
        )
        for line, facts in cases:
            run = self.make_run_for(
                "\n".join((SUMMARY, line, ROSTER)),
                extra_facts=facts,
            )[2]
            draft = self.make_draft(run)
            self.generate(draft=draft, response=no_changes_json())
            self.url = reverse("rewriting:final", args=[draft.pk])
            page = self.client.get(self.url)
            self.assertContains(page, "第 2 段缺少")
            form = self.form()
            self.assertEqual(self.client.post(self.url, form).status_code, 409)

    def test_moved_original_heading_is_allowed_but_new_or_mixed_lines_are_not(self):
        heading = "项目经历"
        run = self.make_run_for("\n".join((SUMMARY, ROSTER, heading)))[2]
        self.draft = self.make_draft(run)
        self.generate(
            draft=self.draft,
            response=self.modify_response(),
        )
        reject_proposal(self.owner, self.draft.proposals.get().pk,
                        request_token=self.fake_token("reject-heading-case"))
        self.url = reverse("rewriting:final", args=[self.draft.pk])
        form = self.form()
        added = form | {"action": "save", "body": "工作经历\n" + form["body"]}
        self.assertEqual(self.client.post(self.url, added).status_code, 409)
        moved = form | {
            "action": "save",
            "body": "\n".join((heading, SUMMARY, ROSTER)),
        }
        self.assertEqual(self.client.post(self.url, moved).status_code, 302)
        self.draft.refresh_from_db()
        self.assertEqual(
            self.draft.body_text,
            "\n".join((heading, SUMMARY, ROSTER)),
        )
        _, url = self.approve()
        self.assertIn(url, self.client.get(self.url).content.decode())

        mixed = "test@example.invalid 负责运营"
        run = self.make_run_for("\n".join((SUMMARY, ROSTER, mixed)))[2]
        draft = self.make_draft(run)
        self.generate(draft=draft, response=self.modify_response())
        reject_proposal(self.owner, draft.proposals.get().pk,
                        request_token=self.fake_token("reject-mixed-case"))
        self.url = reverse("rewriting:final", args=[draft.pk])
        form = self.form()
        moved_mixed = form | {
            "action": "save",
            "body": "\n".join((mixed, SUMMARY, ROSTER)),
        }
        self.assertEqual(self.client.post(self.url, moved_mixed).status_code, 302)
        page = self.client.get(self.url)
        self.assertContains(page, "第 1 段缺少")
        moved_form = self.form()
        self.assertEqual(
            self.client.post(self.url, moved_form).status_code,
            409,
        )

    def test_crlf_proposal_is_lf_across_review_approval_and_export(self):
        run = self.make_run_for(SUMMARY + "\n" + ROSTER)[2]
        self.draft = self.make_draft(run)
        self.generate(
            draft=self.draft,
            response=self.modify_response(suggested=SUMMARY + "\r\n" + DETAIL),
        )
        proposal = self.draft.proposals.get()
        self.assertEqual(proposal.suggested_text, SUMMARY + "\n" + DETAIL)
        accept_proposal(self.owner, proposal.pk, request_token=self.fake_token("accept-crlf"))
        self.draft.refresh_from_db()
        expected = "\n".join((SUMMARY, DETAIL, ROSTER))
        self.assertEqual(self.draft.body_text, expected)
        self.assertNotIn("\r", self.draft.body_text)
        self.assertFalse(any("\r" in block["text"] for block in self.draft.blocks))
        self.url = reverse("rewriting:final", args=[self.draft.pk])
        form, url = self.approve()
        self.assertEqual(form["body"], expected)
        approval = self.draft.approvals.get(status="valid")
        self.assertEqual(
            approval.body_hash,
            hashlib.sha256(expected.encode("utf-8")).hexdigest(),
        )
        with patch("rewriting.final_views.render_pdf",
                   return_value=b"%PDF-1.7\n%%EOF") as render:
            response = self.client.post(url, form)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response["Content-Type"], "application/pdf")
            render.assert_called_once_with(expected)
        self.assertEqual(
            self.client.post(
                self.url,
                form | {"body": expected.replace("\n", "\r\n")},
            ).status_code,
            302,
        )
        self.assertEqual(
            self.client.post(self.url, form | {"body": expected + "\x00"}).status_code,
            409,
        )
        self.assertEqual(self.draft.approvals.count(), 1)
        self.assertEqual(
            self.client.post(
                self.url,
                form | {"body": form["body"].replace(DETAIL, "改写后的实质内容。")},
            ).status_code,
            409,
        )
        reordered = "\n".join((DETAIL, SUMMARY, ROSTER))
        saved = form | {
            "action": "save",
            "approval": str(approval.pk),
            "body": reordered.replace("\n", "\r\n"),
        }
        self.assertEqual(self.client.post(self.url, saved).status_code, 302)
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.body_text, reordered)
        self.assertNotIn("\r", self.draft.body_text)
        self.assertEqual(self.client.post(self.url, form).status_code, 409)
        with patch("rewriting.final_views.render_pdf") as render:
            self.assertEqual(self.client.post(url, form).status_code, 302)
            render.assert_not_called()

    def test_legacy_crlf_draft_is_canonicalized_before_final_approval(self):
        run = self.make_run_for(SUMMARY + "\n" + ROSTER)[2]
        self.draft = self.make_draft(run)
        self.generate(
            draft=self.draft,
            response=self.modify_response(suggested=SUMMARY + "\n" + DETAIL),
        )
        accept_proposal(self.owner, self.draft.proposals.get().pk,
                        request_token=self.fake_token("accept-legacy"))
        self.draft.refresh_from_db()
        legacy_approval = grant_approval(self.owner, self.draft.pk)
        legacy_blocks = [
            block | {"text": block["text"].replace("\n", "\r\n")}
            for block in self.draft.blocks
        ]
        legacy_body = "\n".join(block["text"] for block in legacy_blocks)
        digest, body_hash, order_hash = content_hash(legacy_body, legacy_blocks)
        self.draft.blocks = legacy_blocks
        self.draft.body_text = legacy_body
        self.draft.content_hash = digest
        self.draft.body_hash = body_hash
        self.draft.order_hash = order_hash
        self.draft.save(update_fields=[
            "blocks", "body_text", "content_hash", "body_hash", "order_hash",
        ])
        legacy_approval.content_hash = digest
        legacy_approval.body_hash = body_hash
        legacy_approval.order_hash = order_hash
        legacy_approval.save(update_fields=["content_hash", "body_hash", "order_hash"])
        self.url = reverse("rewriting:final", args=[self.draft.pk])
        self.assertNotContains(self.client.get(self.url), "\r")
        self.draft.refresh_from_db()
        legacy_approval.refresh_from_db()
        self.assertEqual(legacy_approval.status, "invalidated")
        self.assertEqual(legacy_approval.invalidation_reason, "line_endings_normalized")
        expected = "\n".join((SUMMARY, DETAIL, ROSTER))
        self.assertEqual(self.draft.body_text, expected)
        self.assertNotIn("\r", self.draft.body_text)
        form, url = self.approve()
        approval = self.draft.approvals.get(status="valid")
        self.assertEqual(
            approval.body_hash,
            hashlib.sha256(expected.encode("utf-8")).hexdigest(),
        )
        self.assertNotEqual(approval.pk, legacy_approval.pk)
        with patch("rewriting.final_views.render_pdf",
                   return_value=b"%PDF-1.7\n%%EOF") as render:
            self.assertEqual(self.client.post(url, form).status_code, 200)
            render.assert_called_once_with(expected)

    def test_only_standalone_headings_and_contacts_need_no_experience_evidence(self):
        for extra, allowed in (("工作经历\n邮箱：test@example.invalid", True),
                               ("test@example.invalid 负责运营", False)):
            run = self.make_run_for(SUMMARY + "\n" + extra)[2]
            self.draft = self.make_draft(run)
            self.generate(draft=self.draft, response=no_changes_json())
            self.url = reverse("rewriting:final", args=[self.draft.pk])
            self.assertEqual(self.client.post(self.url, self.form()).status_code, 302 if allowed else 409)

    def test_pending_changed_reorder_approval_and_old_links(self):
        extra = self.make_fact(None, "skill", EXTRA)
        run = self.make_run_for(BASELINE, extra_facts=[extra])[2]
        self.draft = self.make_draft(run)
        self.generate(draft=self.draft)
        self.url = reverse("rewriting:final", args=[self.draft.pk])
        pending = self.form()
        self.assertEqual(self.client.post(self.url, pending).status_code, 409)
        self.resolve_all(self.draft)
        self.assertEqual(self.client.post(self.url, pending).status_code, 409)
        form, url = self.approve()
        self.assertEqual(self.client.post(self.url, form).status_code, 302)
        self.assertEqual(self.draft.approvals.count(), 1)
        self.assertEqual(len(self.draft.approvals.get().fact_version_ids), 4)
        updated = form | {"action": "save", "body": "\n".join(reversed(form["body"].splitlines()))}
        self.assertEqual(self.client.post(self.url, updated).status_code, 409)
        updated["approval"] = self.draft.approvals.get().pk
        self.assertEqual(self.client.post(self.url, updated | {"body": "虚构 99%"}).status_code, 409)
        self.assertEqual(self.client.post(self.url, updated).status_code, 302)
        self.assertEqual(self.client.post(self.url, form).status_code, 409)
        self.assertContains(self.client.get(self.url), "需复核")
        _, new_url = self.approve()
        self.assertNotEqual(url, new_url)
        with patch("rewriting.final_views.render_pdf") as render:
            self.client.post(url, form)
            render.assert_not_called()

    def test_conflict_blocks_and_gap_requires_separate_acknowledgement(self):
        old = self.form()
        item = self.run.items.first()
        item.conclusion = "conflict_review"
        item.save()
        self.assertContains(self.client.get(self.url), "事实冲突")
        self.assertEqual(self.client.post(self.url, self.form()).status_code, 409)
        item.conclusion = "gap"
        item.save()
        self.assertEqual(self.client.post(self.url, old | {"acknowledge": "yes"}).status_code, 409)
        self.assertEqual(self.client.post(self.url, self.form()).status_code, 409)
        self.generate(draft=self.draft, response=no_changes_json())
        self.assertEqual(self.client.post(self.url, self.form()).status_code, 409)
        self.assertEqual(self.client.post(self.url, self.form() | {"acknowledge": "yes"}).status_code, 302)
        self.assertTrue(self.draft.approvals.get().acknowledged_conflicts)

    def test_search_conflict_is_visible_and_changes_stale_the_form(self):
        form = self.form()
        self.job_version.metadata = {"days": 4, "days_quote": "每周至少四天"}
        self.job_version.save()
        SearchIntent.objects.create(user=self.owner, description="最多三天", selected=self.job_version,
                                    conditions={"days": 3, "days_level": "hard"})
        self.assertContains(self.client.get(self.url), "至少 4 天")
        self.assertEqual(self.client.post(self.url, form | {"acknowledge": "yes"}).status_code, 409)
        self.assertEqual(self.client.post(self.url, self.form()).status_code, 409)

    def test_account_isolation_and_no_implicit_approval(self):
        grant_approval(self.owner, self.draft.pk)
        self.assertNotContains(self.client.get(self.url), "下载第")
        form, url = self.approve()
        self.assertEqual(self.client.get(url).status_code, 405)
        self.client.force_login(self.other)
        self.assertNotContains(self.client.get(reverse("rewriting:versions")), self.job_version.title)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        form["csrfmiddlewaretoken"] = self.client.cookies["csrftoken"].value
        for target in (self.url, url):
            self.assertEqual(self.client.post(target, form).status_code, 404)

    def test_unreferenced_selection_change_preserves_final_but_not_new_review(self):
        _, url = self.approve()
        change_fact(self.owner, self.f2.fact_id, self.f2.pk, "withdraw", {})
        self.assertContains(self.client.get(self.url), url)
        change_fact(self.owner, self.f3.fact_id, self.f3.pk, "withdraw", {})
        self.assertNotContains(self.client.get(self.url), url)
        self.assertEqual(self.draft.approvals.get().status, "invalidated")

    def test_revoke_hides_body_and_disables_download(self):
        form, url = self.approve()
        revoke_rewrite_consents(self.owner, draft=self.draft)
        self.assertNotContains(self.client.get(self.url), SUMMARY)
        self.assertEqual(self.client.post(url, form).status_code, 302)
        self.assertEqual(self.draft.approvals.get().status, "invalidated")

    def test_jd_revision_disables_old_form_and_export(self):
        form, url = self.approve()
        self.job.versions.create(number=2, title="新版", text="不同 JD")
        self.assertEqual(self.client.post(self.url, form).status_code, 409)
        self.assertEqual(self.client.post(url, form).status_code, 302)
        self.assertNotContains(self.client.get(self.url), SUMMARY)

    def test_changed_fact_while_rendering_discards_file(self):
        form, url = self.approve()

        def change(text):
            self.assertEqual(text, self.draft.body_text)
            change_fact(self.owner, self.f1.fact_id, self.f1.pk, "withdraw", {})
            return b"%PDF-1.7\n%%EOF"

        with patch("rewriting.final_views.render_pdf", side_effect=change) as render:
            self.assertEqual(self.client.post(url, form).status_code, 302)
            render.assert_called_once()
        self.assertEqual(self.draft.approvals.get().status, "invalidated")

    def test_render_failure_keeps_approval_for_retry(self):
        form, url = self.approve()
        with patch("rewriting.final_views.render_pdf", side_effect=ExportError):
            self.assertContains(self.client.post(url, form, follow=True), "文字校验失败")
        self.assertEqual(self.draft.approvals.get().status, "valid")
        with patch("rewriting.final_views.render_pdf", return_value=b"%PDF-1.7\n%%EOF"):
            result = self.client.post(url, form)
            self.assertEqual(result["Content-Type"], "application/pdf")
            self.assertIn("no-store", result["Cache-Control"])


@skipUnless((settings.PRIVATE_DIR / "review.ttf").exists(), "请安装固定 Chromium 并准备字体")
class RealPdfTests(SimpleTestCase):
    def test_selectable_chinese_over_five_pages_and_missing_glyph(self):
        text = "\n".join(f"项目 {i} 目录页 SQL English " + "abcdefgh" * 20 for i in range(115))
        pdf = PdfReader(io.BytesIO(render_pdf(text)))
        self.assertGreater(len(pdf.pages), 5)
        self.assertEqual("".join(text.split()), "".join(
            "".join(page.extract_text().split()) for page in pdf.pages
        ))
        with self.assertRaises(ExportError):
            render_pdf("缺字 🧪")
