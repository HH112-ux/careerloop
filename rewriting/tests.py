import html as html_lib
import json
import re
import secrets
from email.message import Message
from io import BytesIO
from dataclasses import replace
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import DatabaseError
from django.http import Http404
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from facts.models import Fact, FactVersion, Selection as FactSelection
from facts.services import append_version, change_fact
from matching.models import MatchConsent, MatchRun
from matching.providers import ProviderError, get_provider
from matching.services import revoke_consents as revoke_match_consents
from matching.services import start_run as start_match_run
from matching.samples import J1, JD as SAMPLE_JD, RESUME as SAMPLE_RESUME, example as sample_inputs
from workspace.discovery.jobs import CACHE
from workspace.models import Job, ModelConfig, Resume

from .analysis import (
    InvalidRewrite,
    KINDS,
    PROPOSAL_KEYS,
    local_rewrite_format,
    build_rewrite_messages,
    build_rewrite_payload,
    claim_issues,
    validate_rewrite_output,
)
from .approvals import (
    ApprovalError,
    approval_blockers,
    approval_fact_ids,
    current_approval,
    grant_approval,
)
from .blocks import BlockConflict, apply_modify, parse_blocks, undo_modify
from .consent import (
    AuthorizationChanged,
    ConsentRequired as RewriteConsentRequired,
    FIELDS as REWRITE_FIELDS,
    active_rewrite_consent,
    authorize_rewrite,
    revoke_rewrite_consents,
    rewrite_scope,
)
from .models import (
    RewriteApproval,
    RewriteConsent,
    RewriteDecision,
    RewriteDraft,
    RewriteEvent,
    RewriteEvidence,
    RewriteGeneration,
    RewriteHint,
    RewriteProposal,
)
from .samples import (
    BASELINE,
    DETAIL,
    EXTRA,
    JD,
    ROSTER,
    SUMMARY,
    four_proposals_json,
    match_analysis_json,
    no_changes_json,
    same_block_proposals_json,
    unsupported_json,
)
from .services import (
    RewriteConflict,
    RewriteUnavailable,
    RewriteValidationError,
    accept_proposal,
    edit_draft_text,
    get_or_create_draft,
    reject_proposal,
    start_generation,
    sync_draft,
    undo_acceptance,
    undo_rejection,
)


class FakeProvider:
    name = "fake"

    def __init__(self, response=None, *, error=None, hook=None):
        self.response = response or no_changes_json()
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


class LocalRewriteStreamTests(SimpleTestCase):
    def setUp(self):
        self.config = ModelConfig(base_url="http://127.0.0.1:11434/v1", model="qwen3.5:9b-mlx")
        self.messages = [{"role": "system", "content": "原指令"}, {"role": "user", "content": "{}"}]

    def receive(self, frames, end=True):
        body = bytearray()
        for delta, finish in frames:
            event = {"object": "chat.completion.chunk", "choices": [
                {"index": 0, "delta": delta, "finish_reason": finish},
            ]}
            body.extend(b"data: " + json.dumps(event).encode() + b"\n\n")
        if end:
            body.extend(b"data: [DONE]\n\n")
        response = BytesIO(body)
        response.headers = Message()
        response.headers["Content-Type"] = "text/event-stream"
        response.status, response.length = 200, None
        with patch("matching.providers.model_connection") as link:
            conn = link.return_value.__enter__.return_value
            conn.getresponse.return_value = response
            try:
                return get_provider(self.config, for_rewriting=True).complete(
                    self.messages, before_request=lambda: None,
                )
            finally:
                conn.request.assert_called_once()
                conn.getresponse.assert_called_once()
                conn.sock.settimeout.assert_called_once_with(20)
                payload = json.loads(conn.request.call_args.args[2])
                self.assertIs(payload["stream"], True)
                self.assertEqual(payload["messages"], self.messages)
                preview = json.loads(self.messages[1]["content"])
                if "matching_focus" in preview:
                    self.assertEqual(payload["response_format"], local_rewrite_format(preview))
                else:
                    self.assertNotIn("response_format", payload)
                self.assertNotIn("temperature", payload)

    def test_rewrite_content_is_returned_only_after_complete_stream(self):
        frames = [({"role": "assistant"}, None), ({"content": "{ "}, None),
                  ({"content": "}"}, None), ({}, "stop")]
        self.assertEqual(self.receive(frames), "{ }")
        for events, end in [(frames[:-1], True), (frames, False), (frames[:-1] + [({}, "length")], True)]:
            with self.subTest(events=events, end=end), self.assertRaises(ProviderError) as caught:
                self.receive(events, end)
            self.assertEqual(caught.exception.code, "invalid_response")

    def test_non_content_cannot_extend_rewrite_deadline(self):
        frames = [({"role": "assistant"}, None), ({"content": "  "}, None),
                  ({"reasoning_content": "hidden"}, None), ({"content": "{}"}, "stop")]
        with patch("matching.providers._stream_window") as window:
            self.assertEqual(self.receive(frames), "  {}")
            window.return_value.__enter__.return_value.assert_called_once_with()

    def test_rewrite_operations_use_preview_sources_and_all_keys(self):
        preview = {
            "blocks": [{"block_id": "m9", "text": "核对数据。"}, {"block_id": "b7", "text": "摘要。"}],
            "facts": [{"fact_version_id": 71, "text": "核对数据。"},
                      {"fact_version_id": 15, "text": "无法出差。"}],
            "job": {"text": "要求出差。负责核对。"},
            "matching_focus": [
                {"jd_quote": "要求出差", "conclusion": "gap", "fact_version_ids": [15]},
                {"jd_quote": "负责核对", "conclusion": "evidenced", "fact_version_ids": [71]},
            ],
        }
        self.messages[1]["content"] = json.dumps(preview)
        outcomes = local_rewrite_format(preview)["json_schema"]["schema"]["anyOf"]
        self.assertEqual(len(outcomes), 3)
        choices = outcomes[-1]["properties"]["proposals"]["items"]["anyOf"]
        self.assertEqual({v["properties"]["kind"]["enum"][0] for v in choices}, set(KINDS))
        for variant in choices:
            self.assertEqual(set(variant["required"]), PROPOSAL_KEYS)
            self.assertFalse(variant["additionalProperties"])
        deletes = [v["properties"] for v in choices if v["properties"]["kind"]["enum"] == ["delete"]
                   and v["properties"]["target_block_id"]["enum"] == ["m9"]]
        self.assertEqual(len(deletes), 1)
        self.assertEqual(deletes[0]["jd_quote"]["enum"], ["负责核对"])
        self.assertEqual(deletes[0]["original_text"]["enum"], ["核对数据。"])
        self.assertEqual(deletes[0]["fact_version_ids"]["items"]["enum"], [71])
        valid = dict(kind="delete", target_block_id="m9", original_text="核对数据。", reason="精简文字。",
                     jd_quote="负责核对", fact_version_ids=[], suggested_text=None, anchor_block_id=None,
                     placement=None, order_after=None)
        for versions in ([], [71]):
            raw = json.dumps(dict(proposals=[valid | dict(fact_version_ids=versions)], hints=[], no_changes_reason=None))
            self.assertEqual(self.receive([({"content": raw}, None), ({}, "stop")]), raw)
        for quote, versions in [("要求出差", [15]), ("要求出差", []), ("负责核对", [15])]:
            wrong = valid | dict(jd_quote=quote, fact_version_ids=versions)
            raw = json.dumps(dict(proposals=[valid, wrong], hints=[], no_changes_reason=None))
            with self.assertRaises(ProviderError) as caught:
                self.receive([({"content": raw}, None), ({}, "stop")])
            self.assertEqual(caught.exception.code, "invalid_response")


