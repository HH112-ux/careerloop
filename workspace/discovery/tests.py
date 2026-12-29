"""M2 contract checks. No live model or job service is called here."""
import json
from dataclasses import replace
from datetime import date
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.http import Http404
from django.test import TestCase
from django.utils import timezone

from workspace.models import Job, JobVersion, ModelConfig, SearchIntent, SourceGate, SourceRun
from . import intent, source
from .jobs import CACHE, FAIL, PASS, UNKNOWN, evaluate, get_job_snapshot
from .refresh import claim, finish, refresh, refresh_due


def ad(key="101", text="要求 SQL，每周至少四天。", mode="Hybridarbete", salary=None):
    return source.posting({
        "id": key, "webpage_url": f"https://arbetsformedlingen.se/platsbanken/annonser/{key}",
        "headline": "合成分析岗", "employer": {"name": "合成星河"}, "description": {"text": text},
        "workplace_address": {"municipality": "Lund"}, "workplace_model": {"label": mode},
        "salary_description": salary, "source_type": "VIA_JOBPOSTING",
    })


class DiscoveryTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("owner")
        self.other = get_user_model().objects.create_user("other")
        self.client.force_login(self.user)
        self.search = Mock(return_value=[ad()])
        self.policy = source.Policy(source.PURPOSES, date.max, self.search)
        self.enterContext(patch.dict(source.SOURCES, {source.SOURCE: self.policy}, clear=True))
        self.data = dict(description="想做 Python 开发，优先远程", action="confirm", base="0",
                         topic="python", remote="yes", city="", days="", salary="",
                         salary_currency="", salary_period="",
                         **{key + "_level": "prefer" for key in intent.RULES})

    def confirm(self, **kwargs):
        response = self.client.post("/discover/", self.data | kwargs, follow=True)
        self.assertEqual(response.redirect_chain, [("/discover/", 302)])
        return response

    def due(self):
        SourceGate.objects.update(available=None)
        SourceRun.objects.update(due=None)

    def test_preferences_conflict_unknown_selection_and_overlap(self):
        self.search.return_value = [ad(), ad("102", "SQL", "Arbete på plats", "30 000 kr/månad")]
        page = self.confirm()
        self.assertContains(page, "未设硬条件")
        self.assertContains(page, "疑似重复", count=2)
        self.assertEqual([i["rank"] for i in page.context["groups"][PASS]], [1, 0])
        selected = JobVersion.objects.get(record__external_id="101")
        base = page.context["base"]
        self.client.post("/discover/", dict(action="select", base=base, job=selected.record_id,
                                            version=selected.pk))
        page = self.confirm(base=base, days="3", days_level="hard", salary="29000", salary_level="hard")
        self.assertContains(page, "保留选择")
        self.assertContains(page, "每周至少四天。")
        self.assertContains(page, "未披露")
        self.assertEqual(page.context["groups"][FAIL][0]["v"], selected)
        self.assertEqual(page.context["groups"][UNKNOWN][0]["v"].metadata["salary"], 30000)
        self.assertEqual(page.context["selected_result"][0], FAIL)
        self.search.assert_called_once_with("python")  # new conditions reuse allowed cache during throttle
        self.assertContains(self.client.get(f"/jobs/{selected.record_id}/"), "不符合")
        self.assertContains(self.client.post("/discover/", self.data), "已存在更新的条件")
        self.assertEqual(SearchIntent.objects.count(), 2)
        self.due()
        self.search.return_value = [ad(text="修正后的合成公告")]
        refresh_due()
        self.assertEqual(self.search.call_count, 2)  # latest intent only
        self.assertContains(self.client.get("/discover/"), "已有新版，需重新选择")
        self.assertRaises(Http404, get_job_snapshot, self.user, selected.record_id, selected.pk)

    def test_replay_claim_content_changes_expiry_and_removal(self):
        self.search.return_value = [ad(), ad()]
        self.confirm()
        job = Job.objects.get()
        run = SourceRun.objects.get()
        self.assertIsNone(claim(run.pk))
        self.due()
        attempt = claim(run.pk)
        self.assertIsNone(claim(run.pk))
        repeated = ad()
        repeated["version"]["metadata"]["timestamp"] = 99
        finish(attempt, [repeated])
        finish(attempt, [ad(text="stale")])
        run.refresh_from_db()
        self.assertEqual((run.batches, run.progress["new"], run.progress["changed"]), (2, 0, 0))
        self.assertEqual((Job.objects.count(), job.versions.count()), (1, 1))
        version = job.versions.first()
        snap = get_job_snapshot(self.user, job.pk, version.pk)
        self.assertEqual((snap["source_id"], snap["source_time"], snap["text"]), ("101", None, version.text))
        self.due()
        self.search.return_value = [{"external_id": "101", "removed": True}]
        refresh_due()
        self.assertContains(self.client.get("/discover/"), "无结果")
        self.assertContains(self.client.get(f"/jobs/{job.pk}/"), "已过期")
        self.assertRaises(Http404, get_job_snapshot, self.user, job.pk, version.pk)

    def test_disclosed_days_conflict_is_unknown_and_single_value_parses(self):
        conflict = "要求每周至少四天，每周至少三天。"
        self.assertNotIn("days", source.disclosed_terms(conflict, None))
        self.assertEqual(source.disclosed_terms("要求 SQL，每周至少四天。", None),
                         {"days": 4, "days_quote": "要求 SQL，每周至少四天。"})
        row = ad(text=conflict)
        self.assertNotIn("days", row["version"]["metadata"])
        status, _, evidence = evaluate({"days": 3, "days_level": "hard"},
                                       row["version"]["metadata"])
        self.assertEqual(status, UNKNOWN)
        self.assertIn("未披露", evidence[0])

    def test_isolated_failure_backoff_recovery_and_restriction(self):
        other = Mock(return_value=[ad("103", "另一来源正文")])
        source.SOURCES["test"] = replace(self.policy, search=other)
        self.confirm()
        self.due()
        self.search.side_effect = TimeoutError()
        other.return_value = [ad("103", "已更新另一来源")]
        refresh_due()
        run = SourceRun.objects.get(source=source.SOURCE)
        self.assertEqual((run.state, run.batches), ("暂时失败", 1))
        self.assertGreater(run.due, timezone.now())
        self.assertEqual(JobVersion.objects.filter(record__source="test").count(), 2)
        self.assertContains(self.client.get("/discover/"), "缓存 ·")
        Job.objects.filter(source=source.SOURCE).update(verified_at=timezone.now() - CACHE)
        self.assertNotContains(self.client.get("/discover/"), "缓存 ·")
        refresh(run.pk)
        self.assertEqual(self.search.call_count, 2)
        self.due()
        self.search.side_effect = None
        refresh_due()
        run.refresh_from_db()
        self.assertEqual((run.state, run.batches), ("已刷新", 2))
        self.due()
        self.search.side_effect = source.Restricted()
        refresh_due()
        self.due()
        refresh_due()
        self.assertEqual(self.search.call_count, 4)
        page = self.client.get("/discover/")
        self.assertContains(page, "已暂停")
        self.assertNotContains(page, "JobSearch #101")
        self.assertContains(page, "test #103")

    def test_separate_purposes_at_search_store_display_and_analysis(self):
        for purpose in ("search", "display", "store"):
            source.SOURCES[source.SOURCE] = replace(self.policy, purposes=source.PURPOSES - {purpose})
            previous = SearchIntent.objects.first()
            self.assertContains(self.confirm(base=previous.pk if previous else 0), "已暂停")
        self.search.assert_not_called()
        self.assertFalse(Job.objects.exists())
        source.SOURCES[source.SOURCE] = self.policy
        self.due()
        attempt = claim(SearchIntent.objects.first().runs.get().pk)
        source.SOURCES[source.SOURCE] = replace(self.policy, review_by=timezone.localdate())
        finish(attempt, [ad()])
        self.assertFalse(Job.objects.exists())
        source.SOURCES[source.SOURCE] = replace(self.policy, purposes=source.PURPOSES - {"analysis"})
        self.due()
        refresh_due()
        job = Job.objects.get()
        self.assertContains(self.client.get("/discover/"), "分析未获准")
        self.assertRaises(Http404, get_job_snapshot, self.user, job.pk, job.versions.first().pk)
        source.SOURCES[source.SOURCE] = replace(self.policy, purposes=source.PURPOSES - {"display"})
        self.assertEqual(self.client.get(f"/jobs/{job.pk}/").status_code, 404)
        self.assertNotContains(self.client.get("/jobs/"), "合成分析岗")

    def test_revoked_analysis_blocks_selection_and_marks_retained_unavailable(self):
        self.search.return_value = [ad(), ad("102", "SQL")]
        page = self.confirm()
        base = page.context["base"]
        first = JobVersion.objects.get(record__external_id="101")
        second = JobVersion.objects.get(record__external_id="102")
        self.client.post("/discover/", dict(action="select", base=base,
                                            job=first.record_id, version=first.pk))
        intent_obj = SearchIntent.objects.get()
        self.assertEqual(intent_obj.selected_id, first.pk)

        source.SOURCES[source.SOURCE] = replace(self.policy, purposes=source.PURPOSES - {"analysis"})
        response = self.client.post(
            "/discover/", dict(action="select", base=base,
                               job=second.record_id, version=second.pk), follow=True)
        self.assertContains(response, "不能选用此岗位")
        intent_obj.refresh_from_db()
        self.assertEqual(intent_obj.selected_id, first.pk)

        page = self.client.get("/discover/")
        self.assertContains(page, "分析未获准，暂不可用")
        self.assertNotContains(page, "保留选择")
        self.assertContains(page, "分析未获准，不可选")
        self.assertNotContains(page, "已选此岗")
        self.assertEqual(self.client.get(f"/jobs/{first.record_id}/").status_code, 200)

        SearchIntent.objects.filter(pk=intent_obj.pk).update(selected=None)
        self.client.post("/discover/", dict(action="select", base=base,
                                            job=second.record_id, version=second.pk))
        intent_obj.refresh_from_db()
        self.assertIsNone(intent_obj.selected_id)

        source.SOURCES[source.SOURCE] = self.policy
        self.client.post("/discover/", dict(action="select", base=base,
                                            job=second.record_id, version=second.pk))
        intent_obj.refresh_from_db()
        self.assertEqual(intent_obj.selected_id, second.pk)

    def test_account_scope_manual_job_and_readonly_feed(self):
        self.confirm()
        job = Job.objects.get()
        v = job.versions.first()
        for url in ("edit", "delete"):
            self.assertEqual(self.client.post(f"/jobs/{job.pk}/{url}/", {"version": 1}).status_code, 404)
        self.client.post("/jobs/new/", dict(company="合成星河", title="手贴", text="手贴正文"))
        manual = Job.objects.get(source="")
        mv = manual.versions.first()
        s = get_job_snapshot(self.user, manual.pk, mv.pk)
        self.assertEqual((s["link"], s["status"], s["verified_at"]), (None, "外部未核验", None))
        self.assertRaises(Http404, get_job_snapshot, self.user, job.pk, mv.pk)
        self.assertRaises(Http404, get_job_snapshot, self.other, job.pk, v.pk)
        self.client.force_login(self.other)
        for path in ("/discover/", "/jobs/"):
            self.assertNotContains(self.client.get(path), "合成分析岗")
        self.assertEqual(self.client.get(f"/jobs/{job.pk}/versions/1/").status_code, 404)

    @patch("workspace.discovery.intent.model_connection")
    def test_authorization_bound_to_recipient_purpose_fields_and_revision(self, connect):
        cfg = ModelConfig.objects.create(user=self.user, base_url="http://localhost:1122/v1", model="mock")
        data = dict(action="parse", ticket=intent.ticket(cfg), description=self.data["description"])
        self.assertContains(self.client.post("/discover/", data), "重新授权")
        connect.assert_not_called()
        conn = connect.return_value.__enter__.return_value
        response = conn.getresponse.return_value
        response.status = 200
        draft = {k: self.data[k] for k in intent.Conditions.base_fields}
        response.read.return_value = json.dumps({"choices": [{"message": {"content": json.dumps(draft)}}]})
        self.assertContains(self.client.post("/discover/", data | {"consent": "on"}), "未保存的模型草稿")
        self.assertEqual(json.loads(conn.request.call_args.args[2])["messages"][1]["content"], data["description"])
        response.read.return_value = '{"choices":[{"message":{"content":"{}"}}]}'
        self.assertContains(self.client.post("/discover/", data), "草稿字段无效")
        self.assertFalse(SearchIntent.objects.exists())
        for key in ("PURPOSE", "FIELDS"):
            with patch.object(intent, key, "新范围"):
                self.assertContains(self.client.post("/discover/", data), "重新授权")
        self.client.post("/settings/", {"base_url": "http://localhost:1123/v1", "model": "mock", "enabled": "on"})
        stale = self.client.post("/discover/", data | {"consent": "on"})
        self.assertContains(stale, "重新授权")
        self.assertFalse(stale.context["description"]["consent"].value())
        cfg.refresh_from_db()
        data.update(ticket=intent.ticket(cfg), consent="on")
        connect.return_value.__enter__.side_effect = lambda: self.client.post("/discover/", {"action": "revoke"})
        self.assertContains(self.client.post("/discover/", data), "重新授权")
        self.assertContains(self.client.post("/discover/", data), "重新授权")
        self.assertEqual(conn.request.call_count, 2)
        self.search.assert_not_called()

    @patch("workspace.discovery.source.http.client.HTTPSConnection")
    def test_only_allowlisted_topic_leaves_application(self, https):
        with self.assertRaises(ValueError):
            source.search("private@example.invalid")
        https.assert_not_called()
        conn = https.return_value
        response = conn.getresponse.return_value
        response.getheader.return_value = "application/json"
        response.status = 200
        response.read.return_value = b'{"hits":[]}'
        self.assertEqual(source.search("python"), [])
        conn.request.assert_called_once_with("GET", "/search?q=python&limit=10", headers={"Accept": "application/json"})
        for code in (302, 403, 429):
            response.status = code
            self.assertRaises(source.Restricted, source.search, "python")
        response.status = 200
        response.read.return_value = b"<html>captcha</html>"
        self.assertRaises(source.Restricted, source.search, "python")
