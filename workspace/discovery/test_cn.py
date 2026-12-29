"""M2 domestic source checks with a mocked Ego/JobFlow result; no live sites are called."""
import json
import tempfile
from datetime import date, datetime, timedelta, timezone as dt_timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.http import Http404
from django.test import TestCase, override_settings
from django.utils import timezone

from workspace.models import Job, JobVersion, SearchIntent, SourceGate, SourceRun
from . import intent, jobflow, source
from .jobs import FAIL, PASS, UNKNOWN, evaluate, get_job_snapshot
from .refresh import claim, finish, ingest, refresh_due


def shixiseng_record(key="inn_abc12345", jd="工作职责：\n1、协助完成数据分析。\n任职要求：\n1、熟悉 SQL 与 Python。",
                     salary="200-400/天", title="数据分析实习生", company="合成数据科技", city="上海"):
    return {
        "channel": "shixiseng", "source_external_id": key,
        "source_url": f"https://www.shixiseng.com/intern/{key}?pcm=pc_SearchList",
        "company_name": company, "job_title": title, "city": city,
        "salary_text": salary, "attendance_terms": "5天/周 · 实习3个月",
        "published_at": "2026-12-28 10:00:00 刷新", "raw_jd": "原始位置",
        "clean_full_jd": jd, "employment_type": "intern",
    }


def shixiseng_result(records=None):
    return {"status": "success", "records": records if records is not None else [shixiseng_record()]}


