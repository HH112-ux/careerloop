"""M4 matching, authorization, validation, invalidation and follow-up tests."""
import html
import json
import re
import secrets
import threading
from copy import deepcopy
from dataclasses import replace
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from html.parser import HTMLParser
from unittest.mock import Mock, patch

from cryptography.fernet import Fernet
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import DatabaseError
from django.http import Http404
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from facts.models import Fact, FactVersion
from facts.services import append_version, change_fact, get_selected_facts
from workspace.discovery.jobs import CACHE
from workspace.discovery.refresh import refresh
from workspace.discovery.source import PURPOSES, SOURCES, Policy
from workspace.models import Job, ModelConfig, Resume, SearchIntent, SourceGate, SourceRun

from .analysis import (
    InvalidAnalysis,
    build_messages,
    build_model_payload,
    contains_private_output,
    sanitize_for_model,
    sanitize_label,
    validate_analysis,
)
from .consent import (
    AuthorizationChanged,
    ConsentRequired,
    ModelUnavailable,
    active_config,
    consent_scope,
    revoke_consents,
)
from .inputs import Binding, MatchInputs, Selection, read_inputs
from .models import (
    FollowUpAnswer,
    FollowUpQuestion,
    MatchConsent,
    MatchEvidence,
    MatchItem,
    MatchRun,
)
from .providers import OpenAICompatibleProvider, ProviderError
from .samples import (
    FEED,
    J1,
    JD,
    MANUAL,
    RESUME,
    SUPPLEMENT,
    example,
    fact_sample,
)
from .services import (
    MatchUnavailable,
    QuestionError,
    answer_question,
    confirm_answer,
    correct_item,
    get_run,
    open_selection,
    retry_run,
    revoke_consents as revoke_service_consents,
    select_answer,
    skip_all_questions,
    skip_question,
    start_run,
)


def jd_item(fact_id, *, conclusion="evidenced", resume_quote=RESUME, relation="supports"):
    evidence = []
    if conclusion != "insufficient":
        evidence = [{
            "fact_version_id": fact_id,
            "relation": relation,
            "resume_quote": resume_quote if conclusion == "evidenced" else None,
            "explanation": "已确认事实与该项要求相关",
        }]
    return {
        "kind": "hard",
        "requirement": "具备 SQL 能力",
        "jd_quote": "要求 SQL、每周至少四天",
        "conclusion": conclusion,
        "reason": "依据已确认事实与简历核对",
        "evidence": evidence,
    }


def base_analysis(fact_id):
    return {
        "items": [
            jd_item(fact_id),
            {
                "kind": "hard",
                "requirement": "每周至少四天到岗",
                "jd_quote": "每周至少四天",
                "conclusion": "insufficient",
                "reason": "已确认事实没有出勤天数",
                "evidence": [],
            },
            {
                "kind": "bonus",
                "requirement": "Python 加分",
                "jd_quote": "Python 加分",
                "conclusion": "insufficient",
                "reason": "未提供 Python 使用经历",
                "evidence": [],
            },
            {
                "kind": "inferred",
                "requirement": "数据敏感度",
                "jd_quote": "要求 SQL",
                "conclusion": "insufficient",
                "reason": "由 SQL 要求推测，但无直接事实",
                "evidence": [],
            },
        ],
        "questions": [
            {"requirement_index": 1, "question": "你每周最多可以到岗几天？", "why": "JD 有最低出勤天数要求。"},
            {"requirement_index": 2, "question": "你是否使用过 Python？", "why": "Python 是加分项，现有事实未提及。"},
            {"requirement_index": 3, "question": "你是否做过数据核对或分析？", "why": "该推断需要经历证据核对。"},
        ],
        "risks": ["仍有未回答的岗位条件。"],
        "next_steps": ["先确认或跳过追问，再决定是否继续改写审阅。"],
    }


def analysis_json(fact_id):
    return json.dumps(base_analysis(fact_id), ensure_ascii=False)


class FakeProvider:
    name = "fake"

    def __init__(self, response=None, *, error=None, hook=None):
        self.response = response if response is not None else analysis_json(1)
        self.error = error
        self.hook = hook
        self.calls = []

    def complete(self, messages, *, before_request):
        self.calls.append(messages)
        before_request()
        if self.hook:
            self.hook(before_request)
        if self.error:
            raise self.error
        return self.response

    @property
    def payloads(self):
        return [json.loads(call[1]["content"]) for call in self.calls]


