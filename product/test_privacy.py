from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse


User = get_user_model()


class PrivacyPageTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="privacyuser")
        self.client = Client()

    def test_privacy_requires_login(self):
        url = reverse("privacy")
        self.assertEqual(url, "/privacy/")
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response["Location"])
        self.assertIn("next=/privacy/", response["Location"])

    def test_privacy_page_renders_real_shell_not_demo_and_no_simulated_data(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("privacy"))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        self.assertContains(response, "数据与隐私")
        self.assertContains(response, 'class="shell-real"')
        self.assertNotContains(response, 'class="shell-demo"')
        self.assertNotContains(response, "虚构人物林舟")
        self.assertNotContains(response, "演示数据</span>")
        self.assertContains(response, "真实账户 · 仅本人可见")

        # The page shell is static: no fake items, reminders, receipts, or
        # simulated success are rendered server-side on this branch.
        self.assertNotContains(response, "留存接口尚未接通")
        self.assertContains(response, "正在读取留存状态…")
        self.assertContains(response, 'id="privacy-root"')
        self.assertContains(response, 'data-privacy-root')
        self.assertContains(response, 'data-api-base="/retention/"')
        self.assertContains(response, 'data-username="privacyuser"')
        self.assertContains(response, "static/privacy.js")
        self.assertNotIn("林舟", html)
        self.assertNotIn("localStorage", html)

    def test_privacy_page_loads_pinned_basecoat_then_app_css_then_script(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("privacy"))
        html = response.content.decode()
        self.assertContains(response, "vendor/basecoat/basecoat-vega.cdn.min.css")
        self.assertContains(response, "vendor/basecoat/all.min.js")
        self.assertLess(
            html.index("vendor/basecoat/basecoat-vega.cdn.min.css"),
            html.index("static/app.css"),
        )
        self.assertLess(
            html.index("static/app.js"),
            html.index("static/privacy.js"),
        )
        self.assertContains(response, "</body>")
        self.assertNotIn("tabler", html.lower())

    def test_nav_marks_privacy_active_and_entries_exist_on_dashboard_and_account(self):
        self.client.force_login(self.user)
        privacy = self.client.get(reverse("privacy"))
        self.assertContains(
            privacy,
            '<a class="nav-item is-active" href="/privacy/" aria-current="page">',
        )

        dashboard = self.client.get(reverse("dashboard"))
        self.assertEqual(dashboard.status_code, 200)
        self.assertContains(dashboard, "数据与隐私")
        self.assertContains(dashboard, 'href="/privacy/"')
        self.assertContains(dashboard, "进入数据与隐私")
        self.assertContains(dashboard, "M7 留存与删除均已接入真实后端")
        self.assertContains(dashboard, "留存 · 删除")
        self.assertContains(dashboard, "90 天计时、提醒、影响说明、清理与注销")
        self.assertNotContains(dashboard, "M7 留存与删除仍为规划")
        self.assertNotContains(dashboard, "可在隔离演示中预览")

        account = self.client.get(reverse("account_settings"))
        self.assertEqual(account.status_code, 200)
        self.assertContains(account, 'href="/privacy/"')
        self.assertContains(account, "进入数据与隐私")
        self.assertContains(account, "自动留存、到期提醒、删除影响确认与账户注销")
        self.assertNotContains(account, reverse("demo_retention"))

    def test_real_entry_pages_describe_live_m7_without_planning_placeholders(self):
        from workspace.models import Resume, ResumeVersion

        self.client.force_login(self.user)
        resume = Resume.objects.create(user=self.user, title="真实入口原稿", original="")
        ResumeVersion.objects.create(record=resume, number=1, text="真实入口正文")
        resumes_page = self.client.get(reverse("resumes"))
        self.assertEqual(resumes_page.status_code, 200)
        self.assertContains(resumes_page, "留存与删除已接入真实 M7")
        self.assertContains(resumes_page, 'href="/privacy/"')
        self.assertContains(resumes_page, "前往数据与隐私")
        self.assertNotContains(resumes_page, "留存与删除仍为 M7 规划")

        demo_retention = self.client.get(reverse("demo_retention"))
        self.assertEqual(demo_retention.status_code, 200)
        self.assertContains(demo_retention, "真实账户的留存、到期清理、删除与隔离备份请在登录后的「数据与隐私」")
        self.assertNotContains(demo_retention, "尚未接入后端")

        self.client.post(reverse("demo_reset"))
        demo_account = self.client.get(reverse("demo_account"))
        self.assertEqual(demo_account.status_code, 200)
        self.assertContains(demo_account, "真实账户的留存、删除与注销请在登录后的「数据与隐私」")
        self.assertNotContains(demo_account, "真实 M7 账户删除与备份清除尚未接入")

    def test_erased_resume_placeholders_are_excluded_from_summary_and_account_counts(self):
        from workspace.models import Resume, ResumeVersion

        self.client.force_login(self.user)
        if not hasattr(Resume, "erased"):
            self.skipTest("M7 backend fields are only present in the integrated backend copy")
        erased = Resume.objects.create(
            user=self.user, title="已清除原稿占位", original="", erased=True
        )
        ResumeVersion.objects.create(record=erased, number=1, text="已清除的原稿正文")
        kept = Resume.objects.create(user=self.user, title="仍保留的原稿", original="")
        ResumeVersion.objects.create(record=kept, number=1, text="仍保留的原稿正文")

        dashboard = self.client.get(reverse("dashboard"))
        self.assertEqual(dashboard.status_code, 200)
        self.assertContains(dashboard, "仍保留的原稿")
        self.assertNotContains(dashboard, "已清除原稿占位")
        self.assertNotContains(dashboard, "已清除的原稿正文")

        account = self.client.get(reverse("account_settings"))
        self.assertEqual(account.status_code, 200)
        self.assertContains(account, "共 1 个版本")
        self.assertNotContains(account, "共 2 个版本")

    def test_demo_shell_remains_separate_and_has_no_privacy_entry(self):
        self.client.post(reverse("demo_reset"))
        demo = self.client.get(reverse("demo_dashboard"))
        self.assertEqual(demo.status_code, 200)
        self.assertContains(demo, 'class="shell-demo"')
        self.assertNotContains(demo, "真实账户 · 仅本人可见")
        self.assertNotContains(demo, "数据与隐私")

    def test_privacy_script_is_local_and_uses_contract_plus_csrf(self):
        script = (Path(settings.BASE_DIR) / "static" / "privacy.js").read_text(encoding="utf-8")
        self.assertIn('API_BASE = root.getAttribute("data-api-base")', script)
        self.assertIn("/renew/", script)
        self.assertIn("/impact/", script)
        self.assertIn("/delete/", script)
        self.assertIn('/status/', script)
        self.assertIn('account/close/', script)
        self.assertIn('"X-CSRFToken"', script)
        self.assertIn('credentials: "same-origin"', script)
        self.assertIn('cache: "no-store"', script)
        # Server strings are rendered through text nodes only.
        self.assertNotIn("innerHTML", script)
        self.assertNotIn("insertAdjacentHTML", script)
        self.assertNotIn("document.write", script)
        # No demo adapter or synthetic fixtures live in production code.
        self.assertNotIn("localStorage", script)
        self.assertNotIn("sessionStorage", script)
        self.assertNotIn("demo_retention", script)
        self.assertNotIn("林舟", script)
