from secrets import token_urlsafe

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from facts.models import Fact, FactVersion
from product import demo_state as ds
from workspace.models import Job, JobVersion, Resume, ResumeVersion


User = get_user_model()


class DemoRoutesTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.client.post(reverse("demo_reset"))

    def test_landing_and_demo_dashboard_are_public(self):
        landing = self.client.get(reverse("dashboard"))
        self.assertEqual(landing.status_code, 200)
        self.assertContains(landing, "当前这一步")
        self.assertContains(landing, "确认 3 项经历")
        demo = self.client.get(reverse("demo_dashboard"))
        self.assertEqual(demo.status_code, 200)
        self.assertContains(demo, "演示数据")

    def test_all_demo_pages_render(self):
        urls = [
            reverse("demo_resumes"),
            reverse("demo_resume", args=["r1"]),
            reverse("demo_resume_edit", args=["r1"]),
            reverse("demo_resume_original", args=["r1"]),
            reverse("demo_resume_import"),
            reverse("demo_facts"),
            reverse("demo_fact", args=["f0"]),
            reverse("demo_fact", args=["f5"]),
            reverse("demo_fact_add"),
            reverse("demo_discover"),
            reverse("demo_job", args=["a"]),
            reverse("demo_job_new"),
            reverse("demo_match", args=["a"]),
            reverse("demo_match", args=["b"]),
            reverse("demo_match", args=["c2"]),
            reverse("demo_workspace", args=["a"]),
            reverse("demo_workspace", args=["b"]),
            reverse("demo_review", args=["b"]),
            reverse("demo_preview", args=["a"]),
            reverse("demo_versions"),
            reverse("demo_todos"),
            reverse("demo_account"),
            reverse("demo_retention"),
            reverse("demo_scenarios"),
            reverse("demo_delete", args=["resume", "r1"]),
            reverse("demo_delete", args=["fact", "f0"]),
            reverse("demo_delete", args=["version", "a"]),
            reverse("demo_delete", args=["account", "account"]),
        ]
        for url in urls:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "演示数据")
        export = self.client.get(reverse("demo_export", args=["b"]))
        self.assertEqual(export.status_code, 200)
        self.assertContains(export, "可导出的同版 PDF 内容")

    def test_historical_jd_version_is_read_only(self):
        url = reverse("demo_job", args=["c"]) + "?version=1"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "历史 JD 版本")
        self.assertNotContains(response, "纠正此条")

    def test_custom_job_fallback_match_does_not_invent_evidence(self):
        response = self.client.post(
            reverse("demo_job_new"),
            {
                "title": "测试数据岗位",
                "company": "虚构公司",
                "link": "",
                "text": "负责整理数据。\n需要细心。",
            },
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        state = self.client.session[ds.SESSION_KEY]
        job_id = state["jobs"][-1]["id"]
        self.client.post(reverse("demo_match_analyze", args=[job_id]))
        state = self.client.session[ds.SESSION_KEY]
        items = state["match"][job_id]["items"]
        self.assertTrue(items)
        self.assertTrue(all(item["conclusion"] == "信息不足" for item in items))


class DemoStateMachineTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.client.post(reverse("demo_reset"))

    def state(self):
        return self.client.session[ds.SESSION_KEY]

    def test_demo_never_writes_real_tables(self):
        self.client.post(
            reverse("demo_fact_action", args=["f0"]), {"action": "confirm"}
        )
        self.client.post(
            reverse("demo_resume_import"),
            {"title": "演示导入", "text": "示例大学 本科\n使用 SQL 做统计"},
        )
        self.client.post(
            reverse("demo_workspace_action", args=["a"]),
            {"action": "accept", "proposal_id": "p_add"},
        )
        self.assertEqual(Resume.objects.count(), 0)
        self.assertEqual(Job.objects.count(), 0)
        self.assertEqual(Fact.objects.count(), 0)

    def test_conflict_fact_cannot_be_confirmed(self):
        response = self.client.post(
            reverse("demo_fact_action", args=["f5"]), {"action": "confirm"}, follow=True
        )
        self.assertContains(response, "矛盾")
        self.assertEqual(self.state()["facts"][-1]["status"], "pending")

    def test_fact_edit_invalidates_approval_and_export(self):
        state = self.state()
        self.assertEqual(state["progress"]["b"]["approval"]["status"], "valid")
        self.client.post(
            reverse("demo_fact_action", args=["f1"]),
            {"action": "edit", "category": "技能", "text": "会使用 SQL，能完成基础数据统计与周报。"},
        )
        state = self.state()
        self.assertEqual(state["progress"]["b"]["approval"]["status"], "invalid")
        self.assertEqual(state["progress"]["b"]["status"], "needs_review")
        response = self.client.get(reverse("demo_export", args=["b"]), follow=True)
        self.assertContains(response, "没有有效终审")

    def test_jd_new_version_invalidates_match_and_approval(self):
        self.client.post(
            reverse("demo_job_new_version", args=["a"]),
            {"text": "熟练使用 SQL，能够完成数据统计与基础分析。\n每周至少到岗三天。"},
        )
        state = self.state()
        self.assertEqual(state["match"]["a"]["status"], "stale")
        self.assertEqual(state["jobs"][0]["jd_versions"][0]["number"], 2)
        self.assertEqual(state["jobs"][0]["jd_versions"][1]["number"], 1)

    def test_parser_rejects_promoting_inference(self):
        response = self.client.post(
            reverse("demo_job_parse_edit", args=["a", "infer_report"]),
            {"kind": "明确要求", "label": "推断项", "quote": "校园活动数据整理与分析。"},
            follow=True,
        )
        self.assertContains(response, "不能升格")

    def test_edit_after_accept_rejects_unsupported_claims(self):
        self.client.post(
            reverse("demo_workspace_action", args=["a"]),
            {"action": "accept", "proposal_id": "p_add"},
        )
        response = self.client.post(
            reverse("demo_workspace_action", args=["a"]),
            {"action": "undo"},
            follow=True,
        )
        self.assertContains(response, "已撤销")
        response = self.client.post(
            reverse("demo_workspace_action", args=["a"]),
            {
                "action": "edit_accept",
                "proposal_id": "p_add",
                "edited_text": "技能：SQL，提升 300% 效率",
            },
            follow=True,
        )
        self.assertNotContains(response, "已按编辑后的内容接受")
        state = self.state()
        p_add = next(p for p in state["progress"]["a"]["proposals"] if p["id"] == "p_add")
        self.assertEqual(p_add["status"], "pending")

    def test_consent_revoke_blocks_match_without_sending(self):
        self.client.post(
            reverse("demo_consent_action", args=["match"]), {"action": "revoke"}
        )
        before = self.state()["match"]["b"]["run"]
        response = self.client.post(
            reverse("demo_match_analyze", args=["b"]), follow=True
        )
        self.assertContains(response, "授权已撤回")
        state = self.state()
        self.assertEqual(state["match"]["b"]["run"], before)

    def test_review_requires_conflict_acknowledgement(self):
        self.client.post(
            reverse("demo_workspace_action", args=["a"]),
            {"action": "accept", "proposal_id": "p_add"},
        )
        self.client.post(
            reverse("demo_workspace_action", args=["a"]),
            {"action": "reject", "proposal_id": "p_delete"},
        )
        self.client.post(
            reverse("demo_workspace_action", args=["a"]),
            {"action": "reject", "proposal_id": "p_reorder"},
        )
        self.client.post(reverse("demo_workspace_action", args=["a"]), {"action": "save"})
        response = self.client.post(reverse("demo_review_approve", args=["a"]), {}, follow=True)
        self.assertContains(response, "请先勾选确认")
        self.assertIsNone(self.state()["progress"]["a"].get("approval"))
        response = self.client.post(
            reverse("demo_review_approve", args=["a"]), {"ack_conflict": "1"}, follow=True
        )
        self.assertContains(response, "审批有效")
        self.assertEqual(self.state()["progress"]["a"]["approval"]["status"], "valid")

    def test_retention_renew_resets_timer(self):
        response = self.client.post(
            reverse("demo_retention_renew", args=["ret_fact_f0"]), follow=True
        )
        self.assertContains(response, "重算 90 天")
        item = next(i for i in self.state()["retention"] if i["id"] == "ret_fact_f0")
        self.assertEqual(item["days_left"], 90)
        self.assertEqual(item["status"], "active")

    def test_delete_fact_clears_related_lines_and_invalidates_approval(self):
        self.client.post(reverse("demo_fact_action", args=["f1"]), {"action": "withdraw"})
        state = self.state()
        self.assertEqual(state["progress"]["b"]["approval"]["status"], "invalid")
        self.assertEqual(state["match"]["b"]["status"], "stale")
        self.assertNotIn("b", state["facts"][1]["selected_for"])
        self.client.post(reverse("demo_delete_confirm", args=["fact", "f1"]))
        state = self.state()
        self.assertTrue(all(f["id"] != "f1" for f in state["facts"]))
        self.assertFalse(any("SQL" in line for line in state["progress"]["b"]["lines"]))

    def test_blank_workspace_walks_to_valid_export(self):
        self.client.post(reverse("demo_start_fresh"))
        blank = self.client.get(reverse("demo_dashboard"))
        self.assertContains(blank, "放入现有简历")
        self.client.post(reverse("demo_load_sample_resume"))
        state = self.state()
        self.assertEqual([f["status"] for f in state["facts"]], ["pending"] * 4)
        for fact in list(state["facts"]):
            self.client.post(
                reverse("demo_fact_action", args=[fact["id"]]),
                {"action": "confirm", "next": "next_fact"},
            )
        self.client.post(reverse("demo_load_sample_jobs"))
        self.client.post(reverse("demo_job_select", args=["a"]), {"next": "match"})
        for fact_id in ("f1", "f3"):
            self.client.post(
                reverse("demo_fact_action", args=[fact_id]),
                {"action": "select", "job_id": "a", "next": "match"},
            )
        self.client.post(reverse("demo_match_analyze", args=["a"]))
        state = self.state()
        conclusions = {
            item["id"]: item["conclusion"] for item in state["match"]["a"]["items"]
        }
        self.assertEqual(conclusions["req_sql"], "已体现")
        self.assertEqual(conclusions["req_days"], "明确缺口")
        self.assertEqual(
            [p["id"] for p in state["progress"]["a"]["proposals"]],
            ["p_add", "p_delete", "p_reorder"],
        )
        for action, proposal_id in (
            ("accept", "p_add"),
            ("reject", "p_delete"),
            ("reject", "p_reorder"),
        ):
            self.client.post(
                reverse("demo_workspace_action", args=["a"]),
                {"action": action, "proposal_id": proposal_id},
            )
        response = self.client.post(
            reverse("demo_workspace_action", args=["a"]), {"action": "save"}, follow=True
        )
        self.assertContains(response, "终审")
        response = self.client.post(
            reverse("demo_review_approve", args=["a"]), {"ack_conflict": "1"}, follow=True
        )
        self.assertContains(response, "审批有效")
        export = self.client.get(reverse("demo_export", args=["a"]))
        self.assertEqual(export.status_code, 200)
        self.assertContains(export, "可导出的同版 PDF 内容")

    def test_account_delete_and_reset(self):
        response = self.client.post(
            reverse("demo_delete_confirm", args=["account", "account"])
        )
        self.assertContains(response, "已删除")
        state = self.state()
        self.assertEqual(state["jobs"], [])
        self.assertEqual(state["facts"], [])
        response = self.client.get(reverse("demo_dashboard"), follow=True)
        self.assertContains(response, "已删除")
        response = self.client.post(reverse("demo_reset"), follow=True)
        self.assertContains(response, "已重置")
        self.assertEqual(len(self.state()["jobs"]), 5)


class RealWorkspaceTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="realuser", password=token_urlsafe(18))
        self.client = Client()

    def test_login_required_for_real_pages(self):
        for name in ("account_settings", "resumes", "jobs", "settings", "facts:index", "rewriting:versions"):
            response = self.client.get(reverse(name))
            self.assertEqual(response.status_code, 302)
            self.assertIn("/login/", response["Location"])

    def test_authenticated_dashboard_uses_real_data_only(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "真实工作区")
        self.assertNotContains(response, "演示数据</span>")
        self.assertContains(response, "导入第一份简历初稿")

        resume = Resume.objects.create(user=self.user, title="真实简历", original="")
        version = ResumeVersion.objects.create(
            record=resume, number=1, text="真实大学 本科\n使用 SQL 做统计"
        )
        fact = Fact.objects.create(source=version, origin="manual")
        FactVersion.objects.create(
            fact=fact, number=1, category="skill", text="使用 SQL 做统计", action="create"
        )
        job = Job.objects.create(user=self.user)
        JobVersion.objects.create(
            record=job, number=1, title="真实岗位", company="真实公司", text="需要 SQL。"
        )
        response = self.client.get(reverse("dashboard"))
        self.assertContains(response, "真实简历")
        self.assertContains(response, "真实岗位")
        self.assertContains(response, "使用 SQL 做统计")
        self.assertEqual(self.client.get(reverse("resumes")).status_code, 200)
        self.assertEqual(self.client.get(reverse("facts:index")).status_code, 200)
        self.assertEqual(self.client.get(reverse("account_settings")).status_code, 200)

    def test_real_dashboard_and_nav_use_real_m6_version_center(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("dashboard"))
        self.assertContains(response, reverse("rewriting:versions"))
        self.assertContains(response, "1–6")
        self.assertNotContains(response, "仅演示")
        versions = self.client.get(reverse("rewriting:versions"))
        self.assertEqual(versions.status_code, 200)
        self.assertContains(versions, "按岗版本中心")
        self.assertContains(versions, 'class="btn"')
        self.assertContains(versions, 'class="card panel"')

    def test_register_login_and_account_pages(self):
        password = token_urlsafe(18)
        response = self.client.post(
            reverse("register"),
            {"username": "newuser", "password1": password, "password2": password},
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(User.objects.filter(username="newuser").exists())
        self.client.logout()
        response = self.client.post(
            reverse("login"), {"username": "newuser", "password": password}
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)
        self.assertEqual(self.client.get(reverse("password_change")).status_code, 200)

    def test_real_resume_import_and_fact_extraction_render(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("new_resume"),
            {"title": "导入测试", "text": "测试大学 本科\n使用 SQL 完成统计\n加油"},
        )
        self.assertEqual(response.status_code, 302)
        resume = Resume.objects.get(user=self.user)
        version = resume.versions.first()
        self.assertIsNotNone(version)
        self.assertEqual(self.client.get(reverse("resume", args=[resume.pk])).status_code, 200)
        response = self.client.get(reverse("facts:source", args=[version.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "本地提取草稿")
        response = self.client.post(
            reverse("facts:source", args=[version.pk]), {"action": "local"}, follow=True
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(Fact.objects.filter(source=version).exists())


class BasecoatFrontendTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.client.post(reverse("demo_reset"))

    def test_demo_shell_loads_pinned_basecoat_before_app_css(self):
        response = self.client.get(reverse("demo_dashboard"))
        html = response.content.decode()
        self.assertContains(response, "vendor/basecoat/basecoat-vega.cdn.min.css")
        self.assertContains(response, "vendor/basecoat/all.min.js")
        self.assertLess(
            html.index("vendor/basecoat/basecoat-vega.cdn.min.css"),
            html.index("static/app.css"),
        )
        self.assertContains(response, 'class="card task-card"')
        self.assertContains(response, 'class="btn"')
        self.assertNotIn("tabler", html.lower())

    def test_prototype_comparison_routes_removed_from_runnable_app(self):
        for path in ("/prototype/", "/prototype/basecoat/", "/prototype/tabler/"):
            self.assertEqual(self.client.get(path).status_code, 404)

    def test_login_form_controls_receive_basecoat_classes(self):
        response = self.client.get(reverse("login"))
        self.assertContains(response, 'name="username"')
        self.assertContains(response, 'class="input"')
        self.assertContains(response, 'class="btn"')