class JobFlowMappingTests(TestCase):
    def test_local_model_intent_allows_blank_levels_and_topic_level(self):
        draft = {
            "topic": "数据分析", "city": "上海", "days": 5, "salary": None, "remote": False,
            "topic_level": "", "city_level": None, "days_level": "hard",
            "salary_level": "", "remote_level": None,
        }
        cleaned = intent.validate(draft)
        self.assertEqual(cleaned["city"], "上海")
        self.assertEqual(cleaned["days"], 5)
        self.assertEqual((cleaned["salary"], cleaned["remote"]), (None, ""))
        self.assertEqual((cleaned["salary_currency"], cleaned["salary_period"]), ("", ""))
        self.assertEqual(
            [cleaned[key] for key in ("city_level", "days_level", "salary_level", "remote_level")],
            ["prefer", "hard", "prefer", "prefer"])
        currency = intent.validate(draft | {
            "salary": 20000, "salary_currency": "cny", "salary_period": "MONTHLY"})
        self.assertEqual((currency["salary_currency"], currency["salary_period"]), ("CNY", "monthly"))
        blank_currency = intent.validate(draft | {"salary": 20000})
        self.assertEqual((blank_currency["salary_currency"], blank_currency["salary_period"]),
                         ("", "monthly"))

    def test_cny_salary_days_city_and_snapshot_mapping(self):
        fixed = datetime(2026, 12, 29, 12, 0, tzinfo=dt_timezone.utc)
        row = jobflow.map_record("Shixiseng", shixiseng_record(), fetched_at=fixed)
        self.assertEqual(row["external_id"], "inn_abc12345")
        self.assertEqual(row["version"]["link"], "https://www.shixiseng.com/intern/inn_abc12345")
        self.assertEqual(row["version"]["text"], shixiseng_record()["clean_full_jd"])
        meta = row["version"]["metadata"]
        self.assertEqual(meta["published"], "2026-12-28T10:00:00+08:00")
        self.assertEqual(meta["timestamp"], fixed.isoformat())
        self.assertEqual(meta["city_normalized"], "上海")
        self.assertEqual(meta["attendance_terms"], "5天/周 · 实习3个月")
        self.assertEqual((meta["days"], meta["days_quote"]), (5, "5天/周 · 实习3个月"))
        self.assertEqual((meta["salary"], meta["salary_unit"], meta["currency"]),
                         (None, "daily", "CNY"))
        self.assertEqual((meta["salary_min"], meta["salary_max"]), (200, 400))
        monthly = jobflow.map_record("Shixiseng", shixiseng_record(salary="15k-25k/月"), fetched_at=fixed)
        self.assertEqual(monthly["version"]["metadata"]["salary"], 15000)
        self.assertEqual(monthly["version"]["metadata"]["salary_max"], 25000)
        self.assertEqual(monthly["version"]["metadata"]["salary_unit"], "monthly")
        self.assertEqual(monthly["version"]["metadata"]["currency"], "CNY")
        self.assertEqual(jobflow.parse_cny_salary("薪资面议")["unit"], "unknown")
        self.assertIsNone(jobflow.parse_cny_salary("200-400/天")["monthly"])
        district = jobflow.map_record("Shixiseng", shixiseng_record(city="上海·浦东新区"))
        self.assertEqual(district["version"]["metadata"]["city_normalized"], "上海")
        self.assertIsNone(jobflow.parse_days("4天/周，3天/周"))
        self.assertEqual(jobflow.parse_days("4天/周，4天/周"), 4)
        conflict = shixiseng_record()
        conflict["attendance_terms"] = "4天/周，3天/周"
        self.assertNotIn("days", jobflow.map_record("Shixiseng", conflict)["version"]["metadata"])

    def test_same_jd_derived_metadata_updates_in_place_and_text_change_versions(self):
        user = get_user_model().objects.create_user("owner")
        intent = SearchIntent.objects.create(user=user, description="合成", conditions={})
        run = SourceRun.objects.create(intent=intent, source="Shixiseng")
        record = shixiseng_record(jd="同一段工作职责与任职要求。")
        stale = jobflow.map_record("Shixiseng", record)
        stale["version"]["metadata"].update(
            days=7, days_quote="旧解析", salary=9999, salary_min=9999,
            salary_max=9999, salary_unit="monthly", currency="USD")
        now = timezone.now()
        ingest(run, [stale], now)
        job = Job.objects.get(user=user, source="Shixiseng")
        version = job.versions.get()
        self.assertEqual((version.metadata["days"], version.metadata["salary_max"]), (7, 9999))

        fresh = jobflow.map_record("Shixiseng", record)
        ingest(run, [fresh], now)
        version.refresh_from_db()
        self.assertEqual((Job.objects.count(), job.versions.count()), (1, 1))
        self.assertEqual(
            (version.metadata["days"], version.metadata["days_quote"],
             version.metadata["salary"], version.metadata["salary_max"],
             version.metadata["salary_unit"], version.metadata["currency"]),
            (5, "5天/周 · 实习3个月", None, 400, "daily", "CNY"))
        self.assertEqual((run.batches, run.progress["new"], run.progress["changed"]), (2, 0, 0))

        changed = jobflow.map_record("Shixiseng", shixiseng_record(jd="新的工作职责与任职要求。"))
        ingest(run, [changed], now)
        self.assertEqual((job.versions.count(), job.versions.first().number), (2, 2))
        self.assertEqual((run.progress["new"], run.progress["changed"]), (0, 1))

    def test_raw_attendance_change_versions_and_keeps_old_metadata(self):
        user = get_user_model().objects.create_user("owner")
        search_intent = SearchIntent.objects.create(user=user, description="合成", conditions={})
        run = SourceRun.objects.create(intent=search_intent, source="Shixiseng")
        now = timezone.now()
        record = shixiseng_record(jd="同一段工作职责与任职要求。")
        ingest(run, [jobflow.map_record("Shixiseng", record)], now)
        job = Job.objects.get(user=user, source="Shixiseng")
        first = job.versions.get()
        self.assertEqual((first.metadata["days"], first.metadata["attendance_terms"]),
                         (5, "5天/周 · 实习3个月"))

        # Re-parsing only derived days/days_quote keeps the same version in place.
        first.metadata = {**first.metadata, "days": 7, "days_quote": "旧解析"}
        first.save(update_fields=["metadata"])
        ingest(run, [jobflow.map_record("Shixiseng", record)], now)
        first.refresh_from_db()
        self.assertEqual((job.versions.count(), first.metadata["days"]), (1, 5))
        self.assertEqual((run.progress["new"], run.progress["changed"]), (0, 0))

        changed_record = shixiseng_record(jd="同一段工作职责与任职要求。")
        changed_record["attendance_terms"] = "4天/周 · 实习3个月"
        ingest(run, [jobflow.map_record("Shixiseng", changed_record)], now)
        first.refresh_from_db()
        latest = job.versions.first()
        self.assertEqual((job.versions.count(), latest.number), (2, 2))
        self.assertEqual((first.metadata["days"], first.metadata["attendance_terms"]),
                         (5, "5天/周 · 实习3个月"))
        self.assertEqual((latest.metadata["days"], latest.metadata["attendance_terms"]),
                         (4, "4天/周 · 实习3个月"))
        self.assertEqual((run.progress["new"], run.progress["changed"]), (0, 1))

    def test_invalid_identifier_url_and_auth_status(self):
        record = shixiseng_record()
        record["source_url"] = "https://evil.example/intern/inn_abc12345"
        with self.assertRaises(ValueError):
            jobflow.map_record("Shixiseng", record)
        with self.assertRaises(jobflow.JobFlowDenied):
            jobflow.rows_from_result("Shixiseng", {"status": "paused_risk", "stop_reason": "captcha"})
        with self.assertRaises(jobflow.JobFlowDenied):
            jobflow.rows_from_result("BOSS", {"status": "auth_expired", "stop_reason": "sign-in"})
        with self.assertRaises(jobflow.JobFlowError):
            jobflow.rows_from_result("Shixiseng", {"status": "failed", "error": "x"})

    def test_runner_executes_assembled_program_and_reads_result(self):
        with tempfile.TemporaryDirectory() as directory:
            with override_settings(PRIVATE_DIR=Path(directory)), \
                    patch.object(jobflow, "_ego_browser", return_value="/usr/bin/false"), \
                    patch.object(jobflow.subprocess, "run") as run:
                run.return_value = SimpleNamespace(
                    returncode=0, stdout='__JOBFLOW_RESULT__:' + json.dumps(shixiseng_result()), stderr="")
                result = jobflow.run_collector("shixiseng_collect", {"keywords": ["数据分析"]})
                self.assertEqual(result["status"], "success")
                program = run.call_args.kwargs["input"]
                self.assertIn("const __JOBFLOW_CONFIG_PATH__", program)
                self.assertIn("finishRun", program)
                self.assertEqual(run.call_args.args[0], ["/usr/bin/false", "nodejs"])
                config_path = Path(json.loads(program.splitlines()[0].split(" = ")[1].rstrip(";")))
                self.assertTrue(str(config_path).startswith(directory))
            with self.assertRaises(ValueError):
                jobflow.run_collector("unknown_collector", {})

    def test_cn_policy_blocks_at_review_date(self):
        with patch.object(source.timezone, "localdate",
                          return_value=source.CN_REVIEW_BY - timedelta(days=1)):
            self.assertTrue(source.allowed("Shixiseng", "search"))
            self.assertTrue(source.allowed("BOSS", "search"))
        with patch.object(source.timezone, "localdate", return_value=source.CN_REVIEW_BY):
            self.assertFalse(source.allowed("Shixiseng", "search"))
            self.assertFalse(source.allowed("BOSS", "search"))