class PayloadAndValidationTests(SimpleTestCase):
    def setUp(self):
        self.inputs = example(J1)

    def valid_data(self):
        return base_analysis(self.inputs.facts[0]["fact_version_id"])

    def assertInvalid(self, content, code=None):
        with self.assertRaises(InvalidAnalysis) as caught:
            validate_analysis(content, self.inputs)
        if code:
            self.assertEqual(caught.exception.code, code)
        return caught.exception

    def test_payload_is_minimized_and_contact_lines_are_removed(self):
        job = dict(
            self.inputs.job,
            title="数据分析实习生 hr@example.test",
            company="虚构星河 https://private.invalid",
            text=(
                "联系 hr@example.test\n"
                "要求 SQL、每周至少四天；Python 加分。\n"
                "负责微信公众号运营与手机端开发。"
            ),
            link="https://private.invalid/job/7",
            source="fixture",
            source_id="7",
            source_time="2026-12-29T00:00:00",
            verified_at=timezone.now(),
        )
        resume = (
            "电话：13800000000\n"
            "负责手机端开发。\n"
            "使用 SQL 完成校园社团活动数据统计。"
        )
        fact = fact_sample(J1)
        facts = (
            fact | {"fact_version_id": 31, "text": RESUME},
            fact | {"fact_version_id": 32, "text": "邮箱 private@example.test"},
        )
        inputs = replace(self.inputs, job=job, resume_text=resume, facts=facts)
        payload = build_model_payload(inputs)
        self.assertEqual(set(payload), {"job", "resume_text", "facts"})
        self.assertEqual(set(payload["job"]), {"title", "company", "text"})
        self.assertEqual(
            set(payload["facts"][0]),
            {"fact_version_id", "category", "text"},
        )
        self.assertEqual(payload["job"]["title"], "数据分析实习生")
        self.assertEqual(payload["job"]["company"], "虚构星河")
        self.assertIn("负责微信公众号运营与手机端开发。", payload["job"]["text"])
        self.assertIn("负责手机端开发。", payload["resume_text"])
        encoded = json.dumps(payload, ensure_ascii=False)
        for forbidden in (
            "hr@example.test",
            "private@example.test",
            "13800000000",
            "https://private.invalid",
            "fixture",
            "source_id",
            "verified_at",
            "resume_version_id",
            "fact_id",
            "confirmed_at",
            "line",
        ):
            self.assertNotIn(forbidden, encoded)
        self.assertEqual([item["fact_version_id"] for item in payload["facts"]], [31])
        messages = build_messages(payload)
        self.assertEqual(json.loads(messages[1]["content"]), payload)
        self.assertEqual(sanitize_for_model("邮箱 a@b.test\n正文"), "正文")

    def test_bare_domains_social_accounts_and_short_qq_are_filtered(self):
        technical = (
            "要求 SQL、Python 3.12、Node.js、Vue.js、ASP.NET Core 与 C++。\n"
            "熟悉 GitHub Actions、GitLab CI、Gitee 与 SQL: SELECT 查询。\n"
            "了解 java.io、System.IO 与 .NET 运行时。\n"
            "时间为 12:30 至 18:45，比例 1.5%，版本 v1.2.3 或 2026.12.30。"
        )
        contacts = (
            "GitHub: alice-dev\n"
            "GitHub: @at-alice\n"
            "GitLab：alice_dev\n"
            "Gitee ID: alice-dev\n"
            "GitHub 账号 alice-dev\n"
            "主页 github.com/alice-dev\n"
            "作品集 alice-dev.github.io/portfolio\n"
            "linkedin.com/in/alice-dev\n"
            "QQ 123456\n"
            "QQ号：98765\n"
            "微信号：alice_wx\n"
            "ID: acct-123\n"
        )
        inputs = replace(
            self.inputs,
            job=dict(self.inputs.job, text=contacts + technical),
            resume_text=technical + "\n" + contacts,
        )
        payload = build_model_payload(inputs)
        self.assertEqual(payload["job"]["text"], technical)
        self.assertEqual(payload["resume_text"], technical)
        encoded = json.dumps(payload, ensure_ascii=False)
        for forbidden in (
            "GitHub: alice-dev",
            "GitHub: @at-alice",
            "GitLab：alice_dev",
            "Gitee ID: alice-dev",
            "GitHub 账号 alice-dev",
            "github.com/alice-dev",
            "alice-dev.github.io",
            "linkedin.com/in/alice-dev",
            "QQ 123456",
            "QQ号：98765",
            "微信号：alice_wx",
            "ID: acct-123",
        ):
            self.assertNotIn(forbidden, encoded)
        self.assertEqual(json.loads(build_messages(payload)[1]["content"]), payload)
        self.assertEqual(
            sanitize_label("ASP.NET 后端开发 · Python 3.12 · Node.js"),
            "ASP.NET 后端开发 · Python 3.12 · Node.js",
        )
        self.assertEqual(
            sanitize_label("后端开发 github.com/alice-dev"),
            "后端开发",
        )

    def test_private_contact_rules_are_rejected_in_generated_output(self):
        for value in (
            "详见 github.com/alice-dev",
            "作品集 alice-dev.github.io/portfolio",
            "GitHub: alice-dev",
            "GitHub: @at-alice",
            "QQ 123456",
            "微信号：alice_wx",
            "ID: acct-123",
        ):
            with self.subTest(value=value):
                data = self.valid_data()
                data["items"][0]["reason"] = value
                self.assertInvalid(json.dumps(data, ensure_ascii=False), "private_output")
        data = self.valid_data()
        data["risks"] = ["如有补充请联系 QQ号：98765"]
        self.assertInvalid(json.dumps(data, ensure_ascii=False), "private_output")

    def test_outbound_labels_domains_phones_and_qq_variants_are_filtered(self):
        dropped = (
            "https://alice.example/work",
            "www.alice.example/work",
            "主页 example.com",
            "主页 example.cn",
            "主页 example.net",
            "主页 example.org",
            "主页 example.io",
            "主页 example.dev",
            "主页 example.me",
            "主页 example.top",
            "主页 example.xyz",
            "主页 example.app",
            "主页 example.co",
            "主页 example.edu",
            "主页 example.gov",
            "GitHub: alice-dev",
            "GitHub：@at-alice",
            "GitHub 账号 alice-dev",
            "GitLab：alice_dev",
            "Gitee ID: alice-dev",
            "github.com/alice-dev",
            "alice-dev.github.io/portfolio",
            "linkedin.com/in/alice-dev",
            "QQ 123456",
            "QQ号：98765",
            "QQ群号：123456",
            "QQ群号: 123456",
            "QQ群：123456",
            "QQ 群号 123456",
            "QQ ID: alice",
            "QQ123456",
            "QQ群号：",
            "微信号：alice_wx",
            "微信号 alice_wx",
            "微信号alice_wx",
            "WeChat ID: alice",
            "WeChat username: alice",
            "微信: alice",
            "vx：alice",
            "wxid_abc123",
            "电话：1234567",
            "电话：",
            "13800000000",
            "138 0000 0000",
            "138-0000-0000",
            "手机 13912345678",
            "Telephone: +1 (415) 555-2671",
            "+44 20 7946 0958",
            "010-12345678",
            "(010) 12345678",
            "400-123-4567",
            "电话：+86 138 0000 0000",
            "GitHub username: alice",
            "GitHub username alice",
            "GitLab username: alice",
            "GitLab Username: alice",
            "Gitee username: alice",
            "GitHub用户名：张三",
            "GitHub用户名alice",
            "GitHub username:",
            "username: alice",
            "账号：alice",
            "邮箱：alice",
            "邮箱：",
            "ID: acct-123",
        )
        for value in dropped:
            with self.subTest(value=value):
                self.assertEqual(sanitize_for_model(value), "")

        kept = (
            "要求 SQL 查询、数据建模。",
            "熟悉 Node.js、Vue.js、React.js 开发。",
            "熟悉 ASP.NET Core、VB.NET 与 C#/.NET。",
            "了解 java.io、System.IO 与 C++。",
            "Python 3.12、Django 5.2.20、v1.2.3。",
            "比例 1.5% 与 0.25%。",
            "工作时间 12:30 至 18:45。",
            "发布日期 2026.12.30 与 2026-12-30。",
            "熟悉 GitHub Actions、GitLab CI、Gitee 仓库管理。",
            "服务地址 192.168.1.1，端口 8080。",
            "面试时间 2026-12-30 12:30。",
            "面试时间 2026-12-30 12:30:45。",
            "构建版本 v1.2.3.4.5.6.7.8.9。",
            "构建版本 2026.12.30.12345。",
            "使用 Dockerfile.dev 构建镜像。",
            "Requirement ID: 7",
            "ID: 7",
            "Student ID: 2024001",
            "需求 ID：7",
            "项目编号 123456，开始于 2026 年。",
            "负责微信公众号运营与手机端开发。",
            "负责电话销售与电话会议。",
            "mobile development and email protocol",
            "alice.dev",
            "config.dev",
            "GitHub",
            "微信",
            "熟悉 GitHub 账号管理。",
            "负责拨打电话邀约客户。",
            "C++17 与 Java 17",
        )
        for value in kept:
            with self.subTest(value=value):
                self.assertEqual(sanitize_for_model(value), value)

        job_text = "\n".join((
            "GitHub username: alice",
            "GitLab username: alice",
            "QQ群号：123456",
            "要求 SQL、每周至少四天；Python 加分。",
            "面试时间 2026-12-30 12:30。",
            "面试时间 2026-12-30 12:30:45。",
            "构建版本 v1.2.3.4.5.6.7.8.9。",
            "构建版本 2026.12.30.12345。",
            "使用 Dockerfile.dev 构建镜像。",
            "Requirement ID: 7",
            "主页 example.com；要求 SQL 查询。",
        ))
        fact = fact_sample(J1)
        inputs = replace(
            self.inputs,
            job=dict(
                self.inputs.job,
                title="数据分析实习生 GitHub username: alice",
                company="虚构星河 QQ群号：123456",
                text=job_text,
            ),
            resume_text="\n".join((
                "GitHub username: alice",
                "面试时间 2026-12-30 12:30:45。",
                RESUME,
            )),
            facts=(
                fact | {
                    "fact_version_id": 31,
                    "text": "Requirement ID: 7\n使用 Dockerfile.dev 构建镜像。",
                },
                fact | {"fact_version_id": 32, "text": "QQ群号：123456"},
            ),
        )
        payload = build_model_payload(inputs)
        encoded = json.dumps(payload, ensure_ascii=False)
        self.assertEqual(payload["job"]["title"], "数据分析实习生")
        self.assertEqual(payload["job"]["company"], "虚构星河")
        for private in (
            "GitHub username: alice",
            "GitLab username: alice",
            "QQ群号：123456",
            "example.com",
        ):
            self.assertNotIn(private, encoded)
        for technical in (
            "要求 SQL、每周至少四天；Python 加分。",
            "面试时间 2026-12-30 12:30。",
            "面试时间 2026-12-30 12:30:45。",
            "构建版本 v1.2.3.4.5.6.7.8.9。",
            "构建版本 2026.12.30.12345。",
            "使用 Dockerfile.dev 构建镜像。",
            "Requirement ID: 7",
        ):
            self.assertIn(technical, payload["job"]["text"])
        self.assertIn("要求 SQL 查询。", payload["job"]["text"])
        self.assertIn("面试时间 2026-12-30 12:30:45。", payload["resume_text"])
        self.assertEqual([item["fact_version_id"] for item in payload["facts"]], [31])
        self.assertIn("Requirement ID: 7", payload["facts"][0]["text"])
        self.assertIn("Dockerfile.dev", payload["facts"][0]["text"])

    def test_strict_output_rejects_contact_labels_even_with_allowed_input_values(self):
        bad_reasons = (
            "请拨打电话：联系招聘方",
            "请联系电话：2026",
            "邮箱：",
            "GitHub username: alice",
            "GitLab username: alice",
            "QQ群号：123456",
            "请拨打电话联系招聘方",
            "请联系电话 2026",
            "邮箱",
            "联系邮箱",
            "提供邮箱",
            "通过邮箱联系",
            "电话：",
            "手机：",
            "联系电话",
            "Phone:",
            "phone number",
            "微信号：",
            "加微信",
            "WeChat username: alice",
            "WeChat ID:",
            "QQ ID: alice",
            "QQ群号：",
            "QQ 123456",
            "QQ: 2026",
            "username: alice",
            "用户名：alice",
            "账号：alice",
            "详见 github.com/alice-dev",
            "13800000000",
            "ID: acct-123",
            "博客：alice.dev/portfolio",
        )
        values_inputs = replace(
            self.inputs,
            job=dict(
                self.inputs.job,
                text=(
                    "要求 SQL、每周至少四天；Python 加分。\n"
                    "GitHub username: alice\n"
                    "QQ群号：123456\n"
                    "项目编号 123456，开始于 2026 年。"
                ),
            ),
        )
        payload = build_model_payload(values_inputs)
        self.assertIn("123456", payload["job"]["text"])
        self.assertIn("2026", payload["job"]["text"])
        for value in bad_reasons:
            with self.subTest(value=value):
                data = self.valid_data()
                data["items"][0]["reason"] = value
                with self.assertRaises(InvalidAnalysis) as caught:
                    validate_analysis(json.dumps(data, ensure_ascii=False), values_inputs)
                self.assertEqual(caught.exception.code, "private_output")

        data = self.valid_data()
        data["items"][0]["reason"] = "项目编号 123456，开始于 2026 年。"
        accepted = validate_analysis(json.dumps(data, ensure_ascii=False), values_inputs)
        self.assertIn("123456", accepted["items"][0]["reason"])

        for field in (
            "requirement", "reason", "explanation", "question", "why", "risks", "next_steps",
        ):
            data = self.valid_data()
            if field == "requirement":
                data["items"][0]["requirement"] = "GitHub username: alice"
            elif field == "reason":
                data["items"][0]["reason"] = "请拨打电话：联系招聘方"
            elif field == "explanation":
                data["items"][0]["evidence"][0]["explanation"] = "邮箱："
            elif field == "question":
                data["questions"][0]["question"] = "QQ群号：123456"
            elif field == "why":
                data["questions"][0]["why"] = "WeChat ID: alice"
            elif field == "risks":
                data["risks"] = ["邮箱："]
            else:
                data["next_steps"] = ["QQ群号：123456"]
            with self.subTest(field=field):
                with self.assertRaises(InvalidAnalysis) as caught:
                    validate_analysis(json.dumps(data, ensure_ascii=False), self.inputs)
                self.assertEqual(caught.exception.code, "private_output")

        quote_inputs = replace(
            self.inputs,
            job=dict(
                self.inputs.job,
                text="要求 SQL、每周至少四天；Python 加分。邮箱：",
            ),
        )
        data = self.valid_data()
        data["items"][0]["jd_quote"] = "要求 SQL、每周至少四天；Python 加分。邮箱："
        with self.assertRaises(InvalidAnalysis) as caught:
            validate_analysis(json.dumps(data, ensure_ascii=False), quote_inputs)
        self.assertEqual(caught.exception.code, "private_output")

    def test_technical_dates_versions_tools_and_business_ids_pass_output_validation(self):
        technical_job = (
            "要求 SQL、每周至少四天；Python 加分。\n"
            "面试时间 2026-12-30 12:30。\n"
            "面试时间 2026-12-30 12:30:45。\n"
            "构建版本 v1.2.3.4.5.6.7.8.9。\n"
            "构建版本 2026.12.30.12345。\n"
            "使用 Dockerfile.dev 构建镜像。\n"
            "Requirement ID: 7\n"
            "熟悉 Node.js、ASP.NET Core、VB.NET、java.io、System.IO、"
            "GitHub Actions、GitLab CI 与 Gitee。\n"
            "服务地址 192.168.1.1，端口 8080；比例 1.5% 与 0.25%；"
            "Python 3.12、Django 5.2.20。\n"
            "负责微信公众号运营与手机端开发；负责电话销售与电话会议；"
            "mobile development 与 email protocol。"
        )
        inputs = replace(self.inputs, job=dict(self.inputs.job, text=technical_job))
        payload = build_model_payload(inputs)
        self.assertEqual(payload["job"]["text"], technical_job)
        for value in technical_job.splitlines():
            self.assertFalse(contains_private_output(value))
        data = self.valid_data()
        for subject in (
            "使用 Dockerfile.dev 构建镜像", "Node.js", "ASP.NET Core", "VB.NET", "java.io",
            "System.IO", "GitHub Actions", "GitLab CI", "Gitee", "微信公众号运营与手机端开发", "电话销售与电话会议",
        ):
            data["questions"].append({
                "requirement_index": len(data["items"]), "question": f"能否说明你在{subject}方面的实践？",
                "why": "尚需核对本人承担的工作。",
            })
            data["items"].append({
                "kind": "hard", "requirement": subject, "jd_quote": subject,
                "conclusion": "insufficient", "reason": "已确认材料未说明该项经历。", "evidence": [],
            })
        data["items"][0]["reason"] = (
            "面试时间 2026-12-30 12:30:45；构建版本 v1.2.3.4.5.6.7.8.9；"
            "使用 Dockerfile.dev；Requirement ID: 7；兼容 Node.js、ASP.NET Core、"
            "VB.NET、java.io、System.IO、GitHub Actions、GitLab CI；"
            "参考 Python 3.12、1.5%、192.168.1.1 与 12:30。"
        )
        accepted = validate_analysis(json.dumps(data, ensure_ascii=False), inputs)
        self.assertIn("Dockerfile.dev", accepted["items"][0]["reason"])
        self.assertIn("2026-12-30 12:30:45", accepted["items"][0]["reason"])

    def test_technical_terms_are_not_treated_as_private_output(self):
        technical = (
            "要求 SQL、Python 3.12、Node.js、ASP.NET Core、java.io、GitHub Actions、GitLab CI。\n"
            "时间为 12:30，比例 1.5%，版本 v1.2.3。"
        )
        inputs = replace(
            self.inputs,
            job=dict(self.inputs.job, text=technical + "\n" + self.inputs.job["text"]),
        )
        data = self.valid_data()
        for subject in ("Python 3.12", "Node.js", "ASP.NET Core", "java.io", "GitHub Actions", "GitLab CI"):
            data["questions"].append({
                "requirement_index": len(data["items"]), "question": f"是否使用过 {subject}，具体做过什么？",
                "why": "尚需核对该项技术的使用经历。",
            })
            data["items"].append({
                "kind": "hard", "requirement": subject, "jd_quote": subject,
                "conclusion": "insufficient", "reason": "已确认材料未说明该项技能。", "evidence": [],
            })
        data["items"][0]["reason"] = (
            "对应 Python 3.12、Node.js、ASP.NET Core、java.io、GitHub Actions、"
            "GitLab CI 与 12:30、1.5%、v1.2.3。"
        )
        accepted = validate_analysis(json.dumps(data, ensure_ascii=False), inputs)
        self.assertIn("ASP.NET Core", accepted["items"][0]["reason"])

    def test_valid_response_and_supported_conclusions(self):
        validated = validate_analysis(json.dumps(self.valid_data(), ensure_ascii=False), self.inputs)
        self.assertEqual(len(validated["items"]), 4)
        self.assertEqual(validated["items"][0]["evidence"][0]["fact_version_id"],
                         self.inputs.facts[0]["fact_version_id"])
        self.assertEqual(len(validated["questions"]), 3)

        conflicting_inputs = replace(
            self.inputs,
            facts=(
                fact_sample(J1) | {"fact_version_id": 31, "text": RESUME},
                fact_sample(J1) | {"fact_version_id": 32, "text": "每周最多实习三天"},
                fact_sample(J1) | {"fact_version_id": 33, "text": "仅了解 Rust 概念，尚未说明是否写过代码"},
                fact_sample(J1) | {"fact_version_id": 34, "text": "可以每周到岗四天"},
            ),
        )
        data = {
            "items": [
                {
                    "kind": "hard",
                    "requirement": "SQL 能力",
                    "jd_quote": "要求 SQL",
                    "conclusion": "experience_not_expressed",
                    "reason": "已有事实支持但正文未写清",
                    "evidence": [{
                        "fact_version_id": 31,
                        "relation": "supports",
                        "resume_quote": None,
                        "explanation": "事实支持 SQL",
                    }],
                },
                {
                    "kind": "hard",
                    "requirement": "每周四天到岗",
                    "jd_quote": "每周至少四天",
                    "conclusion": "gap",
                    "reason": "事实显示每周最多三天",
                    "evidence": [{
                        "fact_version_id": 32,
                        "relation": "contradicts",
                        "resume_quote": None,
                        "explanation": "每周最多三天与四天要求直接不符",
                    }],
                },
                {
                    "kind": "hard",
                    "requirement": "出勤材料一致性",
                    "jd_quote": "每周至少四天",
                    "conclusion": "conflict_review",
                    "reason": "两条事实对可到岗天数说法不一致",
                    "evidence": [
                        {
                            "fact_version_id": 32,
                            "relation": "conflicts",
                            "resume_quote": None,
                            "explanation": "一条事实说最多三天",
                        },
                        {
                            "fact_version_id": 34,
                            "relation": "conflicts",
                            "resume_quote": None,
                            "explanation": "另一条事实说可以四天",
                        },
                    ],
                },
                {
                    "kind": "bonus",
                    "requirement": "Python",
                    "jd_quote": "Python 加分",
                    "conclusion": "insufficient",
                    "reason": "无 Python 证据",
                    "evidence": [],
                },
            ],
            "questions": [
                {"requirement_index": 3, "question": "是否写过 Python 代码？", "why": "加分项尚无事实。"}
            ],
            "risks": [],
            "next_steps": ["核对矛盾事实。"],
        }
        accepted = validate_analysis(json.dumps(data, ensure_ascii=False), conflicting_inputs)
        self.assertEqual([item["conclusion"] for item in accepted["items"]],
                         ["experience_not_expressed", "gap", "conflict_review", "insufficient"])

    def test_invalid_json_schema_and_quotes_are_rejected(self):
        self.assertInvalid('```json\n{}\n```', "invalid_json")
        self.assertInvalid("not json", "invalid_json")
        self.assertInvalid('{"items":[],"items":[]}', "invalid_json")
        data = self.valid_data()
        data["extra"] = True
        self.assertInvalid(json.dumps(data, ensure_ascii=False), "invalid_schema")

        data = self.valid_data()
        data["items"][0]["jd_quote"] = "要求 SQL、每周至少五天"
        self.assertInvalid(json.dumps(data, ensure_ascii=False), "invalid_quote")

        data = self.valid_data()
        data["items"][0]["evidence"][0]["resume_quote"] = "使用 SQL 获得满分"
        self.assertInvalid(json.dumps(data, ensure_ascii=False), "invalid_quote")

        data = self.valid_data()
        data["items"][0]["kind"] = "unknown"
        self.assertInvalid(json.dumps(data, ensure_ascii=False), "invalid_enum")

    def test_citations_must_be_selected_confirmed_and_consistent(self):
        data = self.valid_data()
        data["items"][0]["evidence"][0]["fact_version_id"] = 999
        self.assertInvalid(json.dumps(data, ensure_ascii=False), "invalid_fact_reference")

        data = self.valid_data()
        data["items"][0]["evidence"] = []
        self.assertInvalid(json.dumps(data, ensure_ascii=False), "ungrounded_claim")

        data = self.valid_data()
        data["items"][1]["evidence"] = deepcopy(data["items"][0]["evidence"])
        self.assertInvalid(json.dumps(data, ensure_ascii=False), "ungrounded_claim")

        data = self.valid_data()
        data["items"][0]["evidence"][0]["resume_quote"] = None
        self.assertInvalid(json.dumps(data, ensure_ascii=False), "evidence_mismatch")

        data = self.valid_data()
        data["items"][0]["conclusion"] = "gap"
        self.assertInvalid(json.dumps(data, ensure_ascii=False), "evidence_mismatch")

        data = self.valid_data()
        data["items"][0]["conclusion"] = "conflict_review"
        self.assertInvalid(json.dumps(data, ensure_ascii=False), "evidence_mismatch")

        data = self.valid_data()
        data["items"][0]["evidence"][0]["relation"] = "contradicts"
        data["items"][0]["conclusion"] = "experience_not_expressed"
        self.assertInvalid(json.dumps(data, ensure_ascii=False), "evidence_mismatch")

    def test_invented_metrics_and_missing_followup_question_are_rejected(self):
        data = self.valid_data()
        data["items"][0]["reason"] = "使用 SQL 使统计效率提升 90%"
        self.assertInvalid(json.dumps(data, ensure_ascii=False), "invented_metric")

        data = self.valid_data()
        data["items"][0]["reason"] = "使用 SQL 使统计效率提升九成"
        self.assertInvalid(json.dumps(data, ensure_ascii=False), "invented_metric")

        data = self.valid_data()
        data["items"][0]["reason"] = "每周需要到岗 4 天"
        self.assertInvalid(json.dumps(data, ensure_ascii=False), "invented_metric")

        data = self.valid_data()
        self.assertInvalid(
            json.dumps(data, ensure_ascii=False).replace(
                '"requirement_index": 1', '"requirement_index": 0'
            ),
            "missing_question",
        )

    def test_mixed_supporting_and_conflicting_evidence_is_rejected(self):
        fact_a = fact_sample(J1) | {"fact_version_id": 31, "text": RESUME}
        fact_b = fact_sample(J1) | {"fact_version_id": 32, "text": "每周最多实习三天"}
        inputs = replace(self.inputs, facts=(fact_a, fact_b))
        data = base_analysis(31)
        data["items"][0]["evidence"].append({
            "fact_version_id": 32,
            "relation": "contradicts",
            "resume_quote": RESUME,
            "explanation": "出勤条件存在冲突",
        })
        with self.assertRaises(InvalidAnalysis) as caught:
            validate_analysis(json.dumps(data, ensure_ascii=False), inputs)
        self.assertEqual(caught.exception.code, "evidence_mismatch")