class PayloadValidationTests(SimpleTestCase):
    def setUp(self):
        self.inputs = sample_inputs(J1)
        self.draft = SimpleNamespace(
            blocks=parse_blocks(SAMPLE_RESUME),
            jd_version_id=77,
        )

    def validate(self, data):
        return validate_rewrite_output(
            json.dumps(data, ensure_ascii=False),
            self.inputs,
            build_rewrite_payload(self.inputs, self.draft),
            self.draft,
        )

    def test_usage_negation_is_not_a_skill_diagnosis(self):
        inputs = replace(self.inputs, job=dict(self.inputs.job, text="Rust 加分"),
                         facts=(self.inputs.facts[0] | {"text": "从未使用过 Rust"},))
        payload = build_rewrite_payload(inputs, self.draft)

        def check(reason, local):
            data = dict(proposals=[], no_changes_reason=None, hints=[dict(jd_quote="Rust", reason=reason)])
            return validate_rewrite_output(json.dumps(data), inputs, payload, self.draft, local_qwen=local)

        for local in (False, True):
            for reason in ("缺乏技能", "Rust 能力不足", "不会使用 Rust", "欠缺相关技能", "缺少技能"):
                with self.subTest(reason=reason, local=local), self.assertRaises(InvalidRewrite) as error:
                    check(reason, local)
                self.assertEqual(error.exception.code, "ungrounded_claim")
            for reason in ("无使用经历，能力未知", "缺乏 Rust 技能的证据", "是否具备该能力？",
                           "没有使用经历不代表缺乏 Rust 技能", "不能据此推断缺乏技能",
                           "团队缺乏 Rust 技能，需核实协作范围", "缺乏 Ruby 技能的依据"):
                self.assertEqual(check(reason, local)["outcome"], "needs_check")

        # An independent, explicit statement of ability has a different scope.
        inputs = replace(inputs, facts=(inputs.facts[0] | {"text": "从未使用过 Rust。本人 Rust 技能不足。"},))
        payload = build_rewrite_payload(inputs, self.draft)
        self.assertEqual(check("Rust 技能不足", True)["outcome"], "needs_check")

    def test_gap_is_not_an_unresolved_draft_claim(self):
        preview = dict(blocks=[dict(block_id="m9", text="编写文档。")],
                       facts=[dict(fact_version_id=78, text="未使用过 Rust")], job=dict(text="Rust 加分。文档"),
                       matching_focus=[dict(requirement="Rust", jd_quote="Rust 加分", conclusion="gap",
                                            fact_version_ids=[78]),
                                       dict(requirement="文档", jd_quote="文档", conclusion="insufficient",
                                            fact_version_ids=[])])

        def options():
            results = local_rewrite_format(preview)["json_schema"]["schema"]["anyOf"]
            return results[1]["properties"]["hints"]["items"]["properties"]["jd_quote"]["enum"]

        self.assertEqual(options(), ["文档"])
        preview["blocks"][0]["text"] = "使用 Rust 编写工具。"
        self.assertIn("Rust 加分", options())
        preview["blocks"][0]["text"] = "编写文档。"
        preview["facts"].append(dict(fact_version_id=82, text="用过 Rust"))
        self.assertIn("Rust 加分", options())

    def test_local_hint_binds_subject_and_compares_only_verified_limits(self):
        target = "每周至少五天"
        inputs = replace(self.inputs, job=dict(self.inputs.job, text=target + "；文档；Rust 加分"),
                         facts=(self.inputs.facts[0] | dict(fact_version_id=78, text="每周最多到岗两天"),))
        focus = [dict(requirement=target, jd_quote=target, conclusion="gap", fact_version_ids=[78]),
                 dict(requirement="文档", jd_quote="文档", conclusion="evidenced", fact_version_ids=[]),
                 dict(requirement="Rust", jd_quote="Rust 加分", conclusion="insufficient", fact_version_ids=[])]
        draft = SimpleNamespace(blocks=parse_blocks("整理文档。"), jd_version_id=77)
        comparison = "本人每周最多两天低于岗位要求每周至少五天。"

        def check(reason, quote=None, local=True):
            data = dict(proposals=[], no_changes_reason=None if quote else reason,
                        hints=[dict(reason=reason, jd_quote=quote)] if quote else [])
            payload = build_rewrite_payload(inputs, draft, focus=focus)
            return validate_rewrite_output(json.dumps(data), inputs, payload, draft,
                                           focus=focus, local_qwen=local)["outcome"]

        self.assertEqual(check(comparison), "no_changes")
        self.assertEqual(check("核对文档归属。", "文档"), "needs_check")
        self.assertEqual(check(comparison, "文档", False), "needs_check")
        for reason, quote in [(comparison, "文档"), (comparison, target), ("Rust 待核。", "文档"),
                              ("岗位要求每周至少五天。", "文档"), ("每周最多两天。", "文档"),
                              (comparison.replace("最多", "至少"), None),
                              (comparison.replace("低于", "符合"), None),
                              (comparison + "本人每周五天。", None)]:
            with self.subTest(reason=reason, quote=quote), self.assertRaises(InvalidRewrite):
                check(reason, quote)
        draft.blocks = parse_blocks("原稿承诺每周到岗五天。")
        self.assertEqual(check("请核对原稿。" + comparison, target), "needs_check")
        focus[0]["fact_version_ids"] = []
        with self.assertRaises(InvalidRewrite):
            check(comparison)

    def test_local_rewrite_grounds_numbers_and_separates_actions(self):
        line = "整理 Rust 文档。"
        draft = SimpleNamespace(blocks=parse_blocks(line), jd_version_id=77)
        inputs = replace(self.inputs, job=dict(self.inputs.job, text="Rust；每周至少五天"),
                         facts=(self.inputs.facts[0] | dict(fact_version_id=78, text=line),))
        focus = [dict(requirement=q, jd_quote=q, conclusion=c, fact_version_ids=ids)
                 for q, c, ids in [("Rust", "evidenced", [78]), ("每周至少五天", "insufficient", [])]]
        payload = build_rewrite_payload(inputs, draft, focus=focus)
        schema = local_rewrite_format(payload)["json_schema"]["schema"]
        branches = schema["anyOf"][-1]["properties"]["proposals"]["anyOf"]
        kinds = []
        for branch in branches:
            options = branch["items"]["anyOf"]
            self.assertIn({"$ref": "#/$defs/addition"}, options)
            fields = [v["properties"] for v in options if "properties" in v]
            self.assertEqual(len(fields), 1)
            kinds.extend(fields[0]["kind"]["enum"])
            self.assertNotRegex("借用出勤差距", fields[0]["reason"]["pattern"])
        self.assertCountEqual(kinds, ["modify", "delete"])
        hint = schema["anyOf"][1]["properties"]["hints"]["items"]["properties"]
        self.assertNotRegex("文档 78 项", hint["reason"]["pattern"])
        self.assertNotRegex("文档 ７８ 项", hint["reason"]["pattern"])
        self.assertRegex("核对文档版本。", hint["reason"]["pattern"])

        delete = dict(kind="delete", target_block_id="b1", original_text=line, suggested_text=None,
                      jd_quote="Rust", fact_version_ids=[78], reason="精简文档。", anchor_block_id=None,
                      placement=None, order_after=None)
        edit = delete | dict(kind="modify", suggested_text="整理了 Rust 文档。")

        def check(*items, local=True):
            raw = json.dumps(dict(proposals=items, hints=[], no_changes_reason=None))
            return validate_rewrite_output(raw, inputs, payload, draft, focus=focus, local_qwen=local)

        for pair in ((delete, edit), (edit, delete)):
            with self.assertRaises(InvalidRewrite) as error:
                check(*pair)
            self.assertEqual(error.exception.code, "invalid_target")
        with self.assertRaises(InvalidRewrite) as error:
            check(delete | dict(reason="出勤条件不符。"))
        self.assertEqual(error.exception.code, "invalid_quote")
        self.assertEqual(check(delete)["outcome"], "proposals")
        self.assertEqual(check(delete, edit, local=False)["outcome"], "proposals")

    def test_fully_supported_single_claim_is_bound_to_its_own_evidence(self):
        line = "使用 Rust 完成资料整理。"
        preview = dict(
            blocks=[dict(block_id="m9", text=line)], job=dict(text="要求 Rust、每周至少五天；Ruby 加分。"),
            facts=[dict(fact_version_id=91, text="没有 Ruby 使用经历"),
                   dict(fact_version_id=78, text=line), dict(fact_version_id=80, text="每周最多实习两天")],
            matching_focus=[dict(requirement="Ruby", jd_quote="Ruby 加分", conclusion="gap", fact_version_ids=[91]),
                            dict(requirement="Rust", jd_quote="要求 Rust", conclusion="evidenced", fact_version_ids=[78]),
                            dict(requirement="每周至少五天", jd_quote="每周至少五天", conclusion="gap", fact_version_ids=[80])],
        )

        def branches():
            return local_rewrite_format(preview)["json_schema"]["schema"]["anyOf"]

        keep, edit = [row["properties"] for row in branches()]
        self.assertEqual(keep["proposals"]["maxItems"], 0)
        self.assertEqual(keep["hints"]["maxItems"], 0)
        self.assertEqual(edit["hints"]["maxItems"], 0)
        item = edit["proposals"]["items"]["properties"]
        self.assertEqual(item["kind"]["enum"], ["modify"])
        self.assertEqual(item["target_block_id"]["enum"], ["m9"])
        self.assertEqual(item["fact_version_ids"]["minItems"], 1)
        self.assertEqual(item["fact_version_ids"]["items"]["enum"], [78])
        for rule in (keep["no_changes_reason"], item["reason"]):
            self.assertRegex("Rust 使用场景清晰。", rule["pattern"])
            self.assertNotRegex("Rust 每周五天。", rule["pattern"])
            self.assertNotRegex("Ruby 未使用。", rule["pattern"])
        self.assertRegex("资料整理：使用 Rust 完成。", item["suggested_text"]["pattern"])
        self.assertRegex("将资料整理前置，突出 Rust 的用途。", item["reason"]["pattern"])
        self.assertRegex("原句已写明 Rust 使用场景，与事实一致。", keep["no_changes_reason"]["pattern"])
        for rule in (keep["no_changes_reason"], item["reason"], item["suggested_text"]):
            for text in ("Rust 改进工作流程。", "Rust 提高效率。", "Rust 独立开发。"):
                self.assertNotRegex(text, rule["pattern"])
        self.assertNotRegex("改进 Rust 使用经历的措辞。", item["reason"]["pattern"])
        supported = "使用 Rust 完成资料整理流程改进。"
        preview["blocks"][0]["text"] = preview["facts"][1]["text"] = supported
        retained, modified = [row["properties"] for row in branches()]
        item = modified["proposals"]["items"]["properties"]
        for rule in (retained["no_changes_reason"], item["suggested_text"], item["reason"]):
            self.assertRegex("资料整理流程改进：使用 Rust 完成。", rule["pattern"])
        preview["blocks"][0]["text"] = preview["facts"][1]["text"] = line
        preview["blocks"][0]["text"] += "待核对。"
        self.assertGreater(len(branches()), 2)
        preview["blocks"][0]["text"] = line
        preview["facts"][2]["text"] = "每周最多实习六天"
        self.assertGreater(len(branches()), 2)

    def test_local_prompt_separates_outcomes_without_changing_preview(self):
        payload = build_rewrite_payload(self.inputs, self.draft)
        default = build_rewrite_messages(payload)
        local = build_rewrite_messages(payload, local_qwen=True)
        self.assertEqual(default[1], local[1])
        self.assertEqual(json.loads(local[1]["content"]), payload)
        system = local[0]["content"]
        self.assertEqual(system.count("no_changes_reason=null"), 2)
        self.assertIn("proposals=[]，hints=[]", system)
        self.assertNotIn("40%", system)
        self.assertNotIn("b1", system)

    def test_local_reasons_keep_job_metrics_separate_from_personal_evidence(self):
        inputs = replace(
            self.inputs, job=dict(self.inputs.job, text="每周至少五天"),
            facts=(self.inputs.facts[0] | {"text": "每周最多三天"},),
        )
        payload = build_rewrite_payload(inputs, self.draft)

        def check(reason, hint=False):
            data = {"proposals": [], "no_changes_reason": None if hint else reason,
                    "hints": [{"reason": reason, "jd_quote": inputs.job["text"]}] if hint else []}
            return validate_rewrite_output(json.dumps(data), inputs, payload, self.draft, local_qwen=True)

        for hint in (False, True):
            with self.subTest(hint=hint):
                self.assertEqual(check("本人每周最多三天，岗位每周至少五天。", hint)["outcome"],
                                 "needs_check" if hint else "no_changes")
                self.assertEqual(check("本人每周最多三天未达到岗位每周至少五天的要求。", hint)["outcome"],
                                 "needs_check" if hint else "no_changes")
                for reason in ("本人每周至少五天", "岗位每周至少五天，本人已达到五天", "每周三天且提升了百分之十 10%"):
                    with self.assertRaises(InvalidRewrite) as caught:
                        check(reason, hint)
                    self.assertEqual(caught.exception.code, "invented_metric")

    def test_payload_is_minimal_redacted_and_preview_equals_sent_content(self):
        job = dict(
            self.inputs.job,
            title="数据分析实习生 hr@example.test",
            company="虚构星河 https://private.invalid",
            text=(
                "联系 hr@example.test\n"
                "要求 SQL、每周至少四天；Python 加分。\n"
                "负责微信公众号运营与手机端开发。"
            ),
            link="https://jobs.invalid/7",
            source="fixture",
            source_id="7",
            verified_at=timezone.now(),
        )
        resume = (
            "电话：13800000000\n"
            "使用 SQL 完成校园社团活动数据统计。"
        )
        fact = self.inputs.facts[0]
        inputs = replace(
            self.inputs,
            job=job,
            resume_text=resume,
            facts=(
                fact | {"fact_version_id": 31, "text": SAMPLE_RESUME},
                fact | {"fact_version_id": 32, "text": "邮箱 private@example.test"},
            ),
        )
        draft = SimpleNamespace(
            blocks=[
                {"id": "b1", "text": resume, "revision": 1},
                {"id": "b2", "text": "使用 SQL 完成校园社团活动数据统计。", "revision": 1},
            ],
            jd_version_id=77,
        )
        focus = [{
            "item_id": 9,
            "requirement": "SQL 能力",
            "jd_quote": "要求 SQL、每周至少四天",
            "conclusion": "evidenced",
            "reason": "事实支持",
            "fact_version_ids": [31],
        }]
        payload = build_rewrite_payload(inputs, draft, focus=focus)
        self.assertEqual(set(payload), {"job", "blocks", "facts", "matching_focus"})
        self.assertEqual(set(payload["job"]), {"title", "company", "text"})
        self.assertEqual(set(payload["blocks"][0]), {"block_id", "text"})
        self.assertEqual(set(payload["facts"][0]), {"fact_version_id", "category", "text"})
        self.assertEqual(payload["job"]["title"], "数据分析实习生")
        self.assertEqual(payload["job"]["company"], "虚构星河")
        self.assertIn("负责微信公众号运营与手机端开发。", payload["job"]["text"])
        self.assertIn("使用 SQL 完成校园社团活动数据统计。", payload["blocks"][1]["text"])
        encoded = json.dumps(payload, ensure_ascii=False)
        for forbidden in (
            "hr@example.test",
            "private@example.test",
            "13800000000",
            "https://private.invalid",
            "https://jobs.invalid/7",
            "fixture",
            "source_id",
            "verified_at",
            "resume_version_id",
            "confirmed_at",
            "approval",
            "历史审批",
        ):
            self.assertNotIn(forbidden, encoded)
        self.assertEqual([fact["fact_version_id"] for fact in payload["facts"]], [31])
        messages = build_rewrite_messages(payload)
        self.assertEqual(json.loads(messages[1]["content"]), payload)

    def test_strict_schema_and_no_changes_cannot_be_forged_by_bad_output(self):
        with self.assertRaises(InvalidRewrite) as caught:
            validate_rewrite_output(
                "{broken",
                self.inputs,
                build_rewrite_payload(self.inputs, self.draft),
                self.draft,
            )
        self.assertEqual(caught.exception.code, "invalid_json")

        data = {"proposals": [], "no_changes_reason": None, "hints": []}
        with self.assertRaises(InvalidRewrite) as caught:
            self.validate(data)
        self.assertEqual(caught.exception.code, "missing_no_changes_reason")

        data["no_changes_reason"] = "确实无需修改。"
        data["extra"] = True
        with self.assertRaises(InvalidRewrite) as caught:
            self.validate(data)
        self.assertEqual(caught.exception.code, "invalid_schema")

        data = {"proposals": [], "no_changes_reason": "确实无需修改。", "hints": []}
        validated = self.validate(data)
        self.assertEqual(validated["outcome"], "no_changes")
        self.assertEqual(validated["proposals"], [])

        data["no_changes_reason"] = "效率提升 40% 后无需修改。"
        with self.assertRaises(InvalidRewrite) as caught:
            self.validate(data)
        self.assertEqual(caught.exception.code, "invented_metric")

        data = {
            "proposals": [],
            "no_changes_reason": "无需修改。",
            "hints": [{"reason": "缺少依据", "jd_quote": "要求 SQL"}],
        }
        with self.assertRaises(InvalidRewrite) as caught:
            self.validate(data)
        self.assertEqual(caught.exception.code, "invalid_schema")

    def test_hint_only_ignores_complete_references_to_sent_blocks(self):
        self.draft.blocks += [
            {"id": "b2", "text": ""},  # Present in the draft but omitted from the payload.
            {"id": "ins-12", "text": SAMPLE_RESUME},
            {"id": "m3", "text": SAMPLE_RESUME},
        ]
        hint = {"reason": "", "jd_quote": "每周至少四天"}
        data = {"proposals": [], "no_changes_reason": None, "hints": [hint]}
        for reason in ("当前简历段落(b1)未提及出勤频率", "段落（ins-12）与段落(m3)需核对"):
            hint["reason"] = reason
            result = self.validate(data)
            self.assertEqual(result["outcome"], "needs_check")
            self.assertEqual(result["proposals"], [])
            self.assertIn(reason, result["hints"][0]["message"])

        for reason in (
            "段落(b2)", "段落(b10)", "段落(b01)", "段落(b1", "段落(b1）", "段落(b1x)",
            "段落(x1)", "段落(b1)%", "段落(b1) 天", "段落(b1)X", "段落(b1))",
            "依据(b1)", "段落(b1)及段落(b9)",
            "段落(b1)提升 1%", "段落（b1）每周出勤１天", "段落(b1)每周出勤五天",
        ):
            with self.subTest(reason=reason):
                hint["reason"] = reason
                with self.assertRaises(InvalidRewrite) as caught:
                    self.validate(data)
                self.assertEqual(caught.exception.code, "invented_metric")

        with self.assertRaises(InvalidRewrite) as caught:
            self.validate({"proposals": [], "no_changes_reason": "段落(b1)无需修改", "hints": []})
        self.assertEqual(caught.exception.code, "invented_metric")

    def test_block_reference_does_not_change_which_metrics_are_supported(self):
        fact = dict(self.inputs.facts[0], text="使用 SQL 完成 12 场活动的数据统计。")
        self.inputs = replace(self.inputs, facts=(fact,))
        hint = {"reason": "", "jd_quote": "要求 SQL"}
        data = {"proposals": [], "no_changes_reason": None, "hints": [hint]}
        for reason in (
            "段落(b1)未提及 12 场活动", "段落（活动经历）中有 12 场", "段落(12 场活动)待核实",
        ):
            hint["reason"] = reason
            self.assertIn(reason, self.validate(data)["hints"][0]["message"])

        for reason in (
            "段落(b12)待核实", "段落(b12待核实", "段落b12)待核实", "段落(b12）",
            "段落(m12)", "段落（ins-12）", "段落(b1)及段落(b12)", "段落(b1)未提及 13 场活动",
        ):
            with self.subTest(reason=reason):
                hint["reason"] = reason
                with self.assertRaises(InvalidRewrite) as caught:
                    self.validate(data)
                self.assertEqual(caught.exception.code, "invented_metric")

        self.draft.blocks.append({"id": "b12", "text": ""})
        hint["reason"] = "段落(b12)待核实"
        with self.assertRaises(InvalidRewrite) as caught:
            self.validate(data)
        self.assertEqual(caught.exception.code, "invented_metric")
        self.draft.blocks[-1]["text"] = SAMPLE_RESUME
        self.assertEqual(self.validate(data)["outcome"], "needs_check")

    def test_unselected_fact_references_and_private_output_are_rejected(self):
        fact_id = self.inputs.facts[0]["fact_version_id"]
        base = {
            "kind": "modify",
            "target_block_id": "b1",
            "anchor_block_id": None,
            "placement": None,
            "original_text": SAMPLE_RESUME,
            "suggested_text": SAMPLE_RESUME,
            "reason": "改写表达。",
            "jd_quote": "要求 SQL",
            "fact_version_ids": [fact_id + 999],
            "order_after": None,
        }
        with self.assertRaises(InvalidRewrite) as caught:
            self.validate({"proposals": [base], "no_changes_reason": None, "hints": []})
        self.assertEqual(caught.exception.code, "invalid_fact_reference")

        base["fact_version_ids"] = [fact_id]
        base["suggested_text"] = "使用 SQL 完成统计。电话：13800000000"
        with self.assertRaises(InvalidRewrite) as caught:
            self.validate({"proposals": [base], "no_changes_reason": None, "hints": []})
        self.assertEqual(caught.exception.code, "private_output")

    def test_claim_negatives_become_hints_not_acceptance_ready_proposals(self):
        fact_id = self.inputs.facts[0]["fact_version_id"]
        drafts = []
        for suggestion in (
            "使用 SQL 完成校园社团活动数据统计，将效率提升 40%。",
            "使用 Python 完成校园社团活动数据统计。",
            "负责招聘并管理团队完成校园社团活动数据统计。",
            "独立搭建自动化推荐系统完成校园社团活动数据统计。",
        ):
            drafts.append({
                "kind": "modify",
                "target_block_id": "b1",
                "anchor_block_id": None,
                "placement": None,
                "original_text": SAMPLE_RESUME,
                "suggested_text": suggestion,
                "reason": "优化表达。",
                "jd_quote": "要求 SQL",
                "fact_version_ids": [fact_id],
                "order_after": None,
            })
        data = {"proposals": drafts, "no_changes_reason": None, "hints": []}
        validated = self.validate(data)
        self.assertEqual(validated["outcome"], "needs_check")
        self.assertEqual(validated["proposals"], [])
        self.assertEqual(len(validated["hints"]), 4)
        missing = " ".join(
            " ".join(hint.get("missing", [])) for hint in validated["hints"]
        )
        for word in ("40", "python", "招聘", "管理", "搭建", "推荐"):
            self.assertIn(word, missing.lower())

    def _validate_deletion(self, original, suggestion, *citations):
        self.draft.blocks = parse_blocks(original)
        facts = tuple(
            dict(self.inputs.facts[0], fact_version_id=i, text=text)
            for i, text in enumerate((original, *citations), 1)
        )
        self.inputs = replace(self.inputs, facts=facts)
        proposal = {
            "kind": "modify", "target_block_id": "b1",
            "anchor_block_id": None, "placement": None, "order_after": None,
            "original_text": original, "suggested_text": suggestion,
            "reason": "精简表达。", "jd_quote": "要求 SQL",
            "fact_version_ids": [fact["fact_version_id"] for fact in facts],
        }
        return self.validate({"proposals": [proposal], "no_changes_reason": None, "hints": []})

    def test_negation_deletion_is_demoted_even_when_positive_claim_exists_elsewhere(self):
        result = self._validate_deletion("我不负责项目，我负责客户。", "我负责项目，我负责客户。")
        self.assertEqual(result["outcome"], "needs_check")
        self.assertEqual(result["proposals"], [])
        self.assertIn("否定范围变化 负责", result["hints"][0]["missing"])

    def test_removing_other_person_attribution_requires_same_personal_action_and_object(self):
        original = "使用 SQL 整理报名记录，由同事完成校园社团活动数据统计。"
        suggestion = original.replace("由同事", "")
        positive = "本人完成校园社团活动数据统计。"
        negative = "本人未完成校园社团活动数据统计。"
        for citations in (
            (), (negative,), ("本人完成校园社团活动报名统计。",),
            (positive, negative), (negative, positive), (positive + negative,),
        ):
            with self.subTest(citations=citations):
                result = self._validate_deletion(original, suggestion, *citations)
                self.assertEqual(result["outcome"], "needs_check")
                self.assertEqual(result["proposals"], [])
                self.assertIn("责任归属变化 同事/完成", result["hints"][0]["missing"])
        self.assertEqual(self._validate_deletion(original, suggestion, positive)["outcome"], "proposals")

    def test_denial_is_scoped_to_actor_action_and_object(self):
        original = "由队友核对客户记录。"
        suggestion = "核对客户记录。"
        positive = "本人核对客户记录。"
        for denial in ("我没有核对客户记录。", "本人并未核对客户记录。"):
            with self.subTest(denial=denial):
                facts = [original, positive, denial]
                self.assertTrue(claim_issues(suggestion, facts, original))
                self.assertEqual(claim_issues(original, facts, original), [])
        for unrelated in ("同事未核对客户记录。", "我未管理客户记录。", "我未核对用户记录。"):
            with self.subTest(unrelated=unrelated):
                self.assertEqual(claim_issues(suggestion, [original, unrelated + positive], original), [])

    def test_pure_expression_modify_without_facts_is_allowed_but_add_requires_fact(self):
        modify = {
            "kind": "modify",
            "target_block_id": "b1",
            "anchor_block_id": None,
            "placement": None,
            "original_text": SAMPLE_RESUME,
            "suggested_text": "利用 SQL 完成校园社团活动数据统计。",
            "reason": "仅调整表达，没有新增事实主张。",
            "jd_quote": "要求 SQL",
            "fact_version_ids": [],
            "order_after": None,
        }
        validated = self.validate({
            "proposals": [modify],
            "no_changes_reason": None,
            "hints": [],
        })
        self.assertEqual(validated["outcome"], "proposals")
        self.assertEqual(validated["proposals"][0]["fact_version_ids"], [])

        add = {
            "kind": "add",
            "target_block_id": None,
            "anchor_block_id": "b1",
            "placement": "after",
            "original_text": None,
            "suggested_text": SAMPLE_RESUME,
            "reason": "新增一条记录。",
            "jd_quote": "要求 SQL",
            "fact_version_ids": [],
            "order_after": None,
        }
        validated = self.validate({
            "proposals": [add],
            "no_changes_reason": None,
            "hints": [],
        })
        self.assertEqual(validated["outcome"], "needs_check")
        self.assertEqual(validated["proposals"], [])