class DomesticDiscoveryTests(TestCase):
    def setUp(self):
        self.enterContext(patch.object(source.timezone, "localdate", return_value=date(2026, 12, 29)))
        self.user = get_user_model().objects.create_user("owner")
        self.other = get_user_model().objects.create_user("other")
        self.client.force_login(self.user)
        self.data = {
            "description": "想找上海的数据分析实习，每周最多出勤 5 天。", "action": "confirm",
            "base": "0", "topic": "数据分析", "city": "上海", "days": "5", "salary": "",
            "salary_currency": "", "salary_period": "",
            "remote": "", **{key + "_level": "prefer" for key in ("city", "days", "salary", "remote")},
        }
        self.data["days_level"] = "hard"

    def confirm(self, **kwargs):
        return self.client.post("/discover/", self.data | kwargs, follow=True)

    def due(self):
        SourceGate.objects.update(available=None)
        SourceRun.objects.update(due=None)

    def test_chinese_intent_ingest_refresh_replay_change_and_restriction(self):
        def fake_collector(script, config, **kwargs):
            if script == "boss_collect":
                return {"status": "auth_expired", "stop_reason": "Browser displayed a sign-in wall"}
            return shixiseng_result()

        with patch.object(jobflow, "run_collector", side_effect=fake_collector) as run:
            page = self.confirm()
            self.assertEqual(page.status_code, 200)
            self.assertNotContains(page, "JobSearch #")
            self.assertContains(page, "数据分析实习生")
            self.assertContains(page, "合成数据科技")
            self.assertContains(page, "200-400/天")
            self.assertContains(page, "Owner 授权采集")
            self.assertEqual(SearchIntent.objects.count(), 1)
            self.assertEqual(SourceRun.objects.filter(source="JobSearch").count(), 0)
            src_run = SourceRun.objects.get(source="Shixiseng")
            boss_run = SourceRun.objects.get(source="BOSS")
            self.assertEqual((src_run.state, src_run.batches, src_run.progress["new"]), ("已刷新", 1, 1))
            self.assertEqual(boss_run.state, "已暂停")
            self.assertTrue(SourceGate.objects.get(source="BOSS").paused)
            self.assertFalse(SourceGate.objects.get(source="Shixiseng").paused)
            job = Job.objects.get(source="Shixiseng", external_id="inn_abc12345")
            version = job.versions.get()
            self.assertEqual((version.title, version.company), ("数据分析实习生", "合成数据科技"))
            self.assertEqual(version.link, "https://www.shixiseng.com/intern/inn_abc12345")
            snap = get_job_snapshot(self.user, job.pk, version.pk)
            self.assertEqual((snap["source"], snap["source_id"], snap["source_type"]),
                             ("Shixiseng", "inn_abc12345", "feed"))
            self.assertEqual(snap["source_time"], "2026-12-28T10:00:00+08:00")
            self.assertTrue(snap["permission"].startswith("Owner 授权采集"))
            self.assertEqual(snap["status"], "已核验")
            self.assertIsNotNone(snap["fetched_at"])
            self.assertIsNotNone(snap["verified_at"])
            self.assertRaises(Http404, get_job_snapshot, self.other, job.pk, version.pk)
            self.assertContains(self.client.get(f"/jobs/{job.pk}/"), "熟悉 SQL 与 Python")
            self.assertEqual(run.call_count, 2)

            self.due()
            refresh_due()
            src_run.refresh_from_db()
            self.assertEqual((src_run.batches, src_run.progress["new"], src_run.progress["changed"]),
                             (2, 0, 0))
            self.assertEqual((Job.objects.count(), JobVersion.objects.count()), (1, 1))
            self.assertEqual(run.call_count, 3)  # BOSS remains paused, not re-queried

            self.due()
            attempt = claim(src_run.pk)
            rows = [jobflow.map_record("Shixiseng", shixiseng_record())]
            finish(attempt, rows)
            src_run.refresh_from_db()
            self.assertEqual((src_run.batches, src_run.progress["new"], src_run.progress["changed"]),
                             (3, 0, 0))
            self.assertEqual((Job.objects.count(), JobVersion.objects.count()), (1, 1))

            changed = shixiseng_result([shixiseng_record(jd="工作职责：\n1、数据分析并跟进活动。\n任职要求：\n1、熟悉 SQL、Python 与 Hadoop。")])
            run.side_effect = lambda script, config, **kw: changed if script == "shixiseng_collect" else fake_collector(script, config, **kw)
            self.due()
            refresh_due()
            self.assertEqual(JobVersion.objects.count(), 2)
            self.assertEqual(job.versions.first().number, 2)
            self.assertRaises(Http404, get_job_snapshot, self.user, job.pk, version.pk)

            run.side_effect = lambda script, config, **kw: {"status": "paused_risk", "stop_reason": "captcha"}
            self.due()
            refresh_due()
            src_run.refresh_from_db()
            self.assertEqual(src_run.state, "已暂停")
            self.assertTrue(SourceGate.objects.get(source="Shixiseng").paused)

    def test_evaluate_cny_city_days_and_daily_unknown(self):
        conditions = {"topic": "", "city": "上海", "city_level": "hard", "days": 5,
                      "days_level": "hard", "salary": 10000, "salary_level": "hard",
                      "salary_currency": "CNY", "salary_period": "monthly",
                      "remote": "", "remote_level": "prefer"}
        monthly = jobflow.map_record("Shixiseng", shixiseng_record(salary="15k-25k/月"))["version"]["metadata"]
        self.assertEqual(evaluate(conditions, monthly)[0], PASS)
        self.assertEqual(evaluate(conditions | {"salary": 20000}, monthly)[0], FAIL)
        self.assertEqual(evaluate(conditions | {"salary_currency": "SEK"}, monthly)[0], UNKNOWN)
        self.assertEqual(evaluate(conditions | {"salary_currency": ""}, monthly)[0], UNKNOWN)
        self.assertEqual(evaluate(conditions | {"salary_period": "daily"}, monthly)[0], UNKNOWN)
        self.assertEqual((monthly["currency"], monthly["salary_unit"]), ("CNY", "monthly"))
        daily = jobflow.map_record("Shixiseng", shixiseng_record())["version"]["metadata"]
        self.assertEqual(evaluate(conditions, daily)[0], UNKNOWN)
        other_city = jobflow.map_record("Shixiseng", shixiseng_record(city="全国"))["version"]["metadata"]
        self.assertEqual(evaluate(conditions, other_city)[0], FAIL)
        district = jobflow.map_record("Shixiseng", shixiseng_record(city="上海·浦东新区"))["version"]["metadata"]
        self.assertEqual(evaluate(conditions | {"salary": "", "salary_level": "prefer"}, district)[0], PASS)
        sek = source.posting({
            "id": "201", "webpage_url": "https://arbetsformedlingen.se/platsbanken/annonser/201",
            "headline": "合成分析岗", "employer": {"name": "合成星河"},
            "description": {"text": "要求 SQL。"},
            "workplace_address": {"municipality": "Lund"},
            "workplace_model": {"label": "Hybridarbete"},
            "salary_description": "30 000 kr/månad", "source_type": "VIA_JOBPOSTING",
        })["version"]["metadata"]
        self.assertEqual((sek["currency"], sek["salary_unit"], sek["salary"]),
                         ("SEK", "monthly", 30000))
        salary_only = {"city": "", "city_level": "prefer", "days": "", "days_level": "prefer",
                       "salary": 10000, "salary_level": "hard", "salary_currency": "CNY",
                       "salary_period": "monthly", "remote": "", "remote_level": "prefer"}
        self.assertEqual(evaluate(salary_only, monthly)[0], PASS)
        self.assertEqual(evaluate(salary_only | {"salary": 20000}, monthly)[0], FAIL)
        self.assertEqual(evaluate(salary_only | {"salary_currency": "SEK"}, monthly)[0], UNKNOWN)
        self.assertEqual(evaluate(salary_only, sek)[0], UNKNOWN)
        self.assertEqual(evaluate(salary_only | {"salary_currency": ""}, sek)[0], UNKNOWN)
        self.assertEqual(evaluate(salary_only | {"salary_currency": "SEK"}, sek)[0], PASS)
        self.assertEqual(
            evaluate(salary_only | {"salary": 40000, "salary_currency": "SEK"}, sek)[0], FAIL)

    def test_cny_sek_hard_salary_isolation_across_sources(self):
        sek_ad = source.posting({
            "id": "201", "webpage_url": "https://arbetsformedlingen.se/platsbanken/annonser/201",
            "headline": "合成瑞典分析岗", "employer": {"name": "合成北欧"},
            "description": {"text": "要求 SQL。"},
            "workplace_address": {"municipality": "Lund"},
            "workplace_model": {"label": "Hybridarbete"},
            "salary_description": "30 000 kr/månad", "source_type": "VIA_JOBPOSTING",
        })
        jobsearch = Mock(return_value=[sek_ad])

        def fake_collector(script, config, **kwargs):
            if script == "shixiseng_collect":
                return shixiseng_result([shixiseng_record(salary="25k-30k/月")])
            return {"status": "auth_expired", "stop_reason": "Browser displayed a sign-in wall"}

        with patch.dict(source.SOURCES, {
                source.SOURCE: source.Policy(source.PURPOSES, date.max, jobsearch)}), \
                patch.object(jobflow, "run_collector", side_effect=fake_collector):
            page = self.confirm(topic="", city="", days="", salary="20000",
                                salary_currency="CNY", salary_period="monthly",
                                salary_level="hard")
        self.assertEqual(page.status_code, 200)
        statuses = {item["job"].source: label
                    for label, items in page.context["groups"].items() for item in items}
        self.assertEqual(statuses["JobSearch"], UNKNOWN)
        self.assertEqual(statuses["Shixiseng"], PASS)