class MatchCase(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.owner = user_model.objects.create_user("owner")
        self.other = user_model.objects.create_user("other")
        self.client.force_login(self.owner)

        self.source_resume = Resume.objects.create(user=self.owner, title="来源简历")
        self.source = self.source_resume.versions.create(number=1, text=RESUME)
        self.target_resume = Resume.objects.create(user=self.owner, title="目标简历")
        self.target = self.target_resume.versions.create(number=1, text=RESUME)
        self.fact = Fact.objects.create(source=self.source, origin="local", line=1)
        self.fact_version = append_version(self.fact, "skill", RESUME)
        change_fact(self.owner, self.fact.pk, self.fact_version.pk, "confirm", {})
        self.fact_version = self.fact.versions.first()

        self.manual_job = Job.objects.create(user=self.owner)
        self.manual_version = self.manual_job.versions.create(
            number=1,
            **MANUAL,
        )
        change_fact(
            self.owner,
            self.fact.pk,
            self.fact_version.pk,
            "select",
            {"resume": self.target.pk, "jd": self.manual_version.pk},
        )

        self.search = Mock(return_value=[self.feed_row()])
        self.policy = Policy(PURPOSES, date.max, self.search)
        self.sources_patch = patch.dict(SOURCES, {"fixture": self.policy}, clear=True)
        self.sources_patch.start()
        self.addCleanup(self.sources_patch.stop)
        self.intent = SearchIntent.objects.create(
            user=self.owner,
            description="data",
            conditions={"topic": "data"},
        )
        self.source_run = SourceRun.objects.create(intent=self.intent, source="fixture")
        refresh(self.source_run.pk)
        self.feed_job = self.source_run.matches.get()
        self.feed_version = self.feed_job.versions.get()
        change_fact(
            self.owner,
            self.fact.pk,
            self.fact_version.pk,
            "select",
            {"resume": self.target.pk, "jd": self.feed_version.pk},
        )
        self.intent.selected = self.feed_version
        self.intent.save(update_fields=["selected"])

        self.config = ModelConfig.objects.create(
            user=self.owner,
            base_url="https://model.invalid/v1",
            model="synthetic-match",
            enabled=True,
        )
        self.selection = Selection(
            self.manual_job.pk,
            self.manual_version.pk,
            self.target.pk,
            frozenset({self.fact_version.pk}),
        )
        self.feed_selection = Selection(
            self.feed_job.pk,
            self.feed_version.pk,
            self.target.pk,
            frozenset({self.fact_version.pk}),
        )

    @staticmethod
    def feed_row(text=JD, key="7", title="合成分析岗", company="合成企业"):
        return {
            "external_id": key,
            "expires_at": None,
            "version": {
                "title": title,
                "company": company,
                "text": text,
                "link": "https://jobs.invalid/7",
                "metadata": {"channel": "synthetic"},
            },
        }

    def start(
        self,
        *,
        selection=None,
        consent=True,
        provider=None,
        expected_scope=None,
        token="",
    ):
        provider = provider or FakeProvider(analysis_json(self.fact_version.pk))
        run = start_run(
            self.owner,
            selection or self.selection,
            consent=consent,
            expected_scope=expected_scope,
            request_token=token,
            provider_factory=lambda config: provider,
        )
        return run, provider

    def post_start(self, selection, *, consent=True, provider=None, token="", extra=None):
        inputs = read_inputs(self.owner, selection)
        data = {
            "action": "run",
            "job_id": str(selection.job_id),
            "jd_version_id": str(selection.jd_version_id),
            "resume_version_id": str(selection.resume_version_id),
            "fact_count": str(len(selection.fact_version_ids)),
            "fact_version_ids": [str(value) for value in sorted(selection.fact_version_ids)],
            "scope": consent_scope(inputs, active_config(self.owner)),
            "request_token": token or secrets.token_hex(12),
        }
        if consent:
            data["consent"] = "on"
        if extra:
            data.update(extra)
        provider = provider or FakeProvider(analysis_json(self.fact_version.pk))
        with patch("matching.services.get_provider", return_value=provider):
            response = self.client.post(reverse("matching:index"), data)
        return response, provider

    def report(self, run):
        return self.client.get(reverse("matching:report", args=[run.pk]))

    def assertHidden(self, response, values):
        html = response.content.decode()
        for value in values:
            self.assertNotIn(value, html)


class PrivacyFilterRunTests(MatchCase):
    def test_preview_and_provider_payload_match_and_omit_labeled_contacts(self):
        self.manual_version.title = "数据分析实习生 GitHub username: alice"
        self.manual_version.company = "虚构星河 QQ群号：123456"
        self.manual_version.text = (
            "GitHub username: alice\n"
            "GitLab username: alice\n"
            "QQ群号：123456\n"
            "GitHub: alice-dev\n"
            "主页 github.com/alice-dev\n"
            "电话：13800000000\n"
            "邮箱：hr@example.test\n"
            "要求 SQL、每周至少四天；Python 加分。\n"
            "项目编号 123456，开始于 2026 年。\n"
            "面试时间 2026-12-30 12:30:45。\n"
            "构建版本 v1.2.3.4.5.6.7.8.9。\n"
            "使用 Dockerfile.dev 构建镜像。\n"
            "Requirement ID: 7"
        )
        self.manual_version.save()
        page = self.client.get(
            reverse("matching:index"),
            {
                "job_id": self.manual_job.pk,
                "jd_version_id": self.manual_version.pk,
                "resume_version_id": self.target.pk,
            },
        )
        self.assertEqual(page.status_code, 200)
        preview_match = re.search(
            r'<details class="payload-preview">.*?<pre>(.*?)</pre>',
            page.content.decode(),
            re.S,
        )
        self.assertIsNotNone(preview_match)
        preview = json.loads(html.unescape(preview_match.group(1)))
        encoded_preview = json.dumps(preview, ensure_ascii=False)
        for private in (
            "GitHub username: alice",
            "GitLab username: alice",
            "QQ群号：123456",
            "GitHub: alice-dev",
            "github.com/alice-dev",
            "13800000000",
            "hr@example.test",
        ):
            self.assertNotIn(private, encoded_preview)
        self.assertEqual(preview["job"]["title"], "数据分析实习生")
        self.assertEqual(preview["job"]["company"], "虚构星河")
        for technical in (
            "要求 SQL、每周至少四天；Python 加分。",
            "项目编号 123456，开始于 2026 年。",
            "面试时间 2026-12-30 12:30:45。",
            "构建版本 v1.2.3.4.5.6.7.8.9。",
            "使用 Dockerfile.dev 构建镜像。",
            "Requirement ID: 7",
        ):
            self.assertIn(technical, preview["job"]["text"])

        response, provider = self.post_start(self.selection)
        self.assertEqual(response.status_code, 302)
        run = MatchRun.objects.get()
        self.assertEqual(run.status, MatchRun.Status.SUCCEEDED)
        self.assertEqual(provider.payloads, [preview])
        encoded_sent = json.dumps(provider.payloads[0], ensure_ascii=False)
        self.assertNotIn("GitHub username: alice", encoded_sent)
        self.assertNotIn("QQ群号：123456", encoded_sent)
        self.assertNotIn("13800000000", encoded_sent)
        self.assertNotIn("hr@example.test", encoded_sent)

    def test_private_output_fails_without_items_or_polluting_valid_result(self):
        self.manual_version.text = (
            "要求 SQL、每周至少四天；Python 加分。\n"
            "GitHub username: alice\n"
            "QQ群号：123456\n"
            "项目编号 123456，开始于 2026 年。\n"
            "面试时间 2026-12-30 12:30:45。"
        )
        self.manual_version.save()
        good, _ = self.start()
        self.assertEqual(good.status, MatchRun.Status.SUCCEEDED)
        good_items = list(good.items.order_by("position").values_list("pk", "reason"))
        cases = (
            "请拨打电话：联系招聘方",
            "请联系电话：2026",
            "邮箱：",
            "GitHub username: alice",
            "GitLab username: alice",
            "QQ群号：123456",
            "请拨打电话联系招聘方",
            "手机：13800000000",
            "WeChat username: alice",
            "可见 github.com/alice-dev",
        )
        for reason in cases:
            with self.subTest(reason=reason):
                data = base_analysis(self.fact_version.pk)
                data["items"][0]["reason"] = reason
                provider = FakeProvider(json.dumps(data, ensure_ascii=False))
                failed = start_run(
                    self.owner,
                    self.selection,
                    consent=False,
                    provider_factory=lambda config, provider=provider: provider,
                )
                self.assertEqual(failed.status, MatchRun.Status.FAILED)
                self.assertEqual(failed.error_code, "private_output")
                self.assertFalse(failed.items.exists())
                self.assertFalse(MatchItem.objects.filter(run=failed).exists())
                self.assertEqual(len(provider.calls), 1)
                payload_text = provider.payloads[0]["job"]["text"]
                self.assertIn("123456", payload_text)
                self.assertIn("2026", payload_text)
                self.assertNotIn("GitHub username: alice", payload_text)
                self.assertNotIn("QQ群号：123456", payload_text)
                good.refresh_from_db()
                self.assertEqual(good.status, MatchRun.Status.SUCCEEDED)
                self.assertEqual(
                    list(good.items.order_by("position").values_list("pk", "reason")),
                    good_items,
                )


class _LoopbackHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        server = self.server
        with server.lock:
            server.requests.append({
                "path": self.path,
                "headers": {key.lower(): value for key, value in self.headers.items()},
                "body": body,
            })
            response = server.responses.pop(0)
        status, content_type, payload = response
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class _LoopbackServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []
        self.lock = threading.Lock()
        super().__init__(("127.0.0.1", 0), _LoopbackHandler)


class ModelProviderTests(MatchCase):
    def start_loopback(self, responses):
        server = _LoopbackServer(responses)
        thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    @staticmethod
    def json_response(status, content):
        payload = json.dumps({
            "choices": [{"message": {"content": content}}]
        }, ensure_ascii=False).encode("utf-8")
        return status, "application/json; charset=utf-8", payload

    def loopback_requests(self, server):
        with server.lock:
            return list(server.requests)

    @patch("matching.providers.model_connection")
    def test_openai_provider_request_auth_headers_and_response(self, connect):
        self.config.encrypted_key = Fernet(settings.MODEL_ENCRYPTION_KEY).encrypt(
            b"synthetic-key"
        ).decode()
        self.config.base_url = "http://localhost:11434/v1"
        self.config.save()
        conn = connect.return_value.__enter__.return_value
        response = conn.getresponse.return_value
        response.status = 200
        response.read.return_value = json.dumps({
            "choices": [{"message": {"content": analysis_json(self.fact_version.pk)}}]
        }).encode()

        run = start_run(self.owner, self.selection, consent=True)
        self.assertEqual(run.status, MatchRun.Status.SUCCEEDED)
        args = conn.request.call_args.args
        self.assertEqual(args[0], "POST")
        self.assertEqual(args[1], "/v1/chat/completions")
        self.assertIsInstance(args[2], bytes)
        self.assertEqual(args[3]["Content-Type"], "application/json; charset=utf-8")
        body = json.loads(args[2].decode("utf-8"))
        self.assertEqual(body["model"], "synthetic-match")
        self.assertEqual(body["reasoning_effort"], "none")
        self.assertEqual(args[3]["Authorization"], "Bearer synthetic-key")
        self.assertNotIn("synthetic-key", run.recipient)
        self.assertNotIn("synthetic-key", run.error_message)
        self.assertNotIn("synthetic-key", json.dumps(run.risks))

    def test_loopback_http_utf8_transport_and_response_parsing(self):
        server = self.start_loopback([
            self.json_response(200, analysis_json(self.fact_version.pk)),
        ])
        self.config.base_url = f"http://127.0.0.1:{server.server_address[1]}/v1"
        self.config.encrypted_key = Fernet(settings.MODEL_ENCRYPTION_KEY).encrypt(
            b"synthetic-utf8-key"
        ).decode()
        self.config.save(update_fields=["base_url", "encrypted_key"])
        self.manual_version.text = JD + "\n岗位亮点：🚀 数据驱动与中文协作 😀"
        self.manual_version.save(update_fields=["text"])
        self.target.text = RESUME + "\n补充工具：🧪 SQL 看板 📊"
        self.target.save(update_fields=["text"])
        expected_messages = build_messages(
            build_model_payload(read_inputs(self.owner, self.selection))
        )

        run = start_run(self.owner, self.selection, consent=True)

        self.assertEqual(run.status, MatchRun.Status.SUCCEEDED, run.error_message)
        self.assertEqual(run.provider, "openai-compatible")
        self.assertEqual(run.items.count(), 4)
        requests = self.loopback_requests(server)
        self.assertEqual(len(requests), 1)
        request = requests[0]
        self.assertEqual(request["path"], "/v1/chat/completions")
        self.assertEqual(
            request["headers"].get("content-type"),
            "application/json; charset=utf-8",
        )
        self.assertEqual(request["headers"].get("authorization"), "Bearer synthetic-utf8-key")
        self.assertEqual(int(request["headers"]["content-length"]), len(request["body"]))
        decoded = request["body"].decode("utf-8")
        self.assertEqual(decoded.encode("utf-8"), request["body"])
        sent = json.loads(decoded)
        self.assertEqual(sent, {
            "model": "synthetic-match",
            "messages": expected_messages,
            "max_tokens": 2400,
            "reasoning_effort": "none",
        })
        self.assertIn("🚀 数据驱动与中文协作 😀", sent["messages"][1]["content"])
        self.assertIn("🧪 SQL 看板 📊", sent["messages"][1]["content"])

    def test_loopback_http_failures_are_sanitized(self):
        responses = [
            (
                401,
                "application/json; charset=utf-8",
                b'{"error":"loopback-auth-secret"}',
            ),
            (
                503,
                "text/plain; charset=utf-8",
                b"loopback-upstream-secret",
            ),
            (
                200,
                "application/json; charset=utf-8",
                b"\xff\xfe",
            ),
            (
                200,
                "application/json; charset=utf-8",
                b'{"choices":"not-a-list"}',
            ),
        ]
        server = self.start_loopback(responses)
        self.config.base_url = f"http://127.0.0.1:{server.server_address[1]}/v1"
        self.config.save(update_fields=["base_url"])

        failed_auth = start_run(self.owner, self.selection, consent=True)
        failed_service = start_run(self.owner, self.selection, consent=False)
        failed_decode = start_run(self.owner, self.selection, consent=False)
        failed_envelope = start_run(self.owner, self.selection, consent=False)

        self.assertEqual(failed_auth.status, MatchRun.Status.FAILED)
        self.assertEqual(failed_auth.error_code, "auth_failed")
        self.assertNotIn("loopback-auth-secret", failed_auth.error_message)
        self.assertEqual(failed_service.status, MatchRun.Status.FAILED)
        self.assertEqual(failed_service.error_code, "provider_error")
        self.assertIn("HTTP 503", failed_service.error_message)
        self.assertNotIn("loopback-upstream-secret", failed_service.error_message)
        self.assertEqual(failed_decode.status, MatchRun.Status.FAILED)
        self.assertEqual(failed_decode.error_code, "invalid_response")
        self.assertNotIn("choices", failed_decode.error_message)
        self.assertEqual(failed_envelope.status, MatchRun.Status.FAILED)
        self.assertEqual(failed_envelope.error_code, "invalid_response")
        self.assertFalse(
            MatchItem.objects.filter(
                run__in=[failed_auth, failed_service, failed_decode, failed_envelope]
            ).exists()
        )
        requests = self.loopback_requests(server)
        self.assertEqual(len(requests), 4)
        for request in requests:
            self.assertEqual(
                request["headers"].get("content-type"),
                "application/json; charset=utf-8",
            )
            decoded = request["body"].decode("utf-8")
            self.assertIn("使用 SQL", json.loads(decoded)["messages"][1]["content"])

    @patch("matching.providers.model_connection")
    def test_auth_failure_invalid_envelope_and_network_failure_are_sanitized(self, connect):
        conn = connect.return_value.__enter__.return_value
        response = conn.getresponse.return_value
        self.config.encrypted_key = Fernet(settings.MODEL_ENCRYPTION_KEY).encrypt(
            b"secret-key-value"
        ).decode()
        self.config.save()

        response.status = 401
        response.read.return_value = b'{"error":"secret-key-value bad"}'
        failed_auth = start_run(self.owner, self.selection, consent=True)
        self.assertEqual(failed_auth.status, MatchRun.Status.FAILED)
        self.assertEqual(failed_auth.error_code, "auth_failed")
        self.assertNotIn("secret-key-value", failed_auth.error_message)
        self.assertNotIn("bad", failed_auth.error_message)

        response.status = 200
        response.read.return_value = b'{"not_choices": true}'
        failed_format = start_run(self.owner, self.selection, consent=False)
        self.assertEqual(failed_format.status, MatchRun.Status.FAILED)
        self.assertEqual(failed_format.error_code, "invalid_response")
        self.assertNotIn("not_choices", failed_format.error_message)

        response.read.return_value = json.dumps({
            "choices": [{"message": {"content": "{broken"}}]
        }).encode()
        failed_json = start_run(self.owner, self.selection, consent=False)
        self.assertEqual(failed_json.error_code, "invalid_json")
        self.assertFalse(failed_json.items.exists())

        connect.side_effect = TimeoutError("secret timeout detail")
        failed_network = start_run(self.owner, self.selection, consent=False)
        self.assertEqual(failed_network.error_code, "network_failed")
        self.assertNotIn("secret timeout", failed_network.error_message)

    @patch("matching.providers.model_connection")
    def test_provider_error_status_does_not_leak_body(self, connect):
        conn = connect.return_value.__enter__.return_value
        response = conn.getresponse.return_value
        response.status = 503
        response.read.return_value = b"upstream private details"
        run = start_run(self.owner, self.selection, consent=True)
        self.assertEqual(run.error_code, "provider_error")
        self.assertIn("HTTP 503", run.error_message)
        self.assertNotIn("upstream private", run.error_message)

    def test_provider_factory_seam_and_failure_override(self):
        fact_id = self.fact_version.pk

        class Replacement:
            name = "replacement"

            def complete(self, messages, *, before_request):
                before_request()
                return analysis_json(fact_id)

        provider = Replacement()
        with override_settings(MATCH_PROVIDER_FACTORY=lambda config: provider):
            run = start_run(self.owner, self.selection, consent=True)
        self.assertEqual(run.status, MatchRun.Status.SUCCEEDED)
        self.assertEqual(run.provider, "replacement")

    @patch("matching.providers.model_connection")
    def test_revocation_during_connection_prevents_request(self, connect):
        conn = connect.return_value.__enter__.return_value

        def revoke_after_connect():
            revoke_consents(self.owner)
            return conn

        connect.return_value.__enter__.side_effect = revoke_after_connect
        run = start_run(self.owner, self.selection, consent=True)
        self.assertEqual(run.status, MatchRun.Status.NEEDS_RERUN)
        self.assertEqual(run.error_code, "authorization_changed")
        conn.request.assert_not_called()
        self.assertFalse(run.items.exists())

    def test_revocation_after_response_discards_late_result(self):
        provider = FakeProvider(
            analysis_json(self.fact_version.pk),
            hook=lambda before_request: revoke_consents(self.owner),
        )
        run, _ = self.start(provider=provider)
        self.assertEqual(run.status, MatchRun.Status.NEEDS_RERUN)
        self.assertFalse(run.items.exists())


class RunFlowTests(MatchCase):
    def test_manual_and_automatic_jobs_succeed_with_traceable_report(self):
        manual_run, manual_provider = self.start()
        self.assertEqual(manual_run.status, MatchRun.Status.SUCCEEDED)
        self.assertEqual(manual_run.provider, "fake")
        self.assertEqual(MatchItem.objects.filter(run=manual_run).count(), 4)
        self.assertEqual(MatchEvidence.objects.filter(item__run=manual_run).count(), 1)
        self.assertEqual(FollowUpQuestion.objects.filter(run=manual_run).count(), 3)
        self.assertEqual(manual_run.fact_version_ids, [self.fact_version.pk])
        consent = MatchConsent.objects.get(scope=manual_run.consent_scope)
        self.assertEqual(consent.purpose, "岗位证据匹配与贡献追问")
        self.assertEqual(consent.base_url, self.config.base_url)
        self.assertEqual(consent.model_name, self.config.model)

        page = self.report(manual_run)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, MANUAL["title"])
        self.assertContains(page, "用户提供／外部未核验")
        self.assertContains(page, "要求 SQL、每周至少四天")
        self.assertContains(page, "使用 SQL 完成校园社团活动数据统计。")
        self.assertContains(page, "已体现")
        self.assertContains(page, "信息不足")
        self.assertContains(page, "系统推断")
        self.assertContains(page, "贡献追问")
        self.assertContains(page, f"事实版本 #{self.fact_version.pk}")

        feed_selection = self.feed_selection
        feed_run, _ = self.start(selection=feed_selection)
        self.assertEqual(feed_run.status, MatchRun.Status.SUCCEEDED)
        feed_page = self.report(feed_run)
        self.assertEqual(feed_page.status_code, 200)
        self.assertContains(feed_page, "fixture")
        self.assertContains(feed_page, "已核验")
        self.assertContains(feed_page, "https://jobs.invalid/7")
        self.assertContains(feed_page, "CC0")
        self.assertContains(feed_page, "合成分析岗")
        self.assertNotContains(feed_page, "用户提供／外部未核验")

    def test_no_consent_or_stale_scope_never_calls_model(self):
        provider = FakeProvider(analysis_json(self.fact_version.pk))
        with self.assertRaises(ConsentRequired):
            start_run(
                self.owner,
                self.selection,
                consent=False,
                provider_factory=lambda config: provider,
            )
        self.assertEqual(provider.calls, [])
        self.assertFalse(MatchRun.objects.exists())

        provider = FakeProvider(analysis_json(self.fact_version.pk))
        with self.assertRaises(AuthorizationChanged):
            start_run(
                self.owner,
                self.selection,
                consent=True,
                expected_scope="stale-scope",
                provider_factory=lambda config: provider,
            )
        self.assertEqual(provider.calls, [])
        self.assertFalse(MatchRun.objects.exists())

    def test_failed_retries_do_not_overwrite_previous_valid_result(self):
        good, _ = self.start()
        self.assertEqual(good.status, MatchRun.Status.SUCCEEDED)
        old_items = list(good.items.values_list("pk", flat=True))

        failed, _ = self.start(
            consent=False,
            provider=FakeProvider(error=ProviderError("auth_failed", "模型鉴权失败，请重试。")),
        )
        self.assertEqual(failed.status, MatchRun.Status.FAILED)
        self.assertFalse(failed.items.exists())
        good.refresh_from_db()
        self.assertEqual(good.status, MatchRun.Status.SUCCEEDED)
        self.assertEqual(list(good.items.values_list("pk", flat=True)), old_items)
        good_page = self.report(good)
        self.assertEqual(good_page.status_code, 200)
        self.assertContains(good_page, MANUAL["title"])
        self.assertContains(good_page, "使用 SQL 完成校园社团活动数据统计。")
        self.assertNotContains(good_page, "模型鉴权失败")
        failed_page = self.report(failed)
        self.assertContains(failed_page, "模型鉴权失败")
        self.assertContains(failed_page, "查看上次仍有效的成功结果")
        self.assertContains(failed_page, f"/match/runs/{good.pk}/")

        invalid_json, _ = self.start(
            consent=False,
            provider=FakeProvider("{broken"),
        )
        self.assertEqual(invalid_json.status, MatchRun.Status.FAILED)
        self.assertEqual(invalid_json.error_code, "invalid_json")
        self.assertFalse(invalid_json.items.exists())

        with patch(
            "matching.services.save_analysis",
            side_effect=DatabaseError("secret database detail"),
        ):
            save_failed, _ = self.start(consent=False)
        self.assertEqual(save_failed.status, MatchRun.Status.FAILED)
        self.assertEqual(save_failed.error_code, "save_failed")
        self.assertNotIn("secret database detail", save_failed.error_message)
        self.assertFalse(save_failed.items.exists())
        good.refresh_from_db()
        self.assertEqual(good.status, MatchRun.Status.SUCCEEDED)
        self.assertEqual(list(good.items.values_list("pk", flat=True)), old_items)
        self.assertContains(self.report(good), "使用 SQL 完成校园社团活动数据统计。")

    def test_existing_idempotent_token_cannot_reuse_revoked_result(self):
        provider = FakeProvider(analysis_json(self.fact_version.pk))
        run, _ = self.start(provider=provider, token="idem-revoked")
        self.assertEqual(run.status, MatchRun.Status.SUCCEEDED)
        revoke_service_consents(self.owner)
        replacement = FakeProvider(analysis_json(self.fact_version.pk))
        repeated = start_run(
            self.owner,
            self.selection,
            consent=False,
            request_token="idem-revoked",
            provider_factory=lambda config: replacement,
        )
        self.assertEqual(repeated.status, MatchRun.Status.INVALID)
        self.assertEqual(replacement.calls, [])
        self.assertEqual(len(provider.calls), 1)

    def test_retry_and_idempotent_request_token(self):
        provider = FakeProvider(analysis_json(self.fact_version.pk))
        run, _ = self.start(provider=provider, token="same-token")
        self.assertEqual(run.status, MatchRun.Status.SUCCEEDED)
        repeated, repeated_provider = self.start(
            consent=False,
            provider=provider,
            token="same-token",
        )
        self.assertEqual(repeated.pk, run.pk)
        self.assertEqual(len(provider.calls), 1)
        self.assertEqual(repeated_provider.calls, provider.calls)

        with self.assertRaises(MatchUnavailable):
            self.start(
                selection=self.feed_selection,
                consent=False,
                provider=provider,
                token="same-token",
            )
        self.assertEqual(len(provider.calls), 1)

        retry_provider = FakeProvider(analysis_json(self.fact_version.pk))
        with patch("matching.services.get_provider", return_value=retry_provider):
            new_run = retry_run(self.owner, run.pk)
        self.assertNotEqual(new_run.pk, run.pk)
        self.assertEqual(new_run.status, MatchRun.Status.SUCCEEDED)
        self.assertEqual(len(retry_provider.calls), 1)

    def test_account_isolation_for_runs_consents_and_actions(self):
        run, _ = self.start()
        self.client.force_login(self.other)
        page = self.report(run)
        self.assertEqual(page.status_code, 404)
        self.assertFalse(any(
            value.encode() in page.content
            for value in (MANUAL["title"], MANUAL["company"], JD, RESUME)
        ))
        with self.assertRaises(Http404):
            get_run(self.other, run.pk)
        with self.assertRaises(Http404):
            retry_run(self.other, run.pk)
        self.assertEqual(
            self.client.get(
                reverse("matching:retry", args=[run.pk])
            ).status_code,
            405,
        )
        self.assertEqual(
            self.client.post(reverse("matching:retry", args=[run.pk])).status_code,
            404,
        )
        question = run.questions.first()
        with self.assertRaises(Http404):
            answer_question(self.other, run.pk, question.pk, "contribution", "回答")
        self.assertNotContains(self.client.get(reverse("matching:index")), "目标简历")
        self.assertFalse(
            MatchConsent.objects.filter(user=self.other).exists()
        )

    def test_correct_item_is_explicit_and_preserves_model_kind(self):
        run, _ = self.start()
        item = run.items.get(kind="inferred")
        response = self.client.post(
            reverse("matching:report", args=[run.pk]),
            {"action": "correct_item", "item_id": item.pk, "kind": "bonus"},
        )
        self.assertRedirects(response, reverse("matching:report", args=[run.pk]))
        item.refresh_from_db()
        self.assertEqual((item.model_kind, item.kind), ("inferred", "bonus"))
        self.assertIsNotNone(item.corrected_at)
        page = self.report(run)
        self.assertContains(page, "已由用户显式更正")
        self.assertContains(page, "加分项")

    def test_model_config_change_or_revoke_invalidates_old_result_and_requires_reauth(self):
        run, _ = self.start()
        self.assertEqual(run.status, MatchRun.Status.SUCCEEDED)
        old_html = self.report(run).content.decode()
        self.assertIn(RESUME, old_html)

        self.config.model = "synthetic-match-v2"
        self.config.save(update_fields=["model"])
        invalid = self.report(run)
        self.assertEqual(invalid.status_code, 200)
        self.assertContains(invalid, "已失效")
        for value in (MANUAL["title"], MANUAL["company"], JD, RESUME):
            self.assertNotIn(value, invalid.content.decode())
        run.refresh_from_db()
        self.assertEqual(run.status, MatchRun.Status.INVALID)

        provider = FakeProvider(analysis_json(self.fact_version.pk))
        with self.assertRaises(AuthorizationChanged):
            start_run(
                self.owner,
                self.selection,
                consent=False,
                expected_scope=run.consent_scope,
                provider_factory=lambda config: provider,
            )
        self.assertEqual(provider.calls, [])
        fresh = self.start(provider=provider, consent=True)[0]
        self.assertEqual(fresh.status, MatchRun.Status.SUCCEEDED)
        self.assertEqual(len(provider.calls), 1)

        revoke_service_consents(self.owner)
        revoked_page = self.report(fresh)
        self.assertEqual(revoked_page.status_code, 200)
        self.assertContains(revoked_page, "已失效")
        for value in (MANUAL["title"], MANUAL["company"], JD, RESUME):
            self.assertNotIn(value, revoked_page.content.decode())
        fresh.refresh_from_db()
        self.assertEqual(fresh.status, MatchRun.Status.INVALID)
        provider = FakeProvider(analysis_json(self.fact_version.pk))
        with self.assertRaises(ConsentRequired):
            start_run(
                self.owner,
                self.selection,
                consent=False,
                provider_factory=lambda config: provider,
            )
        self.assertEqual(provider.calls, [])

    def test_manual_detail_and_discover_entries_preselect_job_and_jd(self):
        detail = self.client.get(reverse("job", args=[self.manual_job.pk]))
        self.assertContains(
            detail,
            f"{reverse('matching:index')}?job_id={self.manual_job.pk}"
            f"&jd_version_id={self.manual_version.pk}",
        )
        page = self.client.get(
            reverse("matching:index"),
            {"job_id": self.manual_job.pk, "jd_version_id": self.manual_version.pk},
        )
        self.assertEqual(page.status_code, 200)
        self.assertContains(
            page,
            f'value="{self.manual_job.pk}:{self.manual_version.pk}" selected',
        )
        self.assertEqual(page.context["selected"]["resume_version_id"], None)
        self.assertNotContains(page, "查看将向模型发送的最小字段")

        detail = self.client.get(reverse("job", args=[self.feed_job.pk]))
        self.assertContains(
            detail,
            f"{reverse('matching:index')}?job_id={self.feed_job.pk}"
            f"&jd_version_id={self.feed_version.pk}",
        )
        discover = self.client.get(reverse("discover"))
        self.assertContains(discover, "进入岗位匹配")
        self.assertContains(
            discover,
            f"{reverse('matching:index')}?job_id={self.feed_job.pk}"
            f"&jd_version_id={self.feed_version.pk}",
        )
        page = self.client.get(
            reverse("matching:index"),
            {"job_id": self.feed_job.pk, "jd_version_id": self.feed_version.pk},
        )
        self.assertEqual(page.status_code, 200)
        self.assertContains(
            page,
            f'value="{self.feed_job.pk}:{self.feed_version.pk}" selected',
        )
        full = self.client.get(
            reverse("matching:index"),
            {
                "job_id": self.feed_job.pk,
                "jd_version_id": self.feed_version.pk,
                "resume_version_id": self.target.pk,
            },
        )
        self.assertContains(full, "查看将向模型发送的最小字段")
        self.assertContains(full, f'value="{self.target.pk}" selected')

    def test_partial_entry_preselection_rejects_unavailable_or_invalid_params(self):
        other_job = Job.objects.create(user=self.other, source="", external_id="")
        other_version = other_job.versions.create(
            number=1,
            title="他人岗位",
            company="他人公司",
            text=JD,
        )
        for params in (
            {"job_id": other_job.pk, "jd_version_id": other_version.pk},
            {"job_id": self.manual_job.pk, "jd_version_id": self.feed_version.pk},
            {"job_id": "not-a-number", "jd_version_id": self.manual_version.pk},
            {"job_id": str(2**63), "jd_version_id": self.manual_version.pk},
        ):
            with self.subTest(params=params):
                page = self.client.get(reverse("matching:index"), params)
                self.assertEqual(page.status_code, 200)
                self.assertNotContains(page, " selected")
                self.assertNotContains(page, "他人岗位")
                self.assertNotContains(page, "他人公司")

        with patch.dict(
            SOURCES,
            {"fixture": replace(self.policy, purposes=PURPOSES - {"analysis"})},
        ):
            revoked = self.client.get(
                reverse("matching:index"),
                {"job_id": self.feed_job.pk, "jd_version_id": self.feed_version.pk},
            )
        self.assertNotContains(revoked, FEED["title"])
        self.assertNotContains(revoked, " selected")

        SourceGate.objects.update_or_create(source="fixture", defaults={"paused": True})
        paused = self.client.get(
            reverse("matching:index"),
            {"job_id": self.feed_job.pk, "jd_version_id": self.feed_version.pk},
        )
        self.assertNotContains(paused, FEED["title"])
        SourceGate.objects.filter(source="fixture").update(paused=False)

        self.feed_job.expires_at = timezone.now()
        self.feed_job.save(update_fields=["expires_at"])
        expired = self.client.get(
            reverse("matching:index"),
            {"job_id": self.feed_job.pk, "jd_version_id": self.feed_version.pk},
        )
        self.assertNotContains(expired, FEED["title"])