class RewriteCase(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.owner = user_model.objects.create_user("rewrite_owner")
        self.other = user_model.objects.create_user("rewrite_other")
        self.client.force_login(self.owner)
        self.config = ModelConfig.objects.create(
            user=self.owner,
            base_url="https://model.invalid/v1",
            model="synthetic-rewrite",
            enabled=True,
        )

        self.source_resume = Resume.objects.create(user=self.owner, title="事实来源")
        self.source_version = self.source_resume.versions.create(
            number=1,
            text="\n".join((SUMMARY, DETAIL, ROSTER)),
        )
        self.f1 = self.make_fact(1, "skill", SUMMARY)
        self.f2 = self.make_fact(2, "contribution", DETAIL)
        self.f3 = self.make_fact(3, "contribution", ROSTER)
        self.facts = (self.f1, self.f2, self.f3)

        self.target_resume = Resume.objects.create(user=self.owner, title="目标简历")
        self.target = self.target_resume.versions.create(number=1, text=BASELINE)
        self.job = Job.objects.create(user=self.owner)
        self.job_version = self.job.versions.create(
            number=1,
            title="合成分析岗",
            company="虚构星河",
            link="",
            text=JD,
            metadata={},
        )
        self.select_facts(self.target, self.job_version, self.facts)
        self.run = self.make_match_run(
            self.target,
            self.job,
            self.job_version,
            self.facts,
            token="match-m1",
        )

    @staticmethod
    def fake_token(prefix="tok"):
        return f"{prefix}-{secrets.token_hex(6)}"

    def make_fact(self, line, category, text):
        fact = Fact.objects.create(
            source=self.source_version,
            origin="local",
            line=line,
        )
        draft = append_version(fact, category, text)
        change_fact(self.owner, fact.pk, draft.pk, "confirm", {})
        return fact.versions.first()

    def select_facts(self, resume, job_version, facts):
        for fact in facts:
            change_fact(
                self.owner,
                fact.fact_id,
                fact.pk,
                "select",
                {"resume": resume.pk, "jd": job_version.pk},
            )

    def make_match_run(self, resume, job, job_version, facts, *, token="", response=None):
        response = response or match_analysis_json(facts[0].pk, facts[1].pk)
        provider = FakeProvider(response)
        selection = SimpleNamespace(
            job_id=job.pk,
            jd_version_id=job_version.pk,
            resume_version_id=resume.pk,
            fact_version_ids=frozenset(fact.pk for fact in facts),
        )
        from matching.inputs import Selection

        run = start_match_run(
            self.owner,
            Selection(
                selection.job_id,
                selection.jd_version_id,
                selection.resume_version_id,
                selection.fact_version_ids,
            ),
            consent=True,
            request_token=token,
            provider_factory=lambda config: provider,
        )
        self.assertEqual(run.status, MatchRun.Status.SUCCEEDED)
        return run

    def rerun_analysis_json(self, fact1_id, fact2_id):
        data = json.loads(match_analysis_json(fact1_id, fact2_id))
        data["items"][2]["requirement"] = "Python 技能加分"
        return json.dumps(data, ensure_ascii=False)

    def resolve_all(self, draft):
        proposals = {
            proposal.kind: proposal for proposal in draft.proposals.all()
        }
        accept_proposal(
            self.owner,
            proposals["modify"].pk,
            request_token=self.fake_token("resolve-modify"),
        )
        for kind in ("add", "delete", "reorder"):
            reject_proposal(
                self.owner,
                proposals[kind].pk,
                request_token=self.fake_token(f"resolve-{kind}"),
            )
        draft.refresh_from_db()
        return proposals

    def visible_proposals(self, draft):
        return list(
            draft.proposals.exclude(
                generation__consent__revoked_at__isnull=False
            ).order_by("position", "pk")
        )

    def make_run_for(self, effect_text, *, job=None, job_version=None, extra_facts=()):
        resume = Resume.objects.create(user=self.owner, title="合成目标")
        version = resume.versions.create(number=1, text=effect_text)
        job = job or self.job
        job_version = job_version or self.job_version
        facts = (*self.facts, *extra_facts)
        self.select_facts(version, job_version, facts)
        run = self.make_match_run(
            version,
            job,
            job_version,
            facts,
            token=self.fake_token("match"),
        )
        return resume, version, run

    def make_draft(self, run=None):
        return get_or_create_draft(self.owner, run or self.run)

    def generate(
        self,
        *,
        draft=None,
        response=None,
        token=None,
        consent=True,
        provider=None,
        expected_scope=None,
    ):
        draft = draft or self.make_draft()
        provider = provider or FakeProvider(
            response or four_proposals_json(self.f1.pk, self.f2.pk, self.f3.pk)
        )
        generation = start_generation(
            self.owner,
            draft.pk,
            consent=consent,
            expected_scope=expected_scope,
            request_token=token or self.fake_token("gen"),
            provider_factory=lambda config: provider,
        )
        return generation, provider, draft


class ConsentGenerationTests(RewriteCase):
    def test_rewrite_consent_is_independent_and_rechecked_on_scope_change(self):
        self.assertTrue(MatchConsent.objects.filter(user=self.owner).exists())
        draft = self.make_draft()
        provider = FakeProvider(four_proposals_json(self.f1.pk, self.f2.pk, self.f3.pk))
        with self.assertRaises(RewriteConsentRequired):
            start_generation(
                self.owner,
                draft.pk,
                consent=False,
                request_token="no-rewrite-consent",
                provider_factory=lambda config: provider,
            )
        self.assertEqual(provider.calls, [])
        self.assertFalse(RewriteConsent.objects.exists())

        before = sync_draft(self.owner, draft)
        scope = before.scope
        generation, provider, _ = self.generate(
            draft=draft,
            response=four_proposals_json(self.f1.pk, self.f2.pk, self.f3.pk),
            token="authorized-generation",
            expected_scope=scope,
        )
        self.assertEqual(generation.status, RewriteGeneration.Status.SUCCEEDED)
        self.assertEqual(len(provider.calls), 1)
        consent = RewriteConsent.objects.get(user=self.owner)
        self.assertEqual(consent.purpose, "岗位事实约束的简历改写提案")
        self.assertNotEqual(consent.purpose, MatchConsent.objects.get(user=self.owner).purpose)
        self.assertTrue(active_rewrite_consent(self.owner, consent.scope))

        stale_provider = FakeProvider(four_proposals_json(self.f1.pk, self.f2.pk, self.f3.pk))
        with self.assertRaises(AuthorizationChanged):
            start_generation(
                self.owner,
                draft.pk,
                consent=False,
                expected_scope="stale-rewrite-scope",
                request_token="stale-scope",
                provider_factory=lambda config: stale_provider,
            )
        self.assertEqual(stale_provider.calls, [])

        self.config.model = "synthetic-rewrite-v2"
        self.config.save(update_fields=["model"])
        second_provider = FakeProvider(four_proposals_json(self.f1.pk, self.f2.pk, self.f3.pk))
        with self.assertRaises(RewriteUnavailable):
            start_generation(
                self.owner,
                draft.pk,
                consent=False,
                expected_scope=scope,
                request_token="changed-recipient",
                provider_factory=lambda config: second_provider,
            )
        self.assertEqual(second_provider.calls, [])

    def test_preview_equals_provider_payload_and_original_body_unchanged(self):
        draft = self.make_draft()
        before = sync_draft(self.owner, draft)
        preview = before.payload
        generation, provider, draft = self.generate(draft=draft)
        self.assertEqual(generation.status, RewriteGeneration.Status.SUCCEEDED)
        self.assertEqual(generation.outcome, RewriteGeneration.Outcome.PROPOSALS)
        self.assertEqual(provider.payloads[0], preview)
        draft.refresh_from_db()
        self.assertEqual(draft.body_version, 1)
        self.assertEqual(draft.body_text, BASELINE)
        self.assertEqual(draft.baseline_text, BASELINE)
        self.assertEqual(draft.proposals.count(), 4)
        self.assertEqual(
            set(draft.proposals.values_list("kind", flat=True)),
            {"modify", "add", "delete", "reorder"},
        )
        self.assertTrue(
            draft.proposals.filter(status=RewriteProposal.Status.PENDING).count() == 4
        )
        modify = draft.proposals.get(kind=RewriteProposal.Kind.MODIFY)
        self.assertEqual(modify.jd_version_id, self.job_version.pk)
        self.assertEqual(modify.jd_quote, "负责数据核对与周报整理")
        self.assertEqual(modify.original_text, SUMMARY)
        self.assertEqual(
            list(modify.evidence.values_list("fact_version_pk", flat=True)),
            [self.f1.pk, self.f2.pk],
        )
        for evidence in modify.evidence.all():
            self.assertTrue(evidence.quote)
            self.assertEqual(evidence.fact_number, evidence.fact_version.number)
        encoded = json.dumps(provider.payloads[0], ensure_ascii=False)
        for forbidden in (
            "https://jobs.invalid",
            "source_id",
            "verified_at",
            "历史审批",
            "approval",
        ):
            self.assertNotIn(forbidden, encoded)

    def test_model_failure_invalid_output_and_save_failure_do_not_overwrite(self):
        draft = self.make_draft()
        good, _, draft = self.generate(draft=draft)
        self.assertEqual(good.status, RewriteGeneration.Status.SUCCEEDED)
        proposal_ids = list(draft.proposals.values_list("pk", flat=True))
        body = draft.body_text
        version = draft.body_version

        failed, _, _ = self.generate(
            draft=draft,
            provider=FakeProvider(error=ProviderError("auth_failed", "模型鉴权失败，请重试。")),
        )
        self.assertEqual(failed.status, RewriteGeneration.Status.FAILED)
        self.assertEqual(failed.error_code, "auth_failed")
        self.assertEqual(list(draft.proposals.values_list("pk", flat=True)), proposal_ids)
        self.assertEqual(draft.body_text, body)
        self.assertEqual(draft.body_version, version)

        invalid, _, _ = self.generate(
            draft=draft,
            provider=FakeProvider("{broken"),
        )
        self.assertEqual(invalid.status, RewriteGeneration.Status.FAILED)
        self.assertEqual(invalid.error_code, "invalid_json")
        self.assertEqual(invalid.outcome, "")
        self.assertNotEqual(invalid.outcome, RewriteGeneration.Outcome.NO_CHANGES)
        self.assertEqual(draft.proposals.count(), 4)

        with patch(
            "rewriting.services.save_rewrite_output",
            side_effect=DatabaseError("secret database detail"),
        ):
            save_failed, _, _ = self.generate(draft=draft)
        self.assertEqual(save_failed.status, RewriteGeneration.Status.FAILED)
        self.assertEqual(save_failed.error_code, "save_failed")
        self.assertNotIn("secret database detail", save_failed.error_message)
        self.assertEqual(draft.proposals.count(), 4)
        self.assertEqual(draft.body_text, body)

    def test_invalid_hint_preserves_report_and_draft(self):
        fact = self.make_fact(4, "contribution", "使用 SQL 完成 12 场活动的数据统计。")
        _, version, run = self.make_run_for(BASELINE, extra_facts=(fact,))
        good, _, draft = self.generate(draft=self.make_draft(run))
        self.assertEqual(good.status, RewriteGeneration.Status.SUCCEEDED)

        def snapshot():
            draft.refresh_from_db()
            run.refresh_from_db()
            version.refresh_from_db()
            return (
                version.text, run.status, list(run.items.values()), list(run.questions.values()),
                draft.body_text, draft.body_version, draft.blocks, list(draft.proposals.values()),
                list(draft.hints.values()),
            )

        before = snapshot()
        for reason in ("段落(b12)待核实", "段落(b12待核实", "段落(b1)提升 1%"):
            with self.subTest(reason=reason):
                response = json.dumps({
                    "proposals": [], "no_changes_reason": None,
                    "hints": [{"reason": reason, "jd_quote": "要求 SQL"}],
                })
                failed, _, _ = self.generate(draft=draft, response=response)
                self.assertEqual(failed.status, RewriteGeneration.Status.FAILED)
                self.assertEqual(failed.error_code, "invented_metric")
                self.assertFalse(failed.hints.exists())
                self.assertFalse(failed.proposals.exists())
                self.assertEqual(snapshot(), before)

    def test_late_response_after_revocation_is_discarded(self):
        draft = self.make_draft()
        response = four_proposals_json(self.f1.pk, self.f2.pk, self.f3.pk)

        def revoke_during_response(before_request):
            revoke_rewrite_consents(self.owner, self.run)

        provider = FakeProvider(response, hook=revoke_during_response)
        generation, _, _ = self.generate(draft=draft, provider=provider)
        self.assertEqual(generation.status, RewriteGeneration.Status.NEEDS_RERUN)
        self.assertEqual(generation.error_code, "authorization_changed")
        self.assertEqual(draft.proposals.count(), 0)

    def test_idempotent_generation_and_actions(self):
        draft = self.make_draft()
        provider = FakeProvider(four_proposals_json(self.f1.pk, self.f2.pk, self.f3.pk))
        first, _, _ = self.generate(draft=draft, provider=provider, token="same-generation")
        second, second_provider, _ = self.generate(
            draft=draft,
            provider=FakeProvider(four_proposals_json(self.f1.pk, self.f2.pk, self.f3.pk)),
            token="same-generation",
        )
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(len(provider.calls), 1)
        self.assertEqual(second_provider.calls, [])
        self.assertEqual(draft.proposals.count(), 4)

        proposal = draft.proposals.get(kind=RewriteProposal.Kind.ADD)
        decision = accept_proposal(
            self.owner,
            proposal.pk,
            request_token="same-accept",
            expected_body_version=1,
        )
        repeated = accept_proposal(
            self.owner,
            proposal.pk,
            request_token="same-accept",
            expected_body_version=1,
        )
        self.assertEqual(decision.pk, repeated.pk)
        draft.refresh_from_db()
        self.assertEqual(draft.body_version, 2)
        self.assertEqual(draft.body_text.count(DETAIL), 1)
        self.assertEqual(
            RewriteDecision.objects.filter(user=self.owner, proposal=proposal).count(),
            1,
        )
        with self.assertRaises(RewriteConflict):
            accept_proposal(
                self.owner,
                draft.proposals.get(kind=RewriteProposal.Kind.MODIFY).pk,
                request_token="stale-page",
                expected_body_version=1,
            )
        another = draft.proposals.get(kind=RewriteProposal.Kind.MODIFY)
        self.assertEqual(another.status, RewriteProposal.Status.PENDING)

    def test_body_change_requires_new_rewrite_consent_for_next_generation(self):
        draft = self.make_draft()
        before = sync_draft(self.owner, draft)
        self.generate(
            draft=draft,
            expected_scope=before.scope,
            token="scope-body-change",
        )
        add = draft.proposals.get(kind=RewriteProposal.Kind.ADD)
        accept_proposal(
            self.owner,
            add.pk,
            request_token="scope-body-change-accept",
            expected_body_version=1,
        )
        after = sync_draft(self.owner, draft)
        self.assertFalse(after.granted)
        self.assertFalse(after.consent_revoked)
        self.assertTrue(after.has_active_consent)
        self.assertNotEqual(before.scope, after.scope)
        untouched = FakeProvider(no_changes_json())
        with self.assertRaises(RewriteConsentRequired):
            start_generation(
                self.owner,
                draft.pk,
                consent=False,
                expected_scope=after.scope,
                request_token="needs-new-scope-consent",
                provider_factory=lambda config: untouched,
            )
        with self.assertRaises(AuthorizationChanged):
            start_generation(
                self.owner,
                draft.pk,
                consent=False,
                expected_scope=before.scope,
                request_token="stale-old-scope",
                provider_factory=lambda config: untouched,
            )
        self.assertEqual(untouched.calls, [])
        generation, used, _ = self.generate(
            draft=draft,
            provider=untouched,
            consent=True,
            expected_scope=after.scope,
            token="reauthorized-after-body-change",
        )
        self.assertEqual(generation.status, RewriteGeneration.Status.SUCCEEDED)
        self.assertEqual(len(used.calls), 1)

    def test_stale_processing_generation_times_out_as_failed_not_no_changes(self):
        draft = self.make_draft()
        generation = RewriteGeneration.objects.create(
            user=self.owner,
            draft=draft,
            match_run=self.run,
            consent_scope="synthetic-scope",
            recipient="synthetic-recipient",
        )
        RewriteGeneration.objects.filter(pk=generation.pk).update(
            started_at=timezone.now() - timedelta(minutes=11)
        )
        sync_draft(self.owner, draft)
        generation.refresh_from_db()
        self.assertEqual(generation.status, RewriteGeneration.Status.FAILED)
        self.assertEqual(generation.error_code, "interrupted")
        self.assertNotEqual(generation.outcome, RewriteGeneration.Outcome.NO_CHANGES)

    def test_same_scope_reauth_creates_new_generation_and_keeps_old_hidden(self):
        draft = self.make_draft()
        self.generate(draft=draft)
        old_proposals = list(draft.proposals.order_by("position"))
        old_consent = RewriteConsent.objects.get(
            user=self.owner, revoked_at__isnull=True
        )
        self.assertTrue(
            all(p.generation.consent_id == old_consent.pk for p in old_proposals)
        )
        revoke_rewrite_consents(self.owner, draft=draft)
        revoked_state = sync_draft(self.owner, draft)
        old_consent.refresh_from_db()
        self.assertIsNotNone(old_consent.revoked_at)
        self.assertTrue(revoked_state.consent_revoked)
        self.assertFalse(revoked_state.has_active_consent)
        self.assertEqual(self.visible_proposals(draft), [])

        new_consent = authorize_rewrite(
            self.owner,
            revoked_state.inputs,
            revoked_state.config,
            self.run,
            draft,
            revoked_state.payload,
            expected_scope=revoked_state.scope,
        )
        self.assertNotEqual(new_consent.pk, old_consent.pk)
        self.assertIsNone(new_consent.revoked_at)
        old_consent.refresh_from_db()
        self.assertIsNotNone(old_consent.revoked_at)
        self.assertEqual(RewriteConsent.objects.filter(user=self.owner).count(), 2)
        reauthorized = sync_draft(self.owner, draft)
        self.assertTrue(reauthorized.granted)
        self.assertTrue(reauthorized.has_active_consent)
        self.assertFalse(reauthorized.consent_revoked)
        self.assertEqual(self.visible_proposals(draft), [])

        old_add = next(p for p in old_proposals if p.kind == RewriteProposal.Kind.ADD)
        with self.assertRaises(RewriteConflict):
            accept_proposal(
                self.owner,
                old_add.pk,
                request_token=self.fake_token("old-consent-accept"),
            )
        with self.assertRaises(RewriteConflict):
            reject_proposal(
                self.owner,
                old_add.pk,
                request_token=self.fake_token("old-consent-reject"),
            )
        draft.refresh_from_db()
        self.assertEqual(draft.body_version, 1)
        self.assertEqual(draft.body_text, BASELINE)

        provider = FakeProvider(
            four_proposals_json(self.f1.pk, self.f2.pk, self.f3.pk)
        )
        generation, _, draft = self.generate(
            draft=draft,
            provider=provider,
            consent=False,
            expected_scope=reauthorized.scope,
            token=self.fake_token("same-scope-regen"),
        )
        self.assertEqual(generation.status, RewriteGeneration.Status.SUCCEEDED)
        self.assertEqual(generation.consent_id, new_consent.pk)
        self.assertEqual(generation.proposal_count, 4)
        self.assertEqual(len(provider.calls), 1)
        visible = self.visible_proposals(draft)
        self.assertEqual(len(visible), 4)
        self.assertTrue(all(p.generation.consent_id == new_consent.pk for p in visible))
        self.assertEqual(
            draft.proposals.filter(
                generation__consent__revoked_at__isnull=False
            ).count(),
            4,
        )
        accept_proposal(
            self.owner,
            visible[0].pk,
            request_token=self.fake_token("new-consent-accept"),
            expected_body_version=1,
        )
        draft.refresh_from_db()
        self.assertEqual(draft.body_version, 2)

    def test_new_m4_scope_generates_identical_proposals_after_revocation(self):
        draft = self.make_draft()
        self.generate(draft=draft)
        revoke_rewrite_consents(self.owner, draft=draft)
        state = sync_draft(self.owner, draft)
        self.assertEqual(self.visible_proposals(draft), [])

        rerun = self.make_match_run(
            self.target,
            self.job,
            self.job_version,
            self.facts,
            token=self.fake_token("m4-rerun-scope"),
        )
        state2 = sync_draft(self.owner, draft)
        draft.refresh_from_db()
        self.assertEqual(draft.source_run_id, rerun.pk)
        self.assertNotEqual(state.scope, state2.scope)
        authorize_rewrite(
            self.owner,
            state2.inputs,
            state2.config,
            rerun,
            draft,
            state2.payload,
            expected_scope=state2.scope,
        )
        provider = FakeProvider(
            four_proposals_json(self.f1.pk, self.f2.pk, self.f3.pk)
        )
        generation, _, draft = self.generate(
            draft=draft,
            provider=provider,
            consent=False,
            expected_scope=state2.scope,
            token=self.fake_token("new-scope-regen"),
        )
        self.assertEqual(generation.status, RewriteGeneration.Status.SUCCEEDED)
        self.assertEqual(generation.proposal_count, 4)
        self.assertEqual(len(provider.calls), 1)
        visible = self.visible_proposals(draft)
        self.assertEqual(len(visible), 4)
        self.assertEqual(
            draft.proposals.filter(
                generation__consent__revoked_at__isnull=False
            ).count(),
            4,
        )
        self.assertIsNone(visible[0].generation.consent.revoked_at)
        accept_proposal(
            self.owner,
            visible[0].pk,
            request_token=self.fake_token("new-scope-accept"),
            expected_body_version=1,
        )

    def test_inflight_generation_does_not_survive_same_scope_reauth(self):
        draft = self.make_draft()

        def revoke_and_reauth(_before_request):
            revoke_rewrite_consents(self.owner, draft=draft)
            current = sync_draft(self.owner, draft)
            authorize_rewrite(
                self.owner,
                current.inputs,
                current.config,
                self.run,
                draft,
                current.payload,
                expected_scope=current.scope,
            )

        provider = FakeProvider(
            four_proposals_json(self.f1.pk, self.f2.pk, self.f3.pk),
            hook=revoke_and_reauth,
        )
        generation, _, draft = self.generate(
            draft=draft,
            provider=provider,
            consent=True,
            token=self.fake_token("inflight-same-scope-reauth"),
        )
        self.assertEqual(generation.status, RewriteGeneration.Status.NEEDS_RERUN)
        self.assertEqual(generation.error_code, "authorization_changed")
        self.assertEqual(self.visible_proposals(draft), [])
        self.assertEqual(
            RewriteConsent.objects.filter(
                user=self.owner, revoked_at__isnull=True
            ).count(),
            1,
        )

    def test_consent_field_scope_matches_actual_payload_and_page(self):
        draft = self.make_draft()
        state = sync_draft(self.owner, draft)
        payload = state.payload
        self.assertEqual(set(payload), {"job", "blocks", "facts", "matching_focus"})
        self.assertEqual(set(payload["job"]), {"title", "company", "text"})
        self.assertEqual(set(payload["blocks"][0]), {"block_id", "text"})
        self.assertEqual(
            set(payload["facts"][0]), {"fact_version_id", "category", "text"}
        )
        self.assertEqual(
            set(payload["matching_focus"][0]),
            {
                "item_id",
                "requirement",
                "jd_quote",
                "conclusion",
                "reason",
                "fact_version_ids",
            },
        )
        field_tokens = (
            "job.title",
            "job.company",
            "job.text",
            "blocks[].block_id",
            "blocks[].text",
            "facts[].fact_version_id",
            "facts[].category",
            "facts[].text",
            "matching_focus[].item_id",
            "matching_focus[].requirement",
            "matching_focus[].jd_quote",
            "matching_focus[].conclusion",
            "matching_focus[].reason",
            "matching_focus[].fact_version_ids",
        )
        for token in field_tokens:
            self.assertIn(token, REWRITE_FIELDS)
        self.assertIn("结论", REWRITE_FIELDS)
        self.assertIn("理由", REWRITE_FIELDS)
        self.assertEqual(state.field_scope, REWRITE_FIELDS)
        page = self.client.get(
            reverse("rewriting:workbench", args=[self.run.pk])
        ).content.decode()
        for token in field_tokens:
            self.assertIn(token, page)


class DeleteSourceTests(RewriteCase):
    def setUp(self):
        super().setUp()
        self.draft = self.make_draft()
        self.support = self.run.items.get(conclusion="evidenced")
        self.other_item = self.run.items.get(conclusion="experience_not_expressed")
        self.sample = json.loads(four_proposals_json(self.f1.pk, self.f2.pk, self.f3.pk))["proposals"]
        self.delete = self.sample[2] | {
            "target_block_id": "b1", "original_text": SUMMARY, "reason": "精简表述。",
            "jd_quote": self.support.jd_quote, "fact_version_ids": [self.f1.pk],
        }

    def generate_deletes(self, *proposals, hints=()):
        response = json.dumps(dict(proposals=proposals, hints=hints, no_changes_reason=None))
        generation, provider, _ = self.generate(draft=self.draft, response=response)
        self.assertEqual(len(provider.calls), 1)
        return generation

    def test_wrong_source_rejects_whole_batch_and_preserves_approval(self):
        self.generate(draft=self.draft, response=no_changes_json())
        approval = grant_approval(self.owner, self.draft.pk)
        before = self.draft.content_hash
        for quote, ids in (
            ("每周至少四天", []), (self.other_item.jd_quote, [self.f2.pk]),
            (self.other_item.jd_quote, [self.f1.pk]), (self.support.jd_quote, [self.f2.pk]),
            (self.support.jd_quote, [self.f1.pk, self.f2.pk]),
        ):
            with self.subTest(quote=quote, ids=ids):
                wrong = self.delete | dict(jd_quote=quote, fact_version_ids=ids)
                generation = self.generate_deletes(
                    self.sample[0], wrong, hints=[dict(jd_quote=quote, reason="请核对。")],
                )
                self.assertEqual(generation.status, RewriteGeneration.Status.FAILED)
                self.assertEqual(generation.error_code, "invalid_fact_reference")
                self.assertFalse(generation.outcome)
                self.assertFalse(self.draft.proposals.exists())
                self.assertFalse(self.draft.hints.exists())
                self.assertFalse(RewriteEvidence.objects.exists())
                self.draft.refresh_from_db()
                self.assertEqual((self.draft.content_hash, self.draft.body_version), (before, 1))
                self.assertEqual(current_approval(self.owner, self.draft).pk, approval.pk)

    def test_supported_editorial_and_unsupported_deletes_can_be_accepted(self):
        for proposal in (self.delete, self.delete | dict(fact_version_ids=[]), self.sample[2]):
            with self.subTest(block=proposal["target_block_id"], ids=proposal["fact_version_ids"]):
                generation = self.generate_deletes(proposal)
                self.assertEqual(generation.status, RewriteGeneration.Status.SUCCEEDED)
                saved = generation.proposals.get()
                self.assertEqual(saved.matching_item.jd_quote, proposal["jd_quote"])
                self.assertEqual(list(saved.evidence.values_list("fact_version_pk", flat=True)),
                                 proposal["fact_version_ids"])
                accept_proposal(self.owner, saved.pk, request_token=self.fake_token())
                self.draft.refresh_from_db()
                self.assertNotIn(proposal["original_text"], self.draft.body_text)
                undo_acceptance(self.owner, saved.pk, request_token=self.fake_token())
                self.draft.refresh_from_db()
                self.assertEqual(self.draft.body_text, BASELINE)

    def test_old_pending_delete_cannot_remove_supported_block(self):
        generation = self.generate_deletes(self.sample[2])
        # A pre-fix row could pair an unrelated report item with this exact original.
        generation.proposals.update(target_block_id="b1", original_text=SUMMARY)
        saved = generation.proposals.get()
        with self.assertRaises(RewriteConflict):
            accept_proposal(self.owner, saved.pk, request_token=self.fake_token())
        saved.refresh_from_db()
        self.draft.refresh_from_db()
        self.assertEqual(saved.status, RewriteProposal.Status.NEEDS_REVIEW)
        self.assertFalse(saved.decisions.exists())
        self.assertEqual((self.draft.body_text, self.draft.body_version), (BASELINE, 1))
        self.assertTrue(approval_blockers(self.owner, self.draft))

    def test_accept_rechecks_saved_versions_even_after_clean_sync(self):
        saved = self.generate_deletes(self.delete).proposals.get()
        state = sync_draft(self.owner, self.draft)
        # Simulate an older pre-check. The locked read must reject a selected but unrelated version.
        saved.evidence.update(fact_id=self.f2.fact_id, fact_version=self.f2,
                              fact_version_pk=self.f2.pk, quote=self.f2.text)
        with patch("rewriting.services.sync_draft", return_value=state), self.assertRaises(RewriteConflict):
            accept_proposal(self.owner, saved.pk, request_token=self.fake_token())
        saved.refresh_from_db()
        self.draft.refresh_from_db()
        self.assertEqual(saved.status, RewriteProposal.Status.NEEDS_REVIEW)
        self.assertFalse(saved.decisions.exists())
        self.assertEqual((self.draft.body_text, self.draft.body_version), (BASELINE, 1))


class OperationsTests(RewriteCase):
    def test_accept_reject_undo_and_edit_accept_are_atomic_and_traceable(self):
        draft = self.make_draft()
        generation, _, draft = self.generate(draft=draft)
        modify = draft.proposals.get(kind=RewriteProposal.Kind.MODIFY)
        add = draft.proposals.get(kind=RewriteProposal.Kind.ADD)
        delete = draft.proposals.get(kind=RewriteProposal.Kind.DELETE)
        reorder = draft.proposals.get(kind=RewriteProposal.Kind.REORDER)

        accepted = accept_proposal(
            self.owner,
            modify.pk,
            request_token="accept-modify",
            expected_body_version=1,
        )
        self.assertEqual(accepted.action, RewriteDecision.Action.ACCEPT)
        modify.refresh_from_db()
        draft.refresh_from_db()
        self.assertEqual(modify.status, RewriteProposal.Status.ACCEPTED)
        self.assertEqual(draft.body_version, 2)
        self.assertIn("核对重复报名记录", draft.body_text)

        rejected = reject_proposal(
            self.owner,
            delete.pk,
            request_token="reject-delete",
            expected_body_version=2,
        )
        draft.refresh_from_db()
        self.assertEqual(draft.body_version, 2)
        self.assertEqual(draft.body_text.count(EXTRA), 1)
        delete.refresh_from_db()
        self.assertEqual(delete.status, RewriteProposal.Status.REJECTED)

        undone = undo_rejection(
            self.owner,
            delete.pk,
            request_token="undo-delete-reject",
            expected_body_version=2,
        )
        delete.refresh_from_db()
        draft.refresh_from_db()
        self.assertEqual(undone.action, RewriteDecision.Action.UNDO_REJECT)
        self.assertEqual(delete.status, RewriteProposal.Status.PENDING)
        self.assertEqual(draft.body_version, 2)
        self.assertIn("核对重复报名记录", draft.body_text)

        edited = accept_proposal(
            self.owner,
            add.pk,
            edited_text=DETAIL,
            request_token="edit-accept-add",
            expected_body_version=2,
        )
        add.refresh_from_db()
        draft.refresh_from_db()
        self.assertEqual(edited.action, RewriteDecision.Action.EDIT_ACCEPT)
        self.assertTrue(edited.edited)
        self.assertEqual(edited.submitted_text, DETAIL)
        self.assertEqual(add.suggested_text, DETAIL)
        self.assertEqual(add.status, RewriteProposal.Status.ACCEPTED)
        self.assertEqual(draft.body_version, 3)
        self.assertGreaterEqual(draft.body_text.count(DETAIL), 1)

        with self.assertRaises(RewriteValidationError):
            accept_proposal(
                self.owner,
                reorder.pk,
                edited_text="不能编辑排序",
                request_token="edit-reorder",
            )
        reorder.refresh_from_db()
        self.assertEqual(reorder.status, RewriteProposal.Status.PENDING)

    def test_edited_accept_blocks_new_metric_tool_and_duty(self):
        draft = self.make_draft()
        self.generate(draft=draft)
        modify = draft.proposals.get(kind=RewriteProposal.Kind.MODIFY)
        for text in (
            "使用 SQL 完成校园社团活动数据统计，将效率提升 40%。",
            "使用 Python 完成校园社团活动数据统计。",
            "负责招聘并管理团队完成校园社团活动数据统计。",
        ):
            with self.subTest(text=text), self.assertRaises(RewriteValidationError):
                accept_proposal(
                    self.owner,
                    modify.pk,
                    edited_text=text,
                    request_token=self.fake_token("bad-edit"),
                )
        modify.refresh_from_db()
        draft.refresh_from_db()
        self.assertEqual(modify.status, RewriteProposal.Status.PENDING)
        self.assertEqual(draft.body_version, 1)
        self.assertEqual(draft.body_text, BASELINE)
        self.assertFalse(
            RewriteDecision.objects.filter(proposal=modify).exists()
        )

    def test_plain_accept_rechecks_add_evidence_and_private_output(self):
        draft = self.make_draft()
        self.generate(draft=draft)
        add = draft.proposals.get(kind=RewriteProposal.Kind.ADD)
        add.evidence.all().delete()
        with self.assertRaises(RewriteValidationError):
            accept_proposal(
                self.owner,
                add.pk,
                request_token=self.fake_token("add-without-evidence"),
            )
        add.refresh_from_db()
        draft.refresh_from_db()
        self.assertEqual(add.status, RewriteProposal.Status.PENDING)
        self.assertEqual(draft.body_version, 1)

        _, _, run2 = self.make_run_for(BASELINE)
        draft2 = self.make_draft(run2)
        self.generate(draft=draft2)
        add2 = draft2.proposals.get(kind=RewriteProposal.Kind.ADD)
        add2.suggested_text = DETAIL + " 电话：13800000000"
        add2.save(update_fields=["suggested_text"])
        with self.assertRaises(RewriteValidationError):
            accept_proposal(
                self.owner,
                add2.pk,
                request_token=self.fake_token("add-private-output"),
            )
        add2.refresh_from_db()
        draft2.refresh_from_db()
        self.assertEqual(add2.status, RewriteProposal.Status.PENDING)
        self.assertEqual(draft2.body_version, 1)

    def test_same_block_multiple_accepted_rewrites_undo_does_not_clobber_other(self):
        combined = SUMMARY + ROSTER
        resume, version, run = self.make_run_for(f"{combined}\n{EXTRA}")
        draft = self.make_draft(run)
        response = same_block_proposals_json(self.f1.pk, self.f2.pk, self.f3.pk)
        generation, _, draft = self.generate(draft=draft, response=response)
        self.assertEqual(generation.status, RewriteGeneration.Status.SUCCEEDED)
        proposals = list(draft.proposals.order_by("position"))
        self.assertEqual(len(proposals), 2)
        self.assertEqual({proposal.target_block_id for proposal in proposals}, {"b1"})

        accept_proposal(self.owner, proposals[0].pk, request_token="same-1")
        accept_proposal(self.owner, proposals[1].pk, request_token="same-2")
        draft.refresh_from_db()
        self.assertEqual(draft.body_version, 3)
        first_suggestion = proposals[0].suggested_text
        second_suggestion = proposals[1].suggested_text
        self.assertIn(first_suggestion, draft.body_text)
        self.assertIn(second_suggestion, draft.body_text)

        undo_acceptance(self.owner, proposals[0].pk, request_token="undo-same-1")
        proposals[0].refresh_from_db()
        proposals[1].refresh_from_db()
        draft.refresh_from_db()
        self.assertEqual(draft.body_version, 4)
        self.assertNotIn(first_suggestion, draft.body_text)
        self.assertIn(second_suggestion, draft.body_text)
        self.assertIn(SUMMARY, draft.body_text)
        self.assertEqual(proposals[0].status, RewriteProposal.Status.PENDING)
        self.assertEqual(proposals[1].status, RewriteProposal.Status.ACCEPTED)

    def test_undo_unsafe_overlap_refuses_to_overwrite_later_change(self):
        blocks = [
            {"id": "b1", "text": SUMMARY, "revision": 1}
        ]
        first, effect = apply_modify(blocks, "b1", "使用 SQL", "利用 SQL")
        second, _ = apply_modify(
            first,
            "b1",
            "利用 SQL 完成校园",
            "利用 SQL 完整完成校园",
        )
        with self.assertRaises(BlockConflict):
            undo_modify(second, effect)
        self.assertEqual(second[0]["text"], "利用 SQL 完整完成校园社团活动数据统计。")

    def test_accept_modify_then_reject_and_undo_same_block_delete(self):
        _, _, run = self.make_run_for(SUMMARY)
        draft = self.make_draft(run)
        response = json.dumps({
            "proposals": [
                {
                    "kind": "modify",
                    "target_block_id": "b1",
                    "anchor_block_id": None,
                    "placement": None,
                    "original_text": SUMMARY,
                    "suggested_text": "使用 SQL 完成校园社团活动数据统计并核对重复报名记录。",
                    "reason": "把已确认的核对经历写入首段。",
                    "jd_quote": "负责数据核对与周报整理",
                    "fact_version_ids": [self.f1.pk, self.f2.pk],
                    "order_after": None,
                },
                {
                    "kind": "delete",
                    "target_block_id": "b1",
                    "anchor_block_id": None,
                    "placement": None,
                    "original_text": SUMMARY,
                    "suggested_text": None,
                    "reason": "精简该段表述。",
                    "jd_quote": "要求 SQL、每周至少四天",
                    "fact_version_ids": [],
                    "order_after": None,
                },
            ],
            "no_changes_reason": None,
            "hints": [],
        }, ensure_ascii=False)
        generation, _, draft = self.generate(
            draft=draft,
            response=response,
            token=self.fake_token("same-block-delete-gen"),
        )
        self.assertEqual(generation.status, RewriteGeneration.Status.SUCCEEDED)
        modify = draft.proposals.get(kind=RewriteProposal.Kind.MODIFY)
        delete = draft.proposals.get(kind=RewriteProposal.Kind.DELETE)
        accept_proposal(
            self.owner,
            modify.pk,
            request_token=self.fake_token("same-block-modify-accept"),
            expected_body_version=1,
        )
        draft.refresh_from_db()
        self.assertEqual(draft.body_version, 2)
        saved_body = draft.body_text
        reject_proposal(
            self.owner,
            delete.pk,
            request_token=self.fake_token("same-block-delete-reject"),
            expected_body_version=2,
        )
        delete.refresh_from_db()
        self.assertEqual(delete.status, RewriteProposal.Status.REJECTED)
        self.assertEqual(delete.status_before_reject, RewriteProposal.Status.NEEDS_REVIEW)
        undo_rejection(
            self.owner,
            delete.pk,
            request_token=self.fake_token("same-block-delete-undo"),
            expected_body_version=2,
        )
        delete.refresh_from_db()
        draft.refresh_from_db()
        self.assertEqual(delete.status, RewriteProposal.Status.NEEDS_REVIEW)
        self.assertIn("待删除段落已变化", delete.affected_reason)
        self.assertEqual(draft.body_text, saved_body)
        self.assertEqual(draft.body_version, 2)
        self.assertEqual(draft.state, RewriteDraft.State.NEEDS_REVIEW)
        with self.assertRaises(RewriteConflict):
            accept_proposal(
                self.owner,
                delete.pk,
                request_token=self.fake_token("same-block-delete-retry"),
                expected_body_version=2,
            )
        self.assertEqual(draft.body_text, saved_body)

    def test_reject_does_not_change_body_and_cannot_skip_accepted_undo(self):
        draft = self.make_draft()
        self.generate(draft=draft)
        modify = draft.proposals.get(kind=RewriteProposal.Kind.MODIFY)
        add = draft.proposals.get(kind=RewriteProposal.Kind.ADD)
        accept_proposal(self.owner, modify.pk, request_token="accept-for-reject")
        with self.assertRaises(RewriteConflict):
            reject_proposal(self.owner, modify.pk, request_token="reject-accepted")
        draft.refresh_from_db()
        original_body = draft.body_text
        original_version = draft.body_version
        reject_proposal(self.owner, add.pk, request_token="reject-add")
        draft.refresh_from_db()
        self.assertEqual(draft.body_text, original_body)
        self.assertEqual(draft.body_version, original_version)

    def test_undo_reorder_after_later_body_edit_refuses_without_clobbering(self):
        draft = self.make_draft()
        self.generate(draft=draft)
        reorder = draft.proposals.get(kind=RewriteProposal.Kind.REORDER)
        accept_proposal(
            self.owner,
            reorder.pk,
            request_token="accept-reorder-before-edit",
            expected_body_version=1,
        )
        draft.refresh_from_db()
        edit_draft_text(
            self.owner,
            draft.pk,
            draft.body_text + "\n后续手工补充。",
            expected_body_version=draft.body_version,
            request_token="edit-after-reorder",
        )
        draft.refresh_from_db()
        body = draft.body_text
        version = draft.body_version
        with self.assertRaises(RewriteConflict):
            undo_acceptance(
                self.owner,
                reorder.pk,
                request_token="undo-reorder-after-edit",
                expected_body_version=version,
            )
        draft.refresh_from_db()
        reorder.refresh_from_db()
        self.assertEqual(draft.body_text, body)
        self.assertEqual(draft.body_version, version)
        self.assertEqual(reorder.status, RewriteProposal.Status.ACCEPTED)


class InvalidationTests(RewriteCase):
    def test_jd_revision_hides_old_link_and_marks_proposals_for_review(self):
        draft = self.make_draft()
        self.generate(draft=draft)
        modify = draft.proposals.get(kind=RewriteProposal.Kind.MODIFY)
        accept_proposal(
            self.owner,
            modify.pk,
            request_token="jd-revision-accept",
            expected_body_version=1,
        )
        draft.refresh_from_db()
        saved_body = draft.body_text
        saved_version = draft.body_version

        self.job.versions.create(
            number=2,
            title="合成分析岗（更新）",
            company="虚构星河",
            link="",
            text=JD + "\n新增要求：熟悉看板。",
            metadata={},
        )
        state = sync_draft(self.owner, draft)
        self.assertFalse(state.visible)
        self.assertEqual(state.reason, "jd_changed")
        draft.refresh_from_db()
        self.assertEqual(draft.body_text, saved_body)
        self.assertEqual(draft.body_version, saved_version)
        self.assertEqual(
            draft.proposals.exclude(status=RewriteProposal.Status.NEEDS_REVIEW).count(),
            0,
        )

        modify.refresh_from_db()
        with self.assertRaises(RewriteConflict):
            accept_proposal(
                self.owner,
                modify.pk,
                request_token="accept-after-jd-change",
                expected_body_version=saved_version,
            )
        page = self.client.get(reverse("rewriting:workbench", args=[self.run.pk]))
        self.assertContains(page, "改写工作台已失效")
        self.assertNotContains(page, "核对重复报名记录")
        self.assertNotContains(page, SUMMARY)

    def test_fact_version_change_invalidates_only_affected_proposals(self):
        draft = self.make_draft()
        self.generate(draft=draft)
        proposals = {p.kind: p for p in draft.proposals.all()}
        accept_proposal(
            self.owner,
            proposals["modify"].pk,
            request_token="fact-change-modify",
            expected_body_version=1,
        )
        reject_proposal(
            self.owner,
            proposals["delete"].pk,
            request_token="fact-change-delete",
        )
        draft.refresh_from_db()
        saved_body = draft.body_text
        saved_version = draft.body_version

        change_fact(
            self.owner,
            self.f1.fact_id,
            self.f1.pk,
            "edit",
            {"category": "skill", "text": "使用 SQL 完成统计并核对报名记录。"},
        )
        state = sync_draft(self.owner, draft)
        self.assertTrue(state.visible)
        self.assertIsNone(state.payload)
        self.assertTrue(state.payload_error)
        self.assertFalse(state.granted)

        for kind in ("modify", "add", "delete", "reorder"):
            proposals[kind].refresh_from_db()
        self.assertEqual(proposals["modify"].status, RewriteProposal.Status.NEEDS_REVIEW)
        self.assertEqual(proposals["add"].status, RewriteProposal.Status.PENDING)
        self.assertEqual(proposals["delete"].status, RewriteProposal.Status.REJECTED)
        self.assertEqual(proposals["reorder"].status, RewriteProposal.Status.PENDING)
        draft.refresh_from_db()
        self.assertEqual(draft.body_text, saved_body)
        self.assertEqual(draft.body_version, saved_version)
        self.assertEqual(draft.state, RewriteDraft.State.NEEDS_REVIEW)

        with self.assertRaises(RewriteConflict):
            accept_proposal(
                self.owner,
                proposals["modify"].pk,
                request_token="stale-fact-accept",
                expected_body_version=saved_version,
            )
        self.assertEqual(
            draft.proposals.get(pk=proposals["modify"].pk).status,
            RewriteProposal.Status.NEEDS_REVIEW,
        )
        self.assertEqual(draft.proposals.get(pk=proposals["modify"].pk).decisions.count(), 1)

        accept_proposal(
            self.owner,
            proposals["add"].pk,
            request_token="unaffected-add-accept",
            expected_body_version=saved_version,
        )
        draft.refresh_from_db()
        self.assertEqual(draft.body_version, saved_version + 1)
        self.assertIn(DETAIL, draft.body_text)
        proposals["delete"].refresh_from_db()
        self.assertEqual(proposals["delete"].status, RewriteProposal.Status.REJECTED)

    def test_removing_fact_selection_only_invalidates_citing_proposals(self):
        draft = self.make_draft()
        self.generate(draft=draft)
        selection = FactSelection.objects.get(
            version=self.f1,
            resume=self.target,
            jd=self.job_version,
        )
        change_fact(
            self.owner,
            self.f1.fact_id,
            self.f1.pk,
            "remove",
            {"reference": selection.pk},
        )
        sync_draft(self.owner, draft)
        statuses = dict(draft.proposals.values_list("kind", "status"))
        self.assertEqual(statuses["modify"], RewriteProposal.Status.NEEDS_REVIEW)
        self.assertEqual(statuses["add"], RewriteProposal.Status.PENDING)
        self.assertEqual(statuses["delete"], RewriteProposal.Status.PENDING)
        self.assertEqual(statuses["reorder"], RewriteProposal.Status.PENDING)

    def test_m4_rerun_rebinds_and_invalidates_only_changed_matching_basis(self):
        draft = self.make_draft()
        self.generate(draft=draft)
        proposals = {p.kind: p for p in draft.proposals.all()}
        accept_proposal(
            self.owner,
            proposals["reorder"].pk,
            request_token="rerun-reorder",
            expected_body_version=1,
        )

        new_run = self.make_match_run(
            self.target,
            self.job,
            self.job_version,
            self.facts,
            token=self.fake_token("match-rerun"),
            response=self.rerun_analysis_json(self.f1.pk, self.f2.pk),
        )
        self.assertGreater(new_run.pk, self.run.pk)
        state = sync_draft(self.owner, draft)
        self.assertTrue(state.visible)
        draft.refresh_from_db()
        self.assertEqual(draft.source_run_id, new_run.pk)
        for kind in ("modify", "add", "delete", "reorder"):
            proposals[kind].refresh_from_db()
        self.assertEqual(proposals["reorder"].status, RewriteProposal.Status.ACCEPTED)
        self.assertEqual(proposals["modify"].status, RewriteProposal.Status.PENDING)
        self.assertEqual(proposals["add"].status, RewriteProposal.Status.PENDING)
        self.assertEqual(proposals["delete"].status, RewriteProposal.Status.NEEDS_REVIEW)
        self.assertEqual(draft.state, RewriteDraft.State.NEEDS_REVIEW)

        old_link = self.client.get(reverse("rewriting:workbench", args=[self.run.pk]))
        self.assertRedirects(
            old_link,
            reverse("rewriting:workbench", args=[new_run.pk]),
            fetch_redirect_response=False,
        )
        accept_proposal(
            self.owner,
            proposals["modify"].pk,
            request_token="rerun-unaffected-modify",
            expected_body_version=2,
        )
        draft.refresh_from_db()
        self.assertEqual(draft.body_version, 3)

    def test_m4_revocation_and_model_change_hide_and_block_old_results(self):
        draft = self.make_draft()
        self.generate(draft=draft)
        modify = draft.proposals.get(kind=RewriteProposal.Kind.MODIFY)
        revoke_match_consents(self.owner)
        state = sync_draft(self.owner, draft)
        self.assertFalse(state.visible)
        self.assertEqual(state.reason, "consent_revoked")
        self.assertTrue(
            RewriteConsent.objects.filter(
                user=self.owner, revoked_at__isnull=False
            ).exists()
        )
        with self.assertRaises(RewriteConflict):
            accept_proposal(
                self.owner,
                modify.pk,
                request_token="accept-after-m4-revoke",
            )
        page = self.client.get(reverse("rewriting:workbench", args=[self.run.pk]))
        self.assertContains(page, "改写工作台已失效")
        self.assertNotContains(page, "核对重复报名记录")

    def test_model_change_invalidates_old_results_before_next_generation(self):
        draft = self.make_draft()
        self.generate(draft=draft)
        modify = draft.proposals.get(kind=RewriteProposal.Kind.MODIFY)
        self.config.model = "synthetic-rewrite-v2"
        self.config.save(update_fields=["model"])
        state = sync_draft(self.owner, draft)
        self.assertFalse(state.visible)
        self.assertEqual(state.reason, "authorization_changed")
        with self.assertRaises(RewriteConflict):
            accept_proposal(
                self.owner,
                modify.pk,
                request_token="accept-after-model-change",
            )
        page = self.client.get(reverse("rewriting:workbench", args=[self.run.pk]))
        self.assertContains(page, "改写工作台已失效")
        self.assertNotContains(page, "核对重复报名记录")

    def test_revoking_rewrite_consent_hides_and_blocks_until_reauthorized(self):
        draft = self.make_draft()
        provider = FakeProvider(four_proposals_json(self.f1.pk, self.f2.pk, self.f3.pk))
        self.generate(draft=draft, provider=provider)
        add = draft.proposals.get(kind=RewriteProposal.Kind.ADD)
        revoke_rewrite_consents(self.owner, self.run)
        state = sync_draft(self.owner, draft)
        self.assertTrue(state.visible)
        self.assertFalse(state.granted)
        self.assertTrue(state.consent_revoked)
        with self.assertRaises(RewriteConflict):
            accept_proposal(
                self.owner,
                add.pk,
                request_token="accept-after-rewrite-revoke",
            )
        with self.assertRaises(RewriteConsentRequired):
            start_generation(
                self.owner,
                draft.pk,
                consent=False,
                request_token="generate-after-revoke",
                provider_factory=lambda config: FakeProvider(no_changes_json()),
            )
        self.assertEqual(len(provider.calls), 1)

        authorize_rewrite(
            self.owner,
            state.inputs,
            state.config,
            self.run,
            draft,
            state.payload,
            expected_scope=state.scope,
        )
        state_after = sync_draft(self.owner, draft)
        self.assertTrue(state_after.granted)
        self.assertFalse(state_after.consent_revoked)
        after_provider = FakeProvider(no_changes_json())
        generation, _, _ = self.generate(
            draft=draft,
            provider=after_provider,
            token="generate-after-reauthorize",
        )
        self.assertEqual(generation.status, RewriteGeneration.Status.SUCCEEDED)
        self.assertEqual(len(after_provider.calls), 1)

    def test_reauthorization_after_body_change_hides_revoked_proposals_only(self):
        draft = self.make_draft()
        provider = FakeProvider(four_proposals_json(self.f1.pk, self.f2.pk, self.f3.pk))
        self.generate(draft=draft, provider=provider)
        add = draft.proposals.get(kind=RewriteProposal.Kind.ADD)
        accept_proposal(
            self.owner,
            add.pk,
            request_token=self.fake_token("accept-before-revoke"),
            expected_body_version=1,
        )
        draft.refresh_from_db()
        self.assertEqual(draft.body_version, 2)

        revoke_rewrite_consents(self.owner, self.run)
        state = sync_draft(self.owner, draft)
        self.assertTrue(state.visible)
        self.assertTrue(state.consent_revoked)
        self.assertFalse(state.has_active_consent)
        url = reverse("rewriting:workbench", args=[self.run.pk])
        locked = self.client.get(url)
        self.assertContains(locked, "旧提案与草稿正文暂不展示")
        self.assertNotContains(locked, 'id="draft"')
        self.assertNotContains(
            locked,
            "使用 SQL 完成校园社团活动数据统计并核对重复报名记录。",
        )

        authorize_rewrite(
            self.owner,
            state.inputs,
            state.config,
            self.run,
            draft,
            state.payload,
            expected_scope=state.scope,
        )
        reauthorized = sync_draft(self.owner, draft)
        self.assertTrue(reauthorized.granted)
        self.assertFalse(reauthorized.consent_revoked)
        self.assertTrue(reauthorized.has_active_consent)
        page = self.client.get(url)
        self.assertNotContains(page, "旧提案与草稿正文暂不展示")
        self.assertContains(page, 'id="draft"')
        self.assertNotContains(
            page,
            "使用 SQL 完成校园社团活动数据统计并核对重复报名记录。",
        )
        self.assertContains(page, DETAIL)
        self.assertContains(page, "尚未生成提案")

        new_response = json.dumps({
            "proposals": [{
                "kind": "modify",
                "target_block_id": "b1",
                "anchor_block_id": None,
                "placement": None,
                "original_text": SUMMARY,
                "suggested_text": "利用 SQL 完成校园社团活动数据统计。",
                "reason": "仅调整表达，不新增事实主张。",
                "jd_quote": "要求 SQL、每周至少四天",
                "fact_version_ids": [],
                "order_after": None,
            }],
            "no_changes_reason": None,
            "hints": [],
        }, ensure_ascii=False)
        new_provider = FakeProvider(new_response)
        generation, _, _ = self.generate(
            draft=draft,
            provider=new_provider,
            token=self.fake_token("new-scope-generation"),
        )
        self.assertEqual(
            generation.status,
            RewriteGeneration.Status.SUCCEEDED,
            (generation.error_code, generation.error_message),
        )
        self.assertEqual(len(new_provider.calls), 1)
        new_proposal = draft.proposals.order_by("-pk").first()
        self.assertEqual(new_proposal.generation_id, generation.pk)
        self.assertEqual(new_proposal.status, RewriteProposal.Status.PENDING)
        page = self.client.get(url)
        self.assertContains(page, "利用 SQL 完成校园社团活动数据统计。")
        self.assertNotContains(
            page,
            "使用 SQL 完成校园社团活动数据统计并核对重复报名记录。",
        )
        accept_proposal(
            self.owner,
            new_proposal.pk,
            request_token=self.fake_token("accept-new-scope"),
            expected_body_version=draft.body_version,
        )
        draft.refresh_from_db()
        self.assertIn("利用 SQL 完成校园社团活动数据统计。", draft.body_text)
        self.assertEqual(approval_blockers(self.owner, draft), [])
        approval = grant_approval(self.owner, draft.pk)
        self.assertEqual(approval.status, RewriteApproval.Status.VALID)


class ApprovalTests(RewriteCase):
    def test_approval_blocks_unprocessed_and_binds_exact_versions(self):
        draft = self.make_draft()
        self.generate(draft=draft)
        self.assertTrue(approval_blockers(self.owner, draft))
        with self.assertRaises(ApprovalError):
            grant_approval(self.owner, draft.pk)
        self.resolve_all(draft)
        draft.refresh_from_db()
        approval = grant_approval(
            self.owner,
            draft.pk,
            expected_body_version=draft.body_version,
            expected_content_hash=draft.content_hash,
        )
        self.assertEqual(approval.status, RewriteApproval.Status.VALID)
        self.assertEqual(approval.body_version, draft.body_version)
        self.assertEqual(approval.body_hash, draft.body_hash)
        self.assertEqual(approval.order_hash, draft.order_hash)
        self.assertEqual(approval.content_hash, draft.content_hash)
        self.assertEqual(approval.jd_version_id, self.job_version.pk)
        self.assertEqual(approval.fact_version_ids, sorted([self.f1.pk, self.f2.pk]))
        self.assertEqual(current_approval(self.owner, draft).pk, approval.pk)
        with self.assertRaises(ApprovalError):
            grant_approval(
                self.owner,
                draft.pk,
                expected_body_version=draft.body_version + 1,
            )
        with self.assertRaises(ApprovalError):
            grant_approval(
                self.owner,
                draft.pk,
                expected_content_hash="stale-content-hash",
            )

    def test_manual_edit_and_undo_acceptance_invalidate_approval(self):
        draft = self.make_draft()
        self.generate(draft=draft)
        proposals = self.resolve_all(draft)
        draft.refresh_from_db()
        approval = grant_approval(self.owner, draft.pk)
        self.assertEqual(approval.status, RewriteApproval.Status.VALID)

        edit_draft_text(
            self.owner,
            draft.pk,
            draft.body_text + "\n补充：手工编辑的段落。",
            expected_body_version=draft.body_version,
            request_token="manual-approval-edit",
        )
        approval.refresh_from_db()
        self.assertEqual(approval.status, RewriteApproval.Status.INVALIDATED)
        self.assertEqual(approval.invalidation_reason, "manual_edit")
        self.assertIsNone(current_approval(self.owner, draft))

        draft.refresh_from_db()
        fresh = grant_approval(self.owner, draft.pk)
        undo_acceptance(
            self.owner,
            proposals["modify"].pk,
            request_token="undo-approved-modify",
        )
        fresh.refresh_from_db()
        self.assertEqual(fresh.status, RewriteApproval.Status.INVALIDATED)
        self.assertEqual(fresh.invalidation_reason, "body_or_order_changed")
        self.assertIsNone(current_approval(self.owner, draft))

    def test_jd_and_referenced_fact_changes_invalidate_approval(self):
        draft = self.make_draft()
        self.generate(draft=draft)
        self.resolve_all(draft)
        draft.refresh_from_db()
        approval = grant_approval(self.owner, draft.pk)
        self.job.versions.create(
            number=2,
            title="新 JD",
            company="虚构星河",
            link="",
            text=JD + "\n新增要求。",
            metadata={},
        )
        self.assertIsNone(current_approval(self.owner, draft))
        approval.refresh_from_db()
        self.assertEqual(approval.status, RewriteApproval.Status.INVALIDATED)

    def test_unrelated_fact_change_preserves_approval_until_referenced_fact_changes(self):
        draft = self.make_draft()
        self.generate(draft=draft)
        proposals = self.resolve_all(draft)
        draft.refresh_from_db()
        approval = grant_approval(self.owner, draft.pk)
        change_fact(
            self.owner,
            self.f3.fact_id,
            self.f3.pk,
            "edit",
            {"category": "contribution", "text": "每周整理报名名单并复核。"},
        )
        self.assertEqual(
            current_approval(self.owner, draft).pk,
            approval.pk,
        )
        change_fact(
            self.owner,
            self.f1.fact_id,
            self.f1.pk,
            "edit",
            {"category": "skill", "text": "使用 SQL 完成数据汇总。"},
        )
        self.assertIsNone(current_approval(self.owner, draft))
        approval.refresh_from_db()
        self.assertEqual(approval.status, RewriteApproval.Status.INVALIDATED)

    def test_reopening_a_rejected_proposal_invalidates_approval(self):
        draft = self.make_draft()
        self.generate(draft=draft)
        proposals = self.resolve_all(draft)
        draft.refresh_from_db()
        approval = grant_approval(self.owner, draft.pk)
        undo_rejection(
            self.owner,
            proposals["add"].pk,
            request_token="reopen-approved-add",
        )
        approval.refresh_from_db()
        self.assertEqual(approval.status, RewriteApproval.Status.INVALIDATED)
        self.assertEqual(approval.invalidation_reason, "proposal_reopened")
        self.assertIsNone(current_approval(self.owner, draft))

    def test_new_generation_invalidates_existing_approval_immediately(self):
        draft = self.make_draft()
        self.generate(draft=draft)
        self.resolve_all(draft)
        draft.refresh_from_db()
        approval = grant_approval(self.owner, draft.pk)
        self.assertEqual(approval.status, RewriteApproval.Status.VALID)
        response = json.dumps({
            "proposals": [{
                "kind": "modify",
                "target_block_id": "b2",
                "anchor_block_id": None,
                "placement": None,
                "original_text": ROSTER,
                "suggested_text": "每周整理社团报名名单并核对重复报名记录。",
                "reason": "把已确认的核对经历写入该段。",
                "jd_quote": "负责数据核对与周报整理",
                "fact_version_ids": [self.f3.pk, self.f2.pk],
                "order_after": None,
            }],
            "no_changes_reason": None,
            "hints": [],
        }, ensure_ascii=False)
        generation, _, _ = self.generate(
            draft=draft,
            provider=FakeProvider(response),
            token=self.fake_token("approval-regenerate"),
        )
        self.assertEqual(
            generation.status,
            RewriteGeneration.Status.SUCCEEDED,
            (generation.error_code, generation.error_message),
        )
        approval.refresh_from_db()
        self.assertEqual(approval.status, RewriteApproval.Status.INVALIDATED)
        self.assertEqual(approval.invalidation_reason, "proposals_need_review")

    def test_no_changes_can_be_approved_but_failed_generation_cannot(self):
        draft = self.make_draft()
        self.generate(
            draft=draft,
            provider=FakeProvider(no_changes_json()),
        )
        self.assertEqual(approval_blockers(self.owner, draft), [])
        approval = grant_approval(self.owner, draft.pk)
        self.assertEqual(approval.status, RewriteApproval.Status.VALID)

        _, _, run2 = self.make_run_for(BASELINE)
        failed_draft = self.make_draft(run2)
        self.generate(
            draft=failed_draft,
            provider=FakeProvider(error=ProviderError("timeout", "模型请求超时。")),
        )
        self.assertTrue(approval_blockers(self.owner, failed_draft))
        with self.assertRaises(ApprovalError):
            grant_approval(self.owner, failed_draft.pk)

    def test_revoked_acceptance_is_excluded_from_approval_fact_ids(self):
        draft = self.make_draft()
        self.generate(draft=draft)
        modify = draft.proposals.get(kind=RewriteProposal.Kind.MODIFY)
        accept_proposal(
            self.owner,
            modify.pk,
            request_token=self.fake_token("approval-hidden-accept"),
            expected_body_version=1,
        )
        draft.refresh_from_db()
        revoke_rewrite_consents(self.owner, draft=draft)
        state = sync_draft(self.owner, draft)
        authorize_rewrite(
            self.owner,
            state.inputs,
            state.config,
            self.run,
            draft,
            state.payload,
            expected_scope=state.scope,
        )
        sync_draft(self.owner, draft)
        self.assertEqual(
            approval_fact_ids(draft),
            sorted([self.f1.pk, self.f2.pk, self.f3.pk]),
        )


class IsolationTests(RewriteCase):
    def test_cross_account_access_and_service_calls_are_rejected(self):
        draft = self.make_draft()
        self.generate(draft=draft)
        modify = draft.proposals.get(kind=RewriteProposal.Kind.MODIFY)
        self.client.force_login(self.other)
        self.assertEqual(
            self.client.get(reverse("rewriting:workbench", args=[self.run.pk])).status_code,
            404,
        )
        response = self.client.get(reverse("rewriting:index"))
        self.assertNotContains(response, "合成分析岗")
        self.assertNotContains(response, SUMMARY)
        response = self.client.post(
            reverse("rewriting:workbench", args=[self.run.pk]),
            {
                "action": "proposal",
                "operation": "accept",
                "proposal_id": modify.pk,
                "draft_version": draft.body_version,
                "request_token": "foreign-account-post",
            },
        )
        self.assertEqual(response.status_code, 404)
        self.assertNotIn("核对重复报名记录", response.content.decode())
        with self.assertRaises(Http404):
            get_or_create_draft(self.other, self.run)
        with self.assertRaises(Http404):
            accept_proposal(
                self.other,
                modify.pk,
                request_token="foreign-service-accept",
            )
        draft.refresh_from_db()
        self.assertEqual(draft.body_version, 1)
        self.assertEqual(draft.body_text, BASELINE)

    def test_different_jobs_do_not_share_drafts_proposals_or_decisions(self):
        draft1 = self.make_draft()
        self.generate(draft=draft1)
        job2 = Job.objects.create(user=self.owner)
        version2 = job2.versions.create(
            number=1,
            title="第二岗位",
            company="虚构星河",
            link="",
            text=JD,
            metadata={},
        )
        self.select_facts(self.target, version2, self.facts)
        run2 = self.make_match_run(
            self.target,
            job2,
            version2,
            self.facts,
            token=self.fake_token("match-job2"),
        )
        draft2 = self.make_draft(run2)
        self.generate(draft=draft2)
        self.assertNotEqual(draft1.pk, draft2.pk)
        self.assertEqual(draft1.job_id, self.job.pk)
        self.assertEqual(draft2.job_id, job2.pk)
        proposal1 = draft1.proposals.get(kind=RewriteProposal.Kind.ADD)
        proposal2 = draft2.proposals.get(kind=RewriteProposal.Kind.ADD)
        self.assertNotEqual(proposal1.pk, proposal2.pk)
        accept_proposal(
            self.owner,
            proposal1.pk,
            request_token=self.fake_token("job-isolation-accept"),
            expected_body_version=1,
        )
        draft1.refresh_from_db()
        draft2.refresh_from_db()
        proposal2.refresh_from_db()
        self.assertIn(DETAIL, draft1.body_text)
        self.assertEqual(draft2.body_text, BASELINE)
        self.assertEqual(draft2.body_version, 1)
        self.assertEqual(proposal2.status, RewriteProposal.Status.PENDING)
        self.assertFalse(
            RewriteDecision.objects.filter(draft=draft2).exists()
        )

    def test_same_job_new_jd_version_uses_separate_draft_binding(self):
        draft1 = self.make_draft()
        self.generate(draft=draft1)
        version2 = self.job.versions.create(
            number=2,
            title="合成分析岗（第二版）",
            company="虚构星河",
            link="",
            text=JD + "\n补充：数据可视化。",
            metadata={},
        )
        self.select_facts(self.target, version2, self.facts)
        run2 = self.make_match_run(
            self.target,
            self.job,
            version2,
            self.facts,
            token=self.fake_token("match-jd2"),
        )
        draft2 = self.make_draft(run2)
        self.assertNotEqual(draft1.pk, draft2.pk)
        self.assertEqual(draft1.jd_version_id, self.job_version.pk)
        self.assertEqual(draft2.jd_version_id, version2.pk)
        self.assertEqual(draft2.baseline_text, BASELINE)
        self.assertFalse(draft2.proposals.exists())

    def test_invalid_ids_and_bad_tokens_are_rejected_safely(self):
        draft = self.make_draft()
        self.generate(draft=draft)
        modify = draft.proposals.get(kind=RewriteProposal.Kind.MODIFY)
        self.assertEqual(self.client.get("/rewrite/runs/not-a-number/").status_code, 404)
        self.assertEqual(self.client.get("/rewrite/jobs/999999/").status_code, 404)
        response = self.client.post(
            reverse("rewriting:workbench", args=[self.run.pk]),
            {
                "action": "proposal",
                "operation": "accept",
                "proposal_id": "not-a-number",
                "request_token": "invalid-proposal-id",
            },
        )
        self.assertEqual(response.status_code, 302)
        response = self.client.post(
            reverse("rewriting:workbench", args=[self.run.pk]),
            {
                "action": "proposal",
                "operation": "accept",
                "proposal_id": modify.pk,
                "request_token": "../bad-token",
            },
        )
        self.assertEqual(response.status_code, 302)
        draft.refresh_from_db()
        self.assertEqual(draft.body_version, 1)
        self.assertEqual(draft.body_text, BASELINE)

    def test_undo_acceptance_blocked_for_revoked_old_consent_or_changed_jd(self):
        draft = self.make_draft()
        self.generate(draft=draft)
        modify = draft.proposals.get(kind=RewriteProposal.Kind.MODIFY)
        accept_proposal(
            self.owner,
            modify.pk,
            request_token=self.fake_token("undo-guard-accept"),
            expected_body_version=1,
        )
        draft.refresh_from_db()
        self.assertEqual(draft.body_version, 2)
        self.assertIn("核对重复报名记录", draft.body_text)

        revoke_rewrite_consents(self.owner, draft=draft)
        with self.assertRaises(RewriteConflict):
            undo_acceptance(
                self.owner,
                modify.pk,
                request_token=self.fake_token("undo-after-revoke"),
                expected_body_version=2,
            )
        draft.refresh_from_db()
        self.assertEqual(draft.body_version, 2)
        self.assertIn("核对重复报名记录", draft.body_text)
        self.assertFalse(
            RewriteDecision.objects.filter(
                proposal=modify,
                action=RewriteDecision.Action.UNDO_ACCEPT,
            ).exists()
        )

        state = sync_draft(self.owner, draft)
        authorize_rewrite(
            self.owner,
            state.inputs,
            state.config,
            self.run,
            draft,
            state.payload,
            expected_scope=state.scope,
        )
        reauthorized = sync_draft(self.owner, draft)
        self.assertTrue(reauthorized.granted)
        with self.assertRaises(RewriteConflict):
            undo_acceptance(
                self.owner,
                modify.pk,
                request_token=self.fake_token("undo-old-generation"),
                expected_body_version=2,
            )
        draft.refresh_from_db()
        self.assertEqual(draft.body_version, 2)
        self.assertIn("核对重复报名记录", draft.body_text)
        self.assertFalse(
            RewriteDecision.objects.filter(
                proposal=modify,
                action=RewriteDecision.Action.UNDO_ACCEPT,
            ).exists()
        )

        _, _, run2 = self.make_run_for(BASELINE)
        draft2 = self.make_draft(run2)
        self.generate(draft=draft2)
        modify2 = draft2.proposals.get(kind=RewriteProposal.Kind.MODIFY)
        accept_proposal(
            self.owner,
            modify2.pk,
            request_token=self.fake_token("undo-guard-accept-jd"),
            expected_body_version=1,
        )
        draft2.refresh_from_db()
        self.assertEqual(draft2.body_version, 2)
        self.assertIn("核对重复报名记录", draft2.body_text)
        self.job.versions.create(
            number=2,
            title="更新后的岗位",
            company="虚构星河",
            link="",
            text=JD + "\n新增：数据看板。",
            metadata={},
        )
        with self.assertRaises(RewriteConflict):
            undo_acceptance(
                self.owner,
                modify2.pk,
                request_token=self.fake_token("undo-after-jd-change"),
                expected_body_version=2,
            )
        draft2.refresh_from_db()
        self.assertEqual(draft2.body_version, 2)
        self.assertIn("核对重复报名记录", draft2.body_text)
        self.assertFalse(
            RewriteDecision.objects.filter(
                proposal=modify2,
                action=RewriteDecision.Action.UNDO_ACCEPT,
            ).exists()
        )


class PageTests(RewriteCase):
    def article_for(self, html, proposal_id):
        marker = f'id="proposal-{proposal_id}"'
        self.assertIn(marker, html)
        return html.split(marker, 1)[1].split("</article>", 1)[0]

    def form_by_marker(self, html_text, marker):
        for form in re.findall(r"<form\b.*?</form>", html_text, re.S):
            if marker in form:
                return form
        self.fail(f"missing form containing {marker!r}")

    def form_fields(self, form, *, button=None):
        fields = {}
        for tag in re.findall(r"<input\b[^>]*>", form):
            name = re.search(r'name="([^"]+)"', tag)
            value = re.search(r'value="([^"]*)"', tag)
            if name and value:
                fields[name.group(1)] = html_lib.unescape(value.group(1))
        for attrs, content in re.findall(
            r"<textarea\b([^>]*)>(.*?)</textarea>", form, re.S
        ):
            name = re.search(r'name="([^"]+)"', attrs)
            if name:
                fields[name.group(1)] = html_lib.unescape(content)
        if button is not None:
            for attrs in re.findall(r"<button\b([^>]*)>", form):
                name = re.search(r'name="([^"]+)"', attrs)
                value = re.search(r'value="([^"]*)"', attrs)
                if name and value and value.group(1) == button:
                    fields[name.group(1)] = value.group(1)
                    break
        self.assertIn("csrfmiddlewaretoken", fields)
        self.assertTrue(fields["csrfmiddlewaretoken"])
        return fields

    def proposal_form(self, html, proposal_id, operation):
        article = self.article_for(html, proposal_id)
        for form in re.findall(r"<form\b.*?</form>", article, re.S):
            if f'value="{operation}"' in form:
                token = re.search(
                    r'name="request_token" value="([^"]+)"', form
                ).group(1)
                version = re.search(
                    r'name="draft_version" value="(\d+)"', form
                ).group(1)
                return {"token": token, "version": version}
        return None

    def scope_and_token(self, html):
        scope = re.search(r'name="scope" value="([^"]+)"', html).group(1)
        token = re.search(
            r'name="request_token" value="([^"]+)"', html
        ).group(1)
        return scope, token

    def action_token(self, html, action):
        for form in re.findall(r"<form\b.*?</form>", html, re.S):
            if f'name="action" value="{action}"' in form:
                token = re.search(
                    r'name="request_token" value="([^"]+)"', form
                )
                if token:
                    return token.group(1)
        return None

    def test_page_entry_authorize_generate_review_edit_and_revoke(self):
        index = self.client.get(reverse("rewriting:index"))
        self.assertContains(index, "有效匹配报告入口")
        self.assertContains(index, "合成分析岗")
        self.assertContains(
            index,
            reverse("rewriting:workbench", args=[self.run.pk]),
        )
        self.assertContains(
            index,
            reverse("rewriting:job", args=[self.job.pk]),
        )
        report = self.client.get(reverse("matching:report", args=[self.run.pk]))
        self.assertContains(report, "进入按岗改写工作台")
        job_page = self.client.get(reverse("rewriting:job", args=[self.job.pk]))
        self.assertContains(job_page, "本岗有效匹配报告")
        self.assertContains(
            job_page,
            reverse("rewriting:workbench", args=[self.run.pk]),
        )

        url = reverse("rewriting:workbench", args=[self.run.pk])
        page = self.client.get(url)
        self.assertContains(page, "尚未授权改写用途")
        self.assertContains(page, "M4 的岗位分析授权不会自动用于改写")
        self.assertContains(page, "查看将向模型发送的最小字段预览")
        self.assertContains(page, "static/rewriting.js")
        self.assertContains(page, "未保存编辑")
        self.assertNotContains(
            page, "使用 SQL 完成校园社团活动数据统计并核对重复报名记录"
        )
        html = page.content.decode()
        scope, token = self.scope_and_token(html)

        no_consent = self.client.post(
            url,
            {
                "action": "authorize",
                "scope": scope,
                "request_token": token,
            },
            follow=True,
        )
        self.assertContains(no_consent, "请先核对接收方、用途、字段范围与版本，并勾选授权后再确认")
        self.assertFalse(RewriteConsent.objects.filter(user=self.owner).exists())

        page = self.client.get(url)
        scope, token = self.scope_and_token(page.content.decode())
        authorized = self.client.post(
            url,
            {
                "action": "authorize",
                "scope": scope,
                "request_token": token,
                "consent": "on",
            },
            follow=True,
        )
        self.assertContains(authorized, "已单独确认“改写建议”用途授权")
        self.assertContains(authorized, "本次改写用途已授权")
        self.assertEqual(
            RewriteConsent.objects.filter(user=self.owner, revoked_at__isnull=True).count(),
            1,
        )

        scope, token = self.scope_and_token(authorized.content.decode())
        provider = FakeProvider(four_proposals_json(self.f1.pk, self.f2.pk, self.f3.pk))
        with patch("rewriting.services.get_provider", return_value=provider):
            generated = self.client.post(
                url,
                {
                    "action": "generate",
                    "scope": scope,
                    "request_token": token,
                    "consent": "on",
                },
                follow=True,
            )
        self.assertContains(generated, "已生成 4 条待审提案")
        self.assertContains(generated, "逐项提案")
        self.assertContains(generated, "把已确认的核对经历写入首段")
        self.assertEqual(len(provider.calls), 1)
        draft = RewriteDraft.objects.get(user=self.owner, source_run=self.run)
        draft.refresh_from_db()
        self.assertEqual(draft.body_version, 1)
        self.assertEqual(draft.body_text, BASELINE)

        modify = draft.proposals.get(kind=RewriteProposal.Kind.MODIFY)
        html = self.client.get(url).content.decode()
        fields = self.proposal_form(html, modify.pk, "accept")
        self.assertIsNotNone(fields)
        accept_payload = {
            "action": "proposal",
            "operation": "accept",
            "proposal_id": modify.pk,
            "request_token": fields["token"],
            "draft_version": fields["version"],
        }
        accepted = self.client.post(url, accept_payload, follow=True)
        self.assertContains(accepted, "已接受该提案并保存按岗草稿")
        self.assertContains(accepted, "核对重复报名记录")
        self.assertNotContains(accepted, "旧提案与草稿正文暂不展示")
        self.assertContains(accepted, "尚未授权改写用途")
        draft.refresh_from_db()
        self.assertEqual(draft.body_version, 2)
        self.assertIn("核对重复报名记录", draft.body_text)

        retried = self.client.post(url, accept_payload, follow=True)
        self.assertContains(retried, "已接受该提案")
        draft.refresh_from_db()
        self.assertEqual(draft.body_version, 2)
        self.assertEqual(
            RewriteDecision.objects.filter(
                proposal=modify, action=RewriteDecision.Action.ACCEPT
            ).count(),
            1,
        )

        add = draft.proposals.get(kind=RewriteProposal.Kind.ADD)
        html = self.client.get(url).content.decode()
        edit_fields = self.proposal_form(html, add.pk, "edit_accept")
        self.assertIsNotNone(edit_fields)
        blocked_edit = self.client.post(
            url,
            {
                "action": "proposal",
                "operation": "edit_accept",
                "proposal_id": add.pk,
                "request_token": self.fake_token("page-bad-edit"),
                "draft_version": edit_fields["version"],
                "edited_text": DETAIL + "将效率提升 40%。",
            },
            follow=True,
        )
        self.assertContains(blocked_edit, "编辑后的文本包含未获已引用事实支持的新主张")
        draft.refresh_from_db()
        add.refresh_from_db()
        self.assertEqual(draft.body_version, 2)
        self.assertEqual(add.status, RewriteProposal.Status.PENDING)

        good_edit = self.client.post(
            url,
            {
                "action": "proposal",
                "operation": "edit_accept",
                "proposal_id": add.pk,
                "request_token": self.fake_token("page-good-edit"),
                "draft_version": edit_fields["version"],
                "edited_text": DETAIL,
            },
            follow=True,
        )
        self.assertContains(good_edit, "已按编辑后的有据文本接受")
        draft.refresh_from_db()
        add.refresh_from_db()
        self.assertEqual(draft.body_version, 3)
        self.assertEqual(add.status, RewriteProposal.Status.ACCEPTED)
        self.assertTrue(
            RewriteDecision.objects.filter(
                proposal=add, action=RewriteDecision.Action.EDIT_ACCEPT
            ).exists()
        )

        revoke_token = self.action_token(self.client.get(url).content.decode(), "revoke")
        self.assertTrue(revoke_token)
        revoked = self.client.post(
            url,
            {"action": "revoke", "request_token": revoke_token},
            follow=True,
        )
        self.assertContains(revoked, "已撤回本次“改写建议”授权")
        self.assertContains(revoked, "旧提案与草稿正文暂不展示")
        self.assertNotContains(
            revoked, "使用 SQL 完成校园社团活动数据统计并核对重复报名记录"
        )
        draft.refresh_from_db()
        self.assertEqual(draft.proposals.count(), 4)
        self.assertEqual(draft.body_version, 3)

    def test_page_reject_undo_idempotency_and_stale_version(self):
        draft = self.make_draft()
        self.generate(draft=draft)
        draft.refresh_from_db()
        reject_proposal_obj = draft.proposals.get(kind=RewriteProposal.Kind.DELETE)
        add = draft.proposals.get(kind=RewriteProposal.Kind.ADD)
        url = reverse("rewriting:workbench", args=[self.run.pk])
        html = self.client.get(url).content.decode()
        reject_fields = self.proposal_form(html, reject_proposal_obj.pk, "reject")
        self.assertIsNotNone(reject_fields)
        reject_payload = {
            "action": "proposal",
            "operation": "reject",
            "proposal_id": reject_proposal_obj.pk,
            "request_token": reject_fields["token"],
            "draft_version": reject_fields["version"],
        }
        response = self.client.post(url, reject_payload, follow=True)
        self.assertContains(response, "已拒绝该提案")
        self.client.post(url, reject_payload, follow=True)
        reject_proposal_obj.refresh_from_db()
        draft.refresh_from_db()
        self.assertEqual(reject_proposal_obj.status, RewriteProposal.Status.REJECTED)
        self.assertEqual(draft.body_version, 1)
        self.assertEqual(draft.body_text, BASELINE)
        self.assertEqual(
            RewriteDecision.objects.filter(
                proposal=reject_proposal_obj, action=RewriteDecision.Action.REJECT
            ).count(),
            1,
        )

        html = self.client.get(url).content.decode()
        undo_fields = self.proposal_form(
            html, reject_proposal_obj.pk, "undo_reject"
        )
        self.assertIsNotNone(undo_fields)
        undo_payload = {
            "action": "proposal",
            "operation": "undo_reject",
            "proposal_id": reject_proposal_obj.pk,
            "request_token": undo_fields["token"],
            "draft_version": undo_fields["version"],
        }
        response = self.client.post(url, undo_payload, follow=True)
        self.assertContains(response, "已撤销拒绝")
        self.client.post(url, undo_payload, follow=True)
        reject_proposal_obj.refresh_from_db()
        self.assertEqual(reject_proposal_obj.status, RewriteProposal.Status.PENDING)
        self.assertEqual(
            RewriteDecision.objects.filter(
                proposal=reject_proposal_obj,
                action=RewriteDecision.Action.UNDO_REJECT,
            ).count(),
            1,
        )

        html = self.client.get(url).content.decode()
        add_fields = self.proposal_form(html, add.pk, "accept")
        self.assertIsNotNone(add_fields)
        self.client.post(
            url,
            {
                "action": "proposal",
                "operation": "accept",
                "proposal_id": add.pk,
                "request_token": add_fields["token"],
                "draft_version": add_fields["version"],
            },
            follow=True,
        )
        draft.refresh_from_db()
        self.assertEqual(draft.body_version, 2)
        stale = self.client.post(
            url,
            {
                "action": "proposal",
                "operation": "accept",
                "proposal_id": reject_proposal_obj.pk,
                "request_token": self.fake_token("stale-page"),
                "draft_version": 1,
            },
            follow=True,
        )
        self.assertContains(stale, "草稿已有新版本")
        draft.refresh_from_db()
        reject_proposal_obj.refresh_from_db()
        self.assertEqual(draft.body_version, 2)
        self.assertEqual(reject_proposal_obj.status, RewriteProposal.Status.PENDING)

    def test_page_no_changes_and_failed_generation_are_distinct(self):
        draft = self.make_draft()
        url = reverse("rewriting:workbench", args=[self.run.pk])
        state = sync_draft(self.owner, draft)
        authorize_rewrite(
            self.owner,
            state.inputs,
            state.config,
            self.run,
            draft,
            state.payload,
            expected_scope=state.scope,
        )
        page = self.client.get(url)
        scope, token = self.scope_and_token(page.content.decode())
        with patch(
            "rewriting.services.get_provider",
            return_value=FakeProvider(no_changes_json()),
        ):
            response = self.client.post(
                url,
                {
                    "action": "generate",
                    "scope": scope,
                    "request_token": token,
                    "consent": "on",
                },
                follow=True,
            )
        self.assertContains(response, "分析成功且确实无需修改")
        self.assertFalse(draft.proposals.exists())

        page = self.client.get(url)
        scope, token = self.scope_and_token(page.content.decode())
        with patch(
            "rewriting.services.get_provider",
            return_value=FakeProvider(
                error=ProviderError("auth_failed", "模型鉴权失败，请重试。")
            ),
        ):
            failed_page = self.client.post(
                url,
                {
                    "action": "generate",
                    "scope": scope,
                    "request_token": token,
                    "consent": "on",
                },
                follow=True,
            )
        self.assertContains(failed_page, "模型鉴权失败")
        self.assertNotContains(failed_page, "分析成功且确实无需修改")
        self.assertContains(failed_page, "上次有效草稿与已保存结果未被覆盖")
        self.assertEqual(
            draft.generations.order_by("-pk").first().status,
            RewriteGeneration.Status.FAILED,
        )

    def test_fact_change_page_keeps_unaffected_actions_and_marks_affected(self):
        draft = self.make_draft()
        self.generate(draft=draft)
        draft.refresh_from_db()
        proposals = {p.kind: p for p in draft.proposals.all()}
        change_fact(
            self.owner,
            self.f1.fact_id,
            self.f1.pk,
            "edit",
            {"category": "skill", "text": "使用 SQL 完成统计并核对报名记录。"},
        )
        url = reverse("rewriting:workbench", args=[self.run.pk])
        response = self.client.get(url)
        self.assertContains(response, "当前 M4 报告因事实/绑定变化已失效")
        html = response.content.decode()
        self.assertIn("待复核", self.article_for(html, proposals["modify"].pk))
        self.assertIsNone(
            self.proposal_form(html, proposals["modify"].pk, "accept")
        )
        add_fields = self.proposal_form(html, proposals["add"].pk, "accept")
        self.assertIsNotNone(add_fields)
        accepted = self.client.post(
            url,
            {
                "action": "proposal",
                "operation": "accept",
                "proposal_id": proposals["add"].pk,
                "request_token": add_fields["token"],
                "draft_version": add_fields["version"],
            },
            follow=True,
        )
        self.assertContains(accepted, "已接受该提案")
        draft.refresh_from_db()
        proposals["add"].refresh_from_db()
        proposals["modify"].refresh_from_db()
        self.assertEqual(proposals["add"].status, RewriteProposal.Status.ACCEPTED)
        self.assertEqual(proposals["modify"].status, RewriteProposal.Status.NEEDS_REVIEW)
        self.assertIn(DETAIL, draft.body_text)

    def test_stale_jd_link_does_not_show_or_apply_old_results(self):
        draft = self.make_draft()
        self.generate(draft=draft)
        proposals = {p.kind: p for p in draft.proposals.all()}
        draft.refresh_from_db()
        old_body = draft.body_text
        self.job.versions.create(
            number=2,
            title="更新后的岗位",
            company="虚构星河",
            link="",
            text=JD + "\n新增：数据看板。",
            metadata={},
        )
        url = reverse("rewriting:workbench", args=[self.run.pk])
        page = self.client.get(url)
        self.assertContains(page, "改写工作台已失效")
        self.assertContains(page, "不展示旧结果")
        self.assertNotContains(page, "核对重复报名记录")
        self.assertNotContains(page, SUMMARY)
        response = self.client.post(
            url,
            {
                "action": "proposal",
                "operation": "accept",
                "proposal_id": proposals["add"].pk,
                "request_token": self.fake_token("stale-jd-page"),
                "draft_version": draft.body_version,
            },
            follow=True,
        )
        self.assertContains(response, "改写工作台已失效")
        draft.refresh_from_db()
        proposals["add"].refresh_from_db()
        self.assertEqual(draft.body_text, old_body)
        self.assertEqual(proposals["add"].status, RewriteProposal.Status.NEEDS_REVIEW)

    def test_page_same_scope_reauth_keeps_old_proposals_hidden(self):
        draft = self.make_draft()
        url = reverse("rewriting:workbench", args=[self.run.pk])
        page = self.client.get(url)
        scope, token = self.scope_and_token(page.content.decode())
        with patch(
            "rewriting.services.get_provider",
            return_value=FakeProvider(
                four_proposals_json(self.f1.pk, self.f2.pk, self.f3.pk)
            ),
        ):
            generated = self.client.post(
                url,
                {
                    "action": "generate",
                    "scope": scope,
                    "request_token": token,
                    "consent": "on",
                },
                follow=True,
            )
        self.assertContains(generated, "核对重复报名记录")
        draft.refresh_from_db()
        old_consent = RewriteConsent.objects.get(
            user=self.owner, revoked_at__isnull=True
        )
        revoke_rewrite_consents(self.owner, draft=draft)
        page = self.client.get(url)
        self.assertContains(page, "旧提案与草稿正文暂不展示")
        self.assertNotContains(page, "把已确认的核对经历写入首段")
        self.assertNotContains(page, "补充 JD 要求的独立核对经历")
        scope, token = self.scope_and_token(page.content.decode())
        reauthorized = self.client.post(
            url,
            {
                "action": "authorize",
                "scope": scope,
                "request_token": token,
                "consent": "on",
            },
            follow=True,
        )
        self.assertContains(reauthorized, "已单独确认“改写建议”用途授权")
        self.assertNotContains(reauthorized, "把已确认的核对经历写入首段")
        self.assertNotContains(reauthorized, "补充 JD 要求的独立核对经历")
        self.assertNotContains(reauthorized, "旧提案与草稿正文暂不展示")
        self.assertEqual(RewriteConsent.objects.filter(user=self.owner).count(), 2)
        old_consent.refresh_from_db()
        self.assertIsNotNone(old_consent.revoked_at)

        page = self.client.get(url)
        scope, token = self.scope_and_token(page.content.decode())
        with patch(
            "rewriting.services.get_provider",
            return_value=FakeProvider(
                four_proposals_json(self.f1.pk, self.f2.pk, self.f3.pk)
            ),
        ):
            regenerated = self.client.post(
                url,
                {
                    "action": "generate",
                    "scope": scope,
                    "request_token": token,
                    "consent": "on",
                },
                follow=True,
            )
        self.assertContains(regenerated, "已生成 4 条待审提案")
        self.assertContains(regenerated, "把已确认的核对经历写入首段")
        draft.refresh_from_db()
        visible = self.visible_proposals(draft)
        self.assertEqual(len(visible), 4)
        self.assertTrue(all(p.generation.consent_id != old_consent.pk for p in visible))

    def test_http_stale_undo_accept_form_is_blocked_after_jd_change(self):
        draft = self.make_draft()
        self.generate(draft=draft)
        modify = draft.proposals.get(kind=RewriteProposal.Kind.MODIFY)
        accept_proposal(
            self.owner,
            modify.pk,
            request_token=self.fake_token("stale-undo-accept"),
            expected_body_version=1,
        )
        draft.refresh_from_db()
        self.assertEqual(draft.body_version, 2)
        self.assertIn("核对重复报名记录", draft.body_text)
        url = reverse("rewriting:workbench", args=[self.run.pk])
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.owner)
        html = client.get(url).content.decode()
        article = html.split(f'id="proposal-{modify.pk}"', 1)[1].split(
            "</article>", 1
        )[0]
        form = next(
            form
            for form in re.findall(r"<form\b.*?</form>", article, re.S)
            if 'value="undo_accept"' in form
        )
        form_fields = {}
        for tag in re.findall(r"<input\b[^>]*>", form):
            name = re.search(r'name="([^"]+)"', tag)
            value = re.search(r'value="([^"]*)"', tag)
            if name and value:
                form_fields[name.group(1)] = html_lib.unescape(value.group(1))
        self.assertIn("csrfmiddlewaretoken", form_fields)
        self.assertTrue(form_fields["csrfmiddlewaretoken"])
        self.job.versions.create(
            number=2,
            title="更新后的岗位",
            company="虚构星河",
            link="",
            text=JD + "\n新增：数据看板。",
            metadata={},
        )
        response = client.post(url, form_fields)
        self.assertEqual(response.status_code, 302)
        draft.refresh_from_db()
        self.assertEqual(draft.body_version, 2)
        self.assertIn("核对重复报名记录", draft.body_text)
        self.assertFalse(
            RewriteDecision.objects.filter(
                proposal=modify,
                action=RewriteDecision.Action.UNDO_ACCEPT,
            ).exists()
        )

    def test_csrf_forms_allow_accept_edit_accept_reject_and_undo(self):
        draft = self.make_draft()
        self.generate(draft=draft)
        draft.refresh_from_db()
        proposals = {proposal.kind: proposal for proposal in draft.proposals.all()}
        url = reverse("rewriting:workbench", args=[self.run.pk])
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.owner)

        page = client.get(url).content.decode()
        forms = re.findall(r"<form\b.*?</form>", page, re.S)
        self.assertGreaterEqual(len(forms), 12)
        for form in forms:
            self.form_fields(form)
        for proposal in proposals.values():
            article = self.article_for(page, proposal.pk)
            article_forms = re.findall(r"<form\b.*?</form>", article, re.S)
            self.assertGreaterEqual(len(article_forms), 2)
            for form in article_forms:
                self.form_fields(form)

        article = self.article_for(page, proposals["modify"].pk)
        response = client.post(
            url, self.form_fields(self.form_by_marker(article, 'value="accept"'))
        )
        self.assertNotEqual(response.status_code, 403)
        self.assertIn(response.status_code, (200, 302))
        draft.refresh_from_db()
        proposals["modify"].refresh_from_db()
        self.assertEqual(draft.body_version, 2)
        self.assertEqual(
            proposals["modify"].status, RewriteProposal.Status.ACCEPTED
        )
        self.assertIn("核对重复报名记录", draft.body_text)

        page = client.get(url).content.decode()
        article = self.article_for(page, proposals["add"].pk)
        fields = self.form_fields(
            self.form_by_marker(article, 'value="edit_accept"')
        )
        self.assertEqual(fields.get("edited_text"), DETAIL)
        response = client.post(url, fields)
        self.assertNotEqual(response.status_code, 403)
        self.assertIn(response.status_code, (200, 302))
        draft.refresh_from_db()
        proposals["add"].refresh_from_db()
        self.assertEqual(draft.body_version, 3)
        self.assertEqual(proposals["add"].status, RewriteProposal.Status.ACCEPTED)
        self.assertTrue(
            RewriteDecision.objects.filter(
                proposal=proposals["add"],
                action=RewriteDecision.Action.EDIT_ACCEPT,
            ).exists()
        )

        page = client.get(url).content.decode()
        article = self.article_for(page, proposals["delete"].pk)
        response = client.post(
            url, self.form_fields(self.form_by_marker(article, 'value="reject"'))
        )
        self.assertNotEqual(response.status_code, 403)
        self.assertIn(response.status_code, (200, 302))
        draft.refresh_from_db()
        proposals["delete"].refresh_from_db()
        self.assertEqual(draft.body_version, 3)
        self.assertEqual(
            proposals["delete"].status, RewriteProposal.Status.REJECTED
        )

        page = client.get(url).content.decode()
        article = self.article_for(page, proposals["delete"].pk)
        response = client.post(
            url,
            self.form_fields(self.form_by_marker(article, 'value="undo_reject"')),
        )
        self.assertNotEqual(response.status_code, 403)
        self.assertIn(response.status_code, (200, 302))
        draft.refresh_from_db()
        proposals["delete"].refresh_from_db()
        self.assertEqual(draft.body_version, 3)
        self.assertEqual(
            proposals["delete"].status, RewriteProposal.Status.PENDING
        )

        page = client.get(url).content.decode()
        article = self.article_for(page, proposals["modify"].pk)
        response = client.post(
            url,
            self.form_fields(self.form_by_marker(article, 'value="undo_accept"')),
        )
        self.assertNotEqual(response.status_code, 403)
        self.assertIn(response.status_code, (200, 302))
        draft.refresh_from_db()
        proposals["modify"].refresh_from_db()
        self.assertEqual(draft.body_version, 4)
        self.assertNotIn(
            "使用 SQL 完成校园社团活动数据统计并核对重复报名记录。",
            draft.body_text,
        )
        self.assertIn(DETAIL, draft.body_text)
        self.assertEqual(
            proposals["modify"].status, RewriteProposal.Status.PENDING
        )

    def test_csrf_forms_allow_authorize_generate_and_revoke(self):
        draft = self.make_draft()
        url = reverse("rewriting:workbench", args=[self.run.pk])
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.owner)

        page = client.get(url).content.decode()
        consent_form = self.form_by_marker(page, 'class="rewrite-consent-form"')
        response = client.post(
            url, self.form_fields(consent_form, button="authorize")
        )
        self.assertNotEqual(response.status_code, 403)
        self.assertIn(response.status_code, (200, 302))
        self.assertTrue(
            RewriteConsent.objects.filter(
                user=self.owner, revoked_at__isnull=True
            ).exists()
        )

        page = client.get(url).content.decode()
        consent_form = self.form_by_marker(page, 'class="rewrite-consent-form"')
        fields = self.form_fields(consent_form, button="generate")
        with patch(
            "rewriting.services.get_provider",
            return_value=FakeProvider(
                four_proposals_json(self.f1.pk, self.f2.pk, self.f3.pk)
            ),
        ):
            response = client.post(url, fields)
        self.assertNotEqual(response.status_code, 403)
        self.assertIn(response.status_code, (200, 302))
        draft.refresh_from_db()
        self.assertEqual(draft.proposals.count(), 4)
        self.assertEqual(
            draft.generations.order_by("-pk").first().status,
            RewriteGeneration.Status.SUCCEEDED,
        )

        page = client.get(url).content.decode()
        revoke_form = self.form_by_marker(page, 'class="revoke-form"')
        response = client.post(url, self.form_fields(revoke_form))
        self.assertNotEqual(response.status_code, 403)
        self.assertIn(response.status_code, (200, 302))
        self.assertFalse(
            RewriteConsent.objects.filter(
                user=self.owner, revoked_at__isnull=True
            ).exists()
        )
