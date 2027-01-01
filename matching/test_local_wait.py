"""Offline response-wait boundary checks for the local Qwen adapter."""
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from matching import analysis
from workspace.models import ModelConfig

from .providers import (
    LOCAL_QWEN_MATCH_RESPONSE_TIMEOUT,
    ProviderError,
    get_provider,
)


def valid_result():
    return json.dumps({
        "items": [{
            "kind": "hard", "requirement": "SQL", "jd_quote": "要求 SQL",
            "conclusion": "evidenced", "reason": "有统计经历",
            "evidence": [{
                "fact_version_id": 2, "relation": "supports",
                "resume_quote": "使用 SQL 完成校园社团活动数据统计。",
                "explanation": "简历有原句",
            }],
        }], "questions": [], "risks": [], "next_steps": [],
    }, ensure_ascii=False)


class DelayedResponse:
    status = 200

    def __init__(self, content, sock, wait_seconds, stage):
        self.content = content
        self.sock = sock
        self.wait_seconds = wait_seconds
        self.stage = stage

    def read(self, _limit):
        if self.stage == "body" and self.wait_seconds > self.sock.timeout:
            raise TimeoutError
        return json.dumps({"choices": [{"message": {"content": self.content}}]}).encode()


class LocalQwenWaitTests(SimpleTestCase):
    def setUp(self):
        self.config = ModelConfig(
            base_url="http://127.0.0.1:11434/v1", model="qwen3.5:9b-mlx"
        )
        self.messages = [
            {"role": "system", "content": "system"},
            {"role": "user", "content": json.dumps({
                "job": {"text": "要求 SQL"},
                "resume_text": "使用 SQL 完成校园社团活动数据统计。",
                "facts": [{"fact_version_id": 2, "text": "使用 SQL 完成校园社团活动数据统计。"}],
            }, ensure_ascii=False)},
        ]

    def run_with_wait(self, wait_seconds, *, matching=True, stage="header"):
        sock = Mock()
        sock.timeout = 12
        sock.settimeout.side_effect = lambda seconds: setattr(sock, "timeout", seconds)
        sock.gettimeout.return_value = 12
        conn = Mock()
        conn.timeout = 12
        conn.sock = sock
        conn.__enter__ = Mock(return_value=conn)
        conn.__exit__ = Mock(return_value=False)
        def getresponse():
            if stage == "header" and wait_seconds > sock.timeout:
                raise TimeoutError
            return DelayedResponse(valid_result(), sock, wait_seconds, stage)

        conn.getresponse.side_effect = getresponse
        with patch("matching.providers.model_connection", return_value=conn):
            local_match = (matching and self.config.base_url == "http://127.0.0.1:11434/v1"
                           and self.config.model == "qwen3.5:9b-mlx"
                           and not self.config.encrypted_key)
            expected_timeout = wait_seconds > (20 if local_match else 12)
            if expected_timeout:
                with self.assertRaises(ProviderError) as caught:
                    get_provider(self.config, for_matching=matching).complete(
                        self.messages, before_request=lambda: None
                    )
                self.assertEqual(caught.exception.code, "network_failed")
                return conn, sock, None
            result = get_provider(self.config, for_matching=matching).complete(
                self.messages, before_request=lambda: None
            )
            return conn, sock, result

    def test_legal_local_match_response_between_old_and_new_wait_is_returned(self):
        conn, sock, result = self.run_with_wait(15.0)
        self.assertEqual(LOCAL_QWEN_MATCH_RESPONSE_TIMEOUT, 20)
        sock.settimeout.assert_called_once_with(20)
        self.assertEqual(conn.getresponse.call_count, 1)
        self.assertEqual(result, valid_result())
        self.assertEqual(sock.timeout, 20)
        self.assertEqual(sock.timeout, 20)

    def test_over_20_seconds_still_fails_without_retry(self):
        conn, sock, result = self.run_with_wait(20.001)
        sock.settimeout.assert_called_once_with(20)
        self.assertEqual(conn.getresponse.call_count, 1)
        self.assertIsNone(result)

    def test_response_body_over_20_seconds_fails_after_header_without_retry(self):
        conn, sock, result = self.run_with_wait(20.001, stage="body")
        sock.settimeout.assert_called_once_with(20)
        self.assertEqual(conn.getresponse.call_count, 1)
        self.assertIsNone(result)

    def test_other_local_model_keeps_connection_wait(self):
        self.config.model = "another-local-model"
        conn, sock, result = self.run_with_wait(15.0, matching=True)
        sock.settimeout.assert_not_called()
        self.assertEqual(conn.timeout, 12)
        self.assertEqual(conn.getresponse.call_count, 1)
        self.assertIsNone(result)

    def test_keyed_local_qwen_keeps_connection_wait(self):
        self.config.encrypted_key = "present"
        with patch("matching.providers.Fernet") as fernet:
            fernet.return_value.decrypt.return_value = b"synthetic-key"
            conn, sock, result = self.run_with_wait(15.0, matching=True)
        sock.settimeout.assert_not_called()
        self.assertEqual(conn.getresponse.call_count, 1)
        self.assertIsNone(result)

    def test_invalid_quote_is_still_rejected_by_the_existing_validator(self):
        data = SimpleNamespace(
            job={"title": "数据分析实习生", "company": "虚构星河", "text": "要求 SQL"},
            resume_text="使用 SQL 完成校园社团活动数据统计。",
            facts=({"fact_version_id": 2, "category": "skill", "text": "使用 SQL 完成校园社团活动数据统计。"},),
        )
        invalid = json.loads(valid_result())
        invalid["items"][0]["evidence"][0]["resume_quote"] = "出勤四天"
        with self.assertRaises(analysis.InvalidAnalysis) as caught:
            analysis.validate_analysis(json.dumps(invalid, ensure_ascii=False), data)
        self.assertEqual(caught.exception.code, "invalid_quote")

    def test_other_matching_and_rewrite_paths_keep_connection_wait(self):
        for matching in (False,):
            conn, sock, result = self.run_with_wait(15.0, matching=matching)
            sock.settimeout.assert_not_called()
            self.assertEqual(conn.getresponse.call_count, 1)
            self.assertIsNone(result)

    def test_nonlocal_matching_path_keeps_connection_wait(self):
        self.config.base_url = "https://example.invalid/v1"
        conn, sock, result = self.run_with_wait(15.0, matching=True)
        sock.settimeout.assert_not_called()
        self.assertEqual(conn.getresponse.call_count, 1)
        self.assertIsNone(result)