class InvalidationTests(MatchCase):
    def test_fact_unselection_and_target_resume_deletion_invalidate(self):
        run, _ = self.start()
        reference = self.fact_version.selections.get(
            jd=self.manual_version,
            resume=self.target,
        )
        change_fact(
            self.owner,
            self.fact.pk,
            self.fact_version.pk,
            "remove",
            {"reference": reference.pk},
        )
        page = self.report(run)
        self.assertHidden(page, (MANUAL["title"], MANUAL["company"], JD, RESUME))
        run.refresh_from_db()
        self.assertEqual(run.status, MatchRun.Status.NEEDS_RERUN)
        with self.assertRaises(MatchUnavailable):
            retry_run(self.owner, run.pk)

        change_fact(
            self.owner,
            self.fact.pk,
            self.fact_version.pk,
            "select",
            {"resume": self.target.pk, "jd": self.manual_version.pk},
        )
        second, _ = self.start()
        self.assertEqual(second.status, MatchRun.Status.SUCCEEDED)
        self.target.delete()
        deleted = self.report(second)
        self.assertHidden(deleted, (MANUAL["title"], MANUAL["company"], JD, RESUME))
        second.refresh_from_db()
        self.assertEqual(second.status, MatchRun.Status.INVALID)
        self.assertEqual(second.error_code, "resume_deleted")
        with self.assertRaises(MatchUnavailable):
            retry_run(self.owner, second.pk)

    def test_source_permission_pause_and_expiry_invalidate_without_leaking_and_allow_rerun(self):
        run, _ = self.start(selection=self.feed_selection)
        self.assertEqual(run.status, MatchRun.Status.SUCCEEDED)
        sensitive = ("合成分析岗", "合成企业", JD, RESUME, "要求 SQL、每周至少四天")

        SOURCES["fixture"] = replace(self.policy, purposes=PURPOSES - {"analysis"})
        page = self.report(run)
        self.assertEqual(page.status_code, 200)
        self.assertHidden(page, sensitive)
        run.refresh_from_db()
        self.assertEqual(run.status, MatchRun.Status.INVALID)
        with self.assertRaises(MatchUnavailable):
            retry_run(self.owner, run.pk)

        SOURCES["fixture"] = self.policy
        retry_provider = FakeProvider(analysis_json(self.fact_version.pk))
        with patch("matching.services.get_provider", return_value=retry_provider):
            restored = retry_run(self.owner, run.pk)
        self.assertEqual(restored.status, MatchRun.Status.SUCCEEDED)
        self.assertEqual(len(retry_provider.calls), 1)

        SourceGate.objects.update_or_create(source="fixture", defaults={"paused": True})
        paused_page = self.report(restored)
        self.assertHidden(paused_page, sensitive)
        restored.refresh_from_db()
        self.assertEqual(restored.status, MatchRun.Status.INVALID)
        with self.assertRaises(MatchUnavailable):
            retry_run(self.owner, restored.pk)
        SourceGate.objects.filter(source="fixture").update(paused=False)

        expiry_run, _ = self.start(selection=self.feed_selection, consent=False)
        self.feed_job.expires_at = timezone.now()
        self.feed_job.save(update_fields=["expires_at"])
        expired_page = self.report(expiry_run)
        self.assertHidden(expired_page, sensitive)
        self.assertContains(expired_page, "已过期")
        expiry_run.refresh_from_db()
        self.assertEqual(expiry_run.status, MatchRun.Status.EXPIRED)
        self.feed_job.expires_at = None
        self.feed_job.save(update_fields=["expires_at"])
        self.assertHidden(self.report(expiry_run), sensitive)
        expiry_run.refresh_from_db()
        self.assertEqual(expiry_run.status, MatchRun.Status.EXPIRED)
        expired_retry = FakeProvider(analysis_json(self.fact_version.pk))
        with patch("matching.services.get_provider", return_value=expired_retry):
            expiry_rerun = retry_run(self.owner, expiry_run.pk)
        self.assertEqual(expiry_rerun.status, MatchRun.Status.SUCCEEDED)

    def test_old_verification_is_expired(self):
        run, _ = self.start(selection=self.feed_selection)
        self.feed_job.verified_at = timezone.now() - CACHE
        self.feed_job.save(update_fields=["verified_at"])
        page = self.report(run)
        self.assertHidden(page, ("合成分析岗", "合成企业", JD, RESUME))
        run.refresh_from_db()
        self.assertEqual(run.status, MatchRun.Status.EXPIRED)

    def test_jd_and_resume_version_changes_require_rerun_and_fresh_authorization(self):
        run, _ = self.start()
        newer_jd = self.manual_job.versions.create(number=2, **MANUAL)
        change_fact(
            self.owner,
            self.fact.pk,
            self.fact_version.pk,
            "select",
            {"resume": self.target.pk, "jd": newer_jd.pk},
        )
        page = self.report(run)
        self.assertHidden(page, (MANUAL["title"], MANUAL["company"], JD, RESUME))
        run.refresh_from_db()
        self.assertEqual(run.status, MatchRun.Status.NEEDS_RERUN)
        with self.assertRaises(MatchUnavailable):
            retry_run(self.owner, run.pk)

        new_selection, inputs = open_selection(
            self.owner,
            self.manual_job.pk,
            newer_jd.pk,
            self.target.pk,
        )
        self.assertEqual(inputs.job["jd_version_id"], newer_jd.pk)
        provider = FakeProvider(analysis_json(self.fact_version.pk))
        with self.assertRaises(AuthorizationChanged):
            start_run(
                self.owner,
                new_selection,
                consent=False,
                expected_scope=run.consent_scope,
                provider_factory=lambda c: provider,
            )
        self.assertEqual(provider.calls, [])
        new_run, _ = self.start(selection=new_selection, consent=True, provider=provider)
        self.assertEqual(new_run.status, MatchRun.Status.SUCCEEDED)

        newer_resume = self.target_resume.versions.create(number=2, text=RESUME)
        page = self.report(new_run)
        self.assertHidden(page, (MANUAL["title"], MANUAL["company"], JD, RESUME))
        new_run.refresh_from_db()
        self.assertEqual(new_run.status, MatchRun.Status.NEEDS_RERUN)
        with self.assertRaises(MatchUnavailable):
            retry_run(self.owner, new_run.pk)
        change_fact(
            self.owner,
            self.fact.pk,
            self.fact_version.pk,
            "select",
            {"resume": newer_resume.pk, "jd": newer_jd.pk},
        )
        selection, _ = open_selection(
            self.owner,
            self.manual_job.pk,
            newer_jd.pk,
            newer_resume.pk,
        )
        rerun, _ = self.start(selection=selection, consent=True)
        self.assertEqual(rerun.status, MatchRun.Status.SUCCEEDED)

    def test_fact_edit_and_withdraw_invalidate(self):
        run, _ = self.start()
        change_fact(
            self.owner,
            self.fact.pk,
            self.fact_version.pk,
            "edit",
            {"category": "skill", "text": "使用 SQL 完成统计"},
        )
        edited = self.fact.versions.first()
        change_fact(self.owner, self.fact.pk, edited.pk, "confirm", {})
        edited = self.fact.versions.first()
        page = self.report(run)
        self.assertHidden(page, (MANUAL["title"], MANUAL["company"], JD, RESUME))
        run.refresh_from_db()
        self.assertEqual(run.status, MatchRun.Status.NEEDS_RERUN)
        with self.assertRaises(MatchUnavailable):
            retry_run(self.owner, run.pk)
        change_fact(
            self.owner,
            self.fact.pk,
            edited.pk,
            "select",
            {"resume": self.target.pk, "jd": self.manual_version.pk},
        )
        selection, _ = open_selection(
            self.owner,
            self.manual_job.pk,
            self.manual_version.pk,
            self.target.pk,
        )
        rerun, _ = self.start(
            selection=selection,
            consent=True,
            provider=FakeProvider(analysis_json(edited.pk)),
        )
        self.assertEqual(rerun.status, MatchRun.Status.SUCCEEDED)
        change_fact(self.owner, self.fact.pk, edited.pk, "withdraw", {})
        page = self.report(rerun)
        self.assertHidden(page, (MANUAL["title"], MANUAL["company"], JD, "使用 SQL 完成统计"))
        rerun.refresh_from_db()
        self.assertIn(rerun.status, (MatchRun.Status.NEEDS_RERUN, MatchRun.Status.INVALID))

    def test_job_deletion_invalidates_without_rendering_old_content(self):
        run, _ = self.start(selection=self.feed_selection)
        self.feed_job.delete()
        deleted_page = self.report(run)
        self.assertHidden(deleted_page, ("合成分析岗", "合成企业", JD, RESUME))
        run.refresh_from_db()
        self.assertEqual(run.status, MatchRun.Status.INVALID)
        with self.assertRaises(MatchUnavailable):
            retry_run(self.owner, run.pk)

    def test_background_payload_and_quotes_remain_bound(self):
        run, _ = self.start()
        # Delete a cited fact directly in storage: revalidation must not render dangling evidence.
        self.fact.delete()
        page = self.report(run)
        self.assertHidden(page, (MANUAL["title"], MANUAL["company"], JD, RESUME))
        run.refresh_from_db()
        self.assertIn(run.status, (MatchRun.Status.INVALID, MatchRun.Status.NEEDS_RERUN))

    def test_input_revision_during_response_discards_late_result(self):
        def revise_after_request(before_request):
            self.manual_job.versions.create(number=2, **MANUAL)

        provider = FakeProvider(
            analysis_json(self.fact_version.pk),
            hook=revise_after_request,
        )
        run, _ = self.start(provider=provider)
        self.assertEqual(run.status, MatchRun.Status.NEEDS_RERUN)
        self.assertEqual(run.error_code, "authorization_changed")
        self.assertFalse(run.items.exists())


class FollowUpTests(MatchCase):
    def test_answer_is_only_a_draft_until_confirm_and_select_then_rerun_uses_it(self):
        run, _ = self.start()
        question = run.questions.get(item__conclusion="insufficient", item__position=1)
        response = self.client.post(
            reverse("matching:report", args=[run.pk]),
            {
                "action": "answer",
                "question_id": question.pk,
                "category": "contribution",
                "answer": "每周最多实习三天，尚未提供其他到岗信息。",
            },
        )
        self.assertRedirects(response, reverse("matching:report", args=[run.pk]))
        answer = FollowUpAnswer.objects.get(question=question)
        self.assertEqual(answer.fact.origin, "manual")
        self.assertEqual(answer.fact.source_id, self.target.pk)
        draft = answer.fact_version
        self.assertIsNone(draft.confirmed_at)
        self.assertFalse(
            self.fact.versions.filter(text=answer.answer).exists()
        )
        self.assertFalse(get_selected_facts(self.owner, self.target.pk, self.manual_version.pk)[1:])
        self.assertEqual(len(get_selected_facts(self.owner, self.target.pk, self.manual_version.pk)), 1)

        page = self.report(run)
        self.assertContains(page, "待确认草稿：不会用于任何分析结论")
        self.assertContains(page, answer.answer)
        question.refresh_from_db()
        self.assertEqual(question.status, FollowUpQuestion.Status.ANSWERED)

        draft_provider = FakeProvider(analysis_json(draft.pk))
        with patch("matching.services.get_provider", return_value=draft_provider):
            rejected = retry_run(self.owner, run.pk)
        self.assertEqual(rejected.status, MatchRun.Status.FAILED)
        self.assertEqual(rejected.error_code, "invalid_fact_reference")
        self.assertFalse(rejected.items.exists())

        before_confirm_provider = FakeProvider(analysis_json(self.fact_version.pk))
        with patch("matching.services.get_provider", return_value=before_confirm_provider):
            before_confirm = retry_run(self.owner, run.pk)
        self.assertEqual(before_confirm.status, MatchRun.Status.SUCCEEDED)
        payloads = before_confirm_provider.payloads
        self.assertEqual(len(payloads), 1)
        self.assertNotIn(answer.answer, json.dumps(payloads[0]["facts"], ensure_ascii=False))
        self.assertEqual(len(payloads[0]["facts"]), 1)
        self.assertEqual(run.status, MatchRun.Status.SUCCEEDED)

        confirm_url = reverse("matching:report", args=[run.pk])
        response = self.client.post(
            confirm_url,
            {"action": "confirm_answer", "question_id": question.pk, "version": draft.pk},
        )
        self.assertRedirects(response, confirm_url)
        confirmed = answer.fact.versions.first()
        self.assertIsNotNone(confirmed.confirmed_at)
        self.assertFalse(
            get_selected_facts(self.owner, self.target.pk, self.manual_version.pk)[1:]
        )

        after_confirm_provider = FakeProvider(analysis_json(self.fact_version.pk))
        with patch("matching.services.get_provider", return_value=after_confirm_provider):
            after_confirm = retry_run(self.owner, run.pk)
        self.assertEqual(after_confirm.status, MatchRun.Status.SUCCEEDED)
        self.assertNotIn(
            answer.answer,
            json.dumps(after_confirm_provider.payloads[0]["facts"], ensure_ascii=False),
        )

        response = self.client.post(
            confirm_url,
            {"action": "select_answer", "question_id": question.pk},
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("matching:index"), response.url)
        selected = get_selected_facts(self.owner, self.target.pk, self.manual_version.pk)
        self.assertEqual({f["fact_version_id"] for f in selected},
                         {self.fact_version.pk, confirmed.pk})
        run.refresh_from_db()
        self.assertEqual(run.status, MatchRun.Status.NEEDS_RERUN)

        hidden = self.report(run)
        self.assertHidden(hidden, (MANUAL["title"], MANUAL["company"], JD, RESUME, answer.answer))

        selection, _ = open_selection(
            self.owner,
            self.manual_job.pk,
            self.manual_version.pk,
            self.target.pk,
        )
        new_provider = FakeProvider(analysis_json(self.fact_version.pk))
        with self.assertRaises(ConsentRequired):
            start_run(
                self.owner,
                selection,
                consent=False,
                provider_factory=lambda config: new_provider,
            )
        self.assertEqual(new_provider.calls, [])

        # Next analysis can cite the newly confirmed fact only after explicit re-authorization.
        updated = base_analysis(self.fact_version.pk)
        updated["items"][1] = {
            "kind": "hard",
            "requirement": "每周至少四天到岗",
            "jd_quote": "每周至少四天",
            "conclusion": "experience_not_expressed",
            "reason": "已确认事实写出三天，但正文没有表达",
            "evidence": [{
                "fact_version_id": confirmed.pk,
                "relation": "supports",
                "resume_quote": None,
                "explanation": "新确认事实与出勤天数相关",
            }],
        }
        updated["questions"] = [
            q for q in updated["questions"] if q["requirement_index"] != 1
        ]
        updated_provider = FakeProvider(json.dumps(updated, ensure_ascii=False))
        new_run, _ = self.start(selection=selection, consent=True, provider=updated_provider)
        self.assertEqual(new_run.status, MatchRun.Status.SUCCEEDED)
        payload = updated_provider.payloads[0]
        self.assertIn(answer.answer, [fact["text"] for fact in payload["facts"]])
        self.assertEqual(
            {fact["fact_version_id"] for fact in payload["facts"]},
            {self.fact_version.pk, confirmed.pk},
        )
        self.assertContains(self.report(new_run), answer.answer)
        # The answer is stored verbatim; no generated metric is added.
        self.assertNotIn("90%", self.report(new_run).content.decode())

    def test_skip_does_not_deny_or_change_facts_and_duplicate_answer_is_blocked(self):
        run, _ = self.start()
        first = run.questions.first()
        self.client.post(
            reverse("matching:report", args=[run.pk]),
            {"action": "skip_question", "question_id": first.pk},
        )
        first.refresh_from_db()
        self.assertEqual(first.status, FollowUpQuestion.Status.SKIPPED)
        self.assertFalse(FollowUpAnswer.objects.filter(question=first).exists())
        page = self.report(run)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "已跳过")
        self.assertContains(page, "不代表否认")

        response = self.client.post(
            reverse("matching:report", args=[run.pk]),
            {"action": "answer", "question_id": first.pk, "category": "contribution", "answer": "能每周到岗四天"},
        )
        self.assertRedirects(response, reverse("matching:report", args=[run.pk]))
        self.assertEqual(FollowUpAnswer.objects.filter(question=first).count(), 1)
        self.client.post(
            reverse("matching:report", args=[run.pk]),
            {"action": "answer", "question_id": first.pk, "category": "contribution", "answer": "重复回答"},
        )
        self.assertEqual(FollowUpAnswer.objects.filter(question=first).count(), 1)
        self.assertEqual(Fact.objects.filter(origin="manual").count(), 1)

        count = self.client.post(
            reverse("matching:report", args=[run.pk]),
            {"action": "skip_all"},
        )
        self.assertEqual(count.status_code, 302)
        self.assertTrue(
            all(
                q.status != FollowUpQuestion.Status.OPEN
                for q in run.questions.all()
            )
        )
        self.assertEqual(run.questions.count(), 3)
        self.assertEqual(
            MatchRun.objects.get(pk=run.pk).status,
            MatchRun.Status.SUCCEEDED,
        )


class _RenderedFormParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.forms = []
        self._form = None
        self._select = None
        self._option = None
        self._textarea = None
        self._button = None

    @staticmethod
    def _attrs(attrs):
        return {key.lower(): (value or "") for key, value in attrs}

    def handle_starttag(self, tag, attrs):
        attrs = self._attrs(attrs)
        if tag == "form":
            self._form = {
                "attrs": attrs,
                "inputs": [],
                "selects": [],
                "textareas": [],
                "buttons": [],
            }
            self.forms.append(self._form)
            return
        if self._form is None:
            return
        if tag == "input":
            self._form["inputs"].append(attrs)
        elif tag == "select":
            self._select = {"attrs": attrs, "options": [], "current": None}
            self._form["selects"].append(self._select)
        elif tag == "option" and self._select is not None:
            self._option = {"attrs": attrs, "text": ""}
            self._select["options"].append(self._option)
            if "selected" in attrs:
                self._select["current"] = self._option
        elif tag == "textarea":
            self._textarea = {"attrs": attrs, "text": ""}
            self._form["textareas"].append(self._textarea)
        elif tag == "button":
            self._button = {"attrs": attrs, "text": ""}
            self._form["buttons"].append(self._button)

    def handle_endtag(self, tag):
        if tag == "form":
            self._form = None
            self._select = self._option = self._textarea = self._button = None
        elif tag == "select":
            self._select = None
            self._option = None
        elif tag == "option":
            self._option = None
        elif tag == "textarea":
            self._textarea = None
        elif tag == "button":
            self._button = None

    def handle_data(self, data):
        if self._option is not None:
            self._option["text"] += data
        if self._textarea is not None:
            self._textarea["text"] += data
        if self._button is not None:
            self._button["text"] += data


class ViewAndWebFlowTests(MatchCase):
    def test_index_requires_selection_then_renders_preview_and_runs(self):
        page = self.client.get(reverse("matching:index"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "数据分析实习生")
        self.assertContains(page, "合成分析岗")
        self.assertContains(page, "选择输入版本")
        self.assertContains(page, "用户提供")

        page = self.client.get(
            reverse("matching:index"),
            {
                "job_id": self.manual_job.pk,
                "jd_version_id": self.manual_version.pk,
                "resume_version_id": self.target.pk,
            },
        )
        self.assertContains(page, "当前显式选用的已确认事实")
        self.assertContains(page, RESUME)
        self.assertContains(page, "岗位证据匹配与贡献追问")
        self.assertContains(page, "查看将向模型发送的最小字段")
        self.assertContains(page, "授权并开始分析")
        self.assertNotContains(page, self.config.base_url + "secret")

        response, provider = self.post_start(self.selection)
        run = MatchRun.objects.get()
        self.assertRedirects(response, reverse("matching:report", args=[run.pk]))
        self.assertEqual(run.status, MatchRun.Status.SUCCEEDED)
        self.assertEqual(len(provider.calls), 1)
        self.assertContains(self.report(run), "明确要求／硬条件")

    def test_post_without_consent_wrong_facts_or_invalid_scope_does_not_call_model(self):
        response, provider = self.post_start(self.selection, consent=False)
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("matching:index"), response.url)
        self.assertEqual(provider.calls, [])
        self.assertFalse(MatchRun.objects.exists())

        response, provider = self.post_start(
            self.selection,
            consent=True,
            extra={"fact_version_ids": ["999999"], "fact_count": "1"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(provider.calls, [])
        self.assertFalse(MatchRun.objects.exists())

        response, provider = self.post_start(
            self.selection,
            consent=True,
            extra={"scope": "not-the-current-scope"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(provider.calls, [])
        self.assertFalse(MatchRun.objects.exists())

    def test_web_revoke_hides_old_result_and_requires_new_consent(self):
        run, _ = self.start()
        response = self.client.post(
            reverse("matching:index"),
            {"action": "revoke"},
        )
        self.assertRedirects(response, reverse("matching:index"))
        self.assertFalse(
            MatchConsent.objects.filter(user=self.owner, revoked_at__isnull=True).exists()
        )
        page = self.report(run)
        self.assertHidden(page, (MANUAL["title"], MANUAL["company"], JD, RESUME))
        run.refresh_from_db()
        self.assertEqual(run.status, MatchRun.Status.INVALID)

        response = self.client.post(
            reverse("matching:retry", args=[run.pk]),
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("matching:index"), response.url)
        self.assertEqual(MatchRun.objects.count(), 1)

    def test_http_flow_failure_redirection_is_sanitized(self):
        run, _ = self.start()
        failed = start_run(
            self.owner,
            self.selection,
            consent=False,
            provider_factory=lambda config: FakeProvider(
                error=ProviderError("network_failed", "模型连接失败或超时，请检查服务状态后重试。")
            ),
        )
        retry_provider = FakeProvider(analysis_json(self.fact_version.pk))
        with patch("matching.services.get_provider", return_value=retry_provider):
            response = self.client.post(reverse("matching:retry", args=[failed.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertIn(f"/match/runs/{MatchRun.objects.order_by('-pk').first().pk}/", response.url)
        self.assertNotIn("secret", response.url)

    def test_template_never_renders_stale_questions_answers_or_evidence(self):
        run, _ = self.start()
        self.fact.delete()
        page = self.report(run)
        self.assertHidden(
            page,
            (
                MANUAL["title"],
                MANUAL["company"],
                JD,
                RESUME,
                "你每周最多可以到岗几天？",
            ),
        )


class CsrfFormTests(MatchCase):
    def csrf_client(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.owner)
        return client

    def rendered_forms(self, response):
        self.assertEqual(response.status_code, 200)
        parser = _RenderedFormParser()
        parser.feed(response.content.decode("utf-8"))
        return parser.forms

    def csrf_inputs(self, form):
        return [
            item for item in form["inputs"]
            if item.get("name") == "csrfmiddlewaretoken"
        ]

    def assert_post_forms_have_csrf(self, response):
        forms = [
            form for form in self.rendered_forms(response)
            if form["attrs"].get("method", "").lower() == "post"
        ]
        self.assertTrue(forms, "page should render POST forms")
        for form in forms:
            tokens = self.csrf_inputs(form)
            self.assertEqual(len(tokens), 1, form)
            self.assertEqual(tokens[0].get("type"), "hidden")
            self.assertTrue(tokens[0].get("value"))
        return forms

    @staticmethod
    def hidden_value(form, name):
        for item in form["inputs"]:
            if item.get("name") == name:
                return item.get("value", "")
        return None

    @staticmethod
    def has_action(form, action):
        return (
            any(
                item.get("name") == "action" and item.get("value") == action
                for item in form["inputs"]
            )
            or any(
                button["attrs"].get("name") == "action"
                and button["attrs"].get("value") == action
                for button in form["buttons"]
            )
        )

    def action_forms(self, forms, action):
        return [form for form in forms if self.has_action(form, action)]

    def form_data(self, form, overrides=None):
        data = {}

        def add(name, value):
            if name in data:
                existing = data[name]
                if isinstance(existing, list):
                    if value not in existing:
                        existing.append(value)
                elif value != existing:
                    data[name] = [existing, value]
            else:
                data[name] = value

        for item in form["inputs"]:
            name = item.get("name")
            if not name:
                continue
            kind = (item.get("type") or "text").lower()
            if kind in ("submit", "button", "reset", "file"):
                continue
            if kind in ("checkbox", "radio") and "checked" not in item:
                continue
            value = item.get("value", "")
            if kind in ("checkbox", "radio") and not value:
                value = "on"
            add(name, value)
        for select in form["selects"]:
            name = select["attrs"].get("name")
            if not name:
                continue
            chosen = select["current"] or (
                select["options"][0] if select["options"] else None
            )
            add(name, chosen["attrs"].get("value", "") if chosen else "")
        for textarea in form["textareas"]:
            name = textarea["attrs"].get("name")
            if name:
                add(name, textarea["text"])
        for button in form["buttons"]:
            name = button["attrs"].get("name")
            if name:
                add(name, button["attrs"].get("value", ""))
        if overrides:
            data.update(overrides)
        return data

    def post_form(self, client, page_url, form, overrides=None, *,
                  drop_csrf=False, wrong_csrf=False):
        data = self.form_data(form, overrides)
        if drop_csrf:
            data.pop("csrfmiddlewaretoken", None)
        if wrong_csrf:
            data["csrfmiddlewaretoken"] = "wrong-csrf-token"
        target = form["attrs"].get("action") or page_url
        return client.post(target, data)

    def test_rendered_correct_item_forms_have_csrf_and_update_kind(self):
        client = self.csrf_client()
        run, _ = self.start()
        page_url = reverse("matching:report", args=[run.pk])
        page = client.get(page_url)
        forms = self.assert_post_forms_have_csrf(page)
        correct_forms = self.action_forms(forms, "correct_item")
        item_ids = {item.pk for item in run.items.all()}
        self.assertEqual(len(correct_forms), 4)
        self.assertEqual(
            {int(self.hidden_value(form, "item_id")) for form in correct_forms},
            item_ids,
        )

        first = correct_forms[0]
        first_item = MatchItem.objects.get(pk=int(self.hidden_value(first, "item_id")))
        original_kind = first_item.kind
        changed_kind = next(
            kind for kind in ("hard", "bonus", "inferred") if kind != original_kind
        )
        self.assertEqual(
            self.post_form(
                client, page_url, first, {"kind": changed_kind}, drop_csrf=True
            ).status_code,
            403,
        )
        self.assertEqual(
            self.post_form(
                client, page_url, first, {"kind": changed_kind}, wrong_csrf=True
            ).status_code,
            403,
        )
        first_item.refresh_from_db()
        self.assertEqual(first_item.kind, original_kind)
        self.assertIsNone(first_item.corrected_at)

        for form in correct_forms:
            item = MatchItem.objects.get(pk=int(self.hidden_value(form, "item_id")))
            model_kind = item.model_kind
            target_kind = next(
                kind for kind in ("hard", "bonus", "inferred") if kind != item.kind
            )
            response = self.post_form(client, page_url, form, {"kind": target_kind})
            self.assertEqual(response.status_code, 302)
            self.assertEqual(response["Location"], page_url)
            item.refresh_from_db()
            self.assertEqual(item.kind, target_kind)
            self.assertEqual(item.model_kind, model_kind)
            self.assertIsNotNone(item.corrected_at)

        page = client.get(page_url)
        forms = self.assert_post_forms_have_csrf(page)
        self.assertEqual(len(self.action_forms(forms, "correct_item")), 4)

    def test_rendered_followup_forms_have_csrf_and_only_accept_own_token(self):
        client = self.csrf_client()
        run, _ = self.start()
        page_url = reverse("matching:report", args=[run.pk])
        page = client.get(page_url)
        forms = self.assert_post_forms_have_csrf(page)
        answer_forms = self.action_forms(forms, "answer")
        skip_forms = self.action_forms(forms, "skip_question")
        self.assertEqual(len(answer_forms), 3)
        self.assertEqual(len(skip_forms), 3)

        answer_form = answer_forms[0]
        answer_text = "合成回答：曾用 SQL 核对报名记录并解释统计口径。"
        for kwargs in ({"drop_csrf": True}, {"wrong_csrf": True}):
            response = self.post_form(
                client, page_url, answer_form, {"answer": answer_text}, **kwargs
            )
            self.assertEqual(response.status_code, 403)
        self.assertFalse(FollowUpAnswer.objects.filter(question__run=run).exists())
        response = self.post_form(
            client, page_url, answer_form, {"answer": answer_text}
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], page_url)
        answer = FollowUpAnswer.objects.get(question__run=run)
        self.assertEqual(answer.answer, answer_text)
        self.assertIsNone(answer.fact_version.confirmed_at)

        page = client.get(page_url)
        forms = self.assert_post_forms_have_csrf(page)
        confirm_forms = self.action_forms(forms, "confirm_answer")
        self.assertEqual(len(confirm_forms), 1)
        confirm_form = confirm_forms[0]
        for kwargs in ({"drop_csrf": True}, {"wrong_csrf": True}):
            response = self.post_form(client, page_url, confirm_form, **kwargs)
            self.assertEqual(response.status_code, 403)
        answer.fact_version.refresh_from_db()
        self.assertIsNone(answer.fact_version.confirmed_at)
        response = self.post_form(client, page_url, confirm_form)
        self.assertEqual(response.status_code, 302)
        self.assertIsNotNone(answer.fact.versions.first().confirmed_at)

        skip_run, _ = self.start()
        skip_url = reverse("matching:report", args=[skip_run.pk])
        page = client.get(skip_url)
        forms = self.assert_post_forms_have_csrf(page)
        skip_form = self.action_forms(forms, "skip_question")[0]
        question_id = int(self.hidden_value(skip_form, "question_id"))
        for kwargs in ({"drop_csrf": True}, {"wrong_csrf": True}):
            response = self.post_form(client, skip_url, skip_form, **kwargs)
            self.assertEqual(response.status_code, 403)
        response = self.post_form(client, skip_url, skip_form)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            FollowUpQuestion.objects.get(pk=question_id).status,
            FollowUpQuestion.Status.SKIPPED,
        )
        page = client.get(skip_url)
        forms = self.assert_post_forms_have_csrf(page)
        skip_all_forms = [
            form for form in forms
            if any(
                button["attrs"].get("name") == "action"
                and button["attrs"].get("value") == "skip_all"
                for button in form["buttons"]
            )
        ]
        self.assertEqual(len(skip_all_forms), 1)
        skip_all = skip_all_forms[0]
        for kwargs in ({"drop_csrf": True}, {"wrong_csrf": True}):
            response = self.post_form(client, skip_url, skip_all, **kwargs)
            self.assertEqual(response.status_code, 403)
        response = self.post_form(client, skip_url, skip_all)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            skip_run.questions.exclude(status=FollowUpQuestion.Status.SKIPPED).count(),
            0,
        )

        page = client.get(page_url)
        forms = self.assert_post_forms_have_csrf(page)
        select_forms = self.action_forms(forms, "select_answer")
        self.assertEqual(len(select_forms), 1)
        select_form = select_forms[0]
        for kwargs in ({"drop_csrf": True}, {"wrong_csrf": True}):
            response = self.post_form(client, page_url, select_form, **kwargs)
            self.assertEqual(response.status_code, 403)
        run.refresh_from_db()
        self.assertEqual(run.status, MatchRun.Status.SUCCEEDED)
        response = self.post_form(client, page_url, select_form)
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("matching:index"), response["Location"])
        run.refresh_from_db()
        self.assertEqual(run.status, MatchRun.Status.NEEDS_RERUN)

    def test_rendered_run_retry_and_revoke_forms_have_csrf(self):
        client = self.csrf_client()
        index_url = reverse("matching:index")
        params = {
            "job_id": self.manual_job.pk,
            "jd_version_id": self.manual_version.pk,
            "resume_version_id": self.target.pk,
        }
        page = client.get(index_url, params)
        forms = self.assert_post_forms_have_csrf(page)
        run_forms = self.action_forms(forms, "run")
        self.assertEqual(len(run_forms), 1)
        run_form = run_forms[0]
        provider = FakeProvider(analysis_json(self.fact_version.pk))
        with patch("matching.services.get_provider", return_value=provider):
            for kwargs in ({"drop_csrf": True}, {"wrong_csrf": True}):
                response = self.post_form(
                    client, index_url, run_form, {"consent": "on"}, **kwargs
                )
                self.assertEqual(response.status_code, 403)
            self.assertFalse(MatchRun.objects.exists())
            response = self.post_form(
                client, index_url, run_form, {"consent": "on"}
            )
        self.assertEqual(response.status_code, 302)
        run = MatchRun.objects.get()
        self.assertEqual(run.status, MatchRun.Status.SUCCEEDED)
        report_url = reverse("matching:report", args=[run.pk])
        self.assertEqual(response["Location"], report_url)
        retry_url = reverse("matching:retry", args=[run.pk])

        page = client.get(report_url)
        forms = self.assert_post_forms_have_csrf(page)
        retry_forms = [
            form for form in forms if form["attrs"].get("action") == retry_url
        ]
        self.assertEqual(len(retry_forms), 1)
        retry_form = retry_forms[0]
        retry_provider = FakeProvider(analysis_json(self.fact_version.pk))
        with patch("matching.services.get_provider", return_value=retry_provider):
            for kwargs in ({"drop_csrf": True}, {"wrong_csrf": True}):
                response = self.post_form(
                    client, report_url, retry_form, **kwargs
                )
                self.assertEqual(response.status_code, 403)
            self.assertEqual(MatchRun.objects.count(), 1)
            response = self.post_form(client, report_url, retry_form)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(MatchRun.objects.count(), 2)
        self.assertEqual(len(retry_provider.calls), 1)

        page = client.get(index_url, params)
        forms = self.assert_post_forms_have_csrf(page)
        revoke_forms = self.action_forms(forms, "revoke")
        self.assertEqual(len(revoke_forms), 1)
        revoke_form = revoke_forms[0]
        for kwargs in ({"drop_csrf": True}, {"wrong_csrf": True}):
            response = self.post_form(client, index_url, revoke_form, **kwargs)
            self.assertEqual(response.status_code, 403)
        self.assertTrue(
            MatchConsent.objects.filter(user=self.owner, revoked_at__isnull=True).exists()
        )
        response = self.post_form(client, index_url, revoke_form)
        self.assertEqual(response.status_code, 302)
        self.assertFalse(
            MatchConsent.objects.filter(user=self.owner, revoked_at__isnull=True).exists()
        )

        page = client.get(report_url)
        forms = self.assert_post_forms_have_csrf(page)
        invalid_retry_forms = [
            form for form in forms if form["attrs"].get("action") == retry_url
        ]
        self.assertEqual(len(invalid_retry_forms), 1)
        invalid_retry = invalid_retry_forms[0]
        for kwargs in ({"drop_csrf": True}, {"wrong_csrf": True}):
            response = self.post_form(client, report_url, invalid_retry, **kwargs)
            self.assertEqual(response.status_code, 403)
        response = self.post_form(client, report_url, invalid_retry)
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("matching:index"), response["Location"])
        self.assertEqual(MatchRun.objects.count(), 2)
