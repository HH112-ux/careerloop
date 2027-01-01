import http.client
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from cryptography.fernet import Fernet
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, SimpleTestCase, TestCase
from django.urls import reverse

from . import probe
from .forms import ModelCatalogForm
from .model_catalog import (
    MAX_MODEL_ID_LENGTH,
    MAX_MODELS,
    MAX_MODELS_RESPONSE_BYTES,
    ModelCatalogError,
    discover_models,
    parse_models,
)
from .models import ModelConfig


def models_response(ids, status=200, raw=None, headers=None):
    if raw is None:
        body = json.dumps({
            "object": "list",
            "data": [{"id": item, "object": "model"} for item in ids],
        }, ensure_ascii=False).encode("utf-8")
    else:
        body = raw.encode("utf-8") if isinstance(raw, str) else raw
    spec = {"status": status, "body": body}
    if headers:
        spec["headers"] = headers
    return spec


def chat_response(message=None, finish_reason="stop", status=200, raw=None):
    if raw is None:
        if message is None:
            message = {"role": "assistant", "content": "Hi"}
        raw = json.dumps({
            "id": "chatcmpl-synthetic",
            "object": "chat.completion",
            "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
        }, ensure_ascii=False)
    return {"status": status, "body": raw.encode("utf-8") if isinstance(raw, str) else raw}


def strict_flash_response(handler):
    payload = json.loads(handler.recorded_request["body"].decode("utf-8"))
    if payload.get("max_tokens", 0) < 8:
        return {
            "status": 400,
            "body": b'{"error":{"message":"max_tokens too small synthetic-upstream-body"}}',
        }
    message = {"role": "assistant", "content": None, "reasoning_content": "synthetic reasoning"}
    return chat_response(message, finish_reason="length")


class _LoopbackHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        pass

    def _handle(self):
        length = int(self.headers.get("Content-Length", "0") or 0)
        body = self.rfile.read(length) if length else b""
        server = self.server
        recorded = {
            "method": self.command,
            "path": self.path,
            "headers": {key.lower(): value for key, value in self.headers.items()},
            "body": body,
        }
        with server.lock:
            server.requests.append(recorded)
            spec = server.responses.pop(0) if server.responses else {"status": 500, "body": b""}
        self.recorded_request = recorded
        if callable(spec):
            spec = spec(self)
        if spec.get("delay"):
            time.sleep(spec["delay"])
        payload = spec.get("body", b"")
        if isinstance(payload, str):
            payload = payload.encode("utf-8")
        try:
            self.send_response(spec.get("status", 200))
            headers = {"Content-Type": spec.get("content_type", "application/json; charset=utf-8")}
            headers.update(spec.get("headers", {}))
            if not any(key.lower() == "content-length" for key in headers):
                headers["Content-Length"] = str(len(payload))
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            if payload:
                self.wfile.write(payload)
        except OSError:
            self.close_connection = True

    do_GET = _handle
    do_POST = _handle


class _LoopbackServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []
        self.lock = threading.Lock()
        super().__init__(("127.0.0.1", 0), _LoopbackHandler)

    def handle_error(self, request, client_address):
        pass


class LoopbackMixin:
    def start_loopback(self, responses):
        server = _LoopbackServer(responses)
        thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        )
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    @staticmethod
    def base_url(server, suffix="/v1"):
        return f"http://127.0.0.1:{server.server_address[1]}{suffix}"

    @staticmethod
    def loopback_requests(server):
        with server.lock:
            return list(server.requests)


class ModelCatalogParsingTests(SimpleTestCase):
    def test_filters_malformed_duplicate_and_sensitive_entries(self):
        key = "synthetic-key-alpha-0001"
        envelope = {
            "object": "list",
            "data": [
                {"id": " deepseek-flash "},
                {"id": "deepseek-flash"},
                {"id": "deepseek-reasoner"},
                "not-a-dict",
                {"id": 123},
                {"id": ""},
                {"id": "   "},
                {"id": None},
                {"id": "bad\nmodel"},
                {"id": "bad\u202emodel"},
                {"id": "x" * (MAX_MODEL_ID_LENGTH + 1)},
                {"id": key},
                {"id": "prefix-" + key + "-suffix"},
            ],
        }
        self.assertEqual(
            parse_models(envelope, key),
            ["deepseek-flash", "deepseek-reasoner"],
        )

    def test_rejects_non_openai_envelopes(self):
        for envelope in (None, [], {}, {"data": {}}, {"data": None}, {"models": []}):
            with self.subTest(envelope=envelope):
                with self.assertRaises(ModelCatalogError) as raised:
                    parse_models(envelope)
                self.assertEqual(raised.exception.code, "provider_invalid_response")
                self.assertEqual(raised.exception.status, 502)

    def test_empty_list_and_count_cap(self):
        self.assertEqual(parse_models({"data": []}), [])
        envelope = {"data": [{"id": f"model-{index}"} for index in range(MAX_MODELS + 25)]}
        parsed = parse_models(envelope)
        self.assertEqual(len(parsed), MAX_MODELS)
        self.assertEqual(parsed[0], "model-0")
        self.assertEqual(parsed[-1], f"model-{MAX_MODELS - 1}")

    def test_short_keys_only_filter_exact_match(self):
        self.assertEqual(
            parse_models({"data": [{"id": "short"}, {"id": "short-model"}, {"id": "other"}]}, "short"),
            ["short-model", "other"],
        )


class ModelCatalogFormTests(SimpleTestCase):
    def test_normalizes_base_url_and_validates_fields(self):
        valid = {
            "https://api.deepseek.com/": "https://api.deepseek.com",
            "https://api.deepseek.com/v1/": "https://api.deepseek.com/v1",
            "http://127.0.0.1:11434/v1/": "http://127.0.0.1:11434/v1",
            "http://localhost:11434/v1/": "http://localhost:11434/v1",
        }
        for supplied, expected in valid.items():
            with self.subTest(url=supplied):
                form = ModelCatalogForm({"base_url": supplied})
                self.assertTrue(form.is_valid(), form.errors)
                self.assertEqual(form.cleaned_data["base_url"], expected)
        invalid_urls = (
            "ftp://api.example.com/v1",
            "http://api.example.com/v1",
            "https://user:pass@api.example.com/v1",
            "https://api.example.com/v1?token=abc",
            "https://api.example.com/v1#fragment",
            "https://api.example.com:0/v1",
            "https://api.example.com:99999/v1",
        )
        for supplied in invalid_urls:
            with self.subTest(url=supplied):
                form = ModelCatalogForm({"base_url": supplied})
                self.assertFalse(form.is_valid())
                self.assertNotIn("super-secret-password", str(form.errors))
        form = ModelCatalogForm({
            "base_url": "http://127.0.0.1:11434/v1",
            "api_key": "new-key",
            "clear_key": "on",
        })
        self.assertFalse(form.is_valid())
        self.assertIn("请只选择替换或清除密钥", str(form.errors))
        form = ModelCatalogForm({"base_url": "http://127.0.0.1:11434/v1", "api_key": "不可回显的密钥"})
        self.assertFalse(form.is_valid())
        self.assertNotIn("不可回显的密钥", str(form.errors.get("api_key", [])))


class ModelConnectionTests(SimpleTestCase):
    def test_https_uses_https_connection_and_omits_default_port_from_host(self):
        sent = bytearray()

        class FakeSocket:
            def sendall(self, data, flags=0):
                sent.extend(data)

            def send(self, data, flags=0):
                sent.extend(data)
                return len(data)

            def settimeout(self, value):
                pass

            def close(self):
                pass

        fake_socket = FakeSocket()
        context = Mock()
        context.wrap_socket.return_value = fake_socket
        addresses = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
        with (
            patch.object(probe.socket, "getaddrinfo", return_value=addresses),
            patch.object(probe.socket, "create_connection", return_value=fake_socket) as create,
            patch.object(probe.ssl, "create_default_context", return_value=context),
        ):
            with probe.model_connection(urlsplit("https://api.deepseek.com/v1"), timeout=5) as conn:
                self.assertIsInstance(conn, http.client.HTTPSConnection)
                conn.request("GET", "/v1/models", headers={"Accept": "application/json"})
        self.assertEqual(conn.host, "api.deepseek.com")
        self.assertEqual(conn.port, 443)
        self.assertEqual(conn.default_port, 443)
        create.assert_called_once_with(("93.184.216.34", 443), timeout=5)
        context.wrap_socket.assert_called_once_with(fake_socket, server_hostname="api.deepseek.com")
        self.assertIn(b"GET /v1/models HTTP/1.1\r\n", bytes(sent))
        self.assertIn(b"Host: api.deepseek.com\r\n", bytes(sent))
        self.assertNotIn(b"Host: api.deepseek.com:443", bytes(sent))

    def test_dns_pinning_rejects_private_remote_and_public_local(self):
        private = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", 443))]
        public = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
        for url, addresses in (
            ("https://api.example.com/v1", private),
            ("http://localhost:11434/v1", public),
        ):
            with self.subTest(url=url):
                with (
                    patch.object(probe.socket, "getaddrinfo", return_value=addresses),
                    patch.object(probe.socket, "create_connection") as create,
                ):
                    with self.assertRaises(ConnectionError):
                        probe.model_connection(urlsplit(url), timeout=1)
                create.assert_not_called()


class ProbeTests(LoopbackMixin, TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("owner")
        self.secret = "synthetic-key"
        self.config = ModelConfig(
            user=self.user,
            base_url="http://127.0.0.1:1/v1",
            model="deepseek-flash",
            encrypted_key=self.encrypt(self.secret),
        )

    @staticmethod
    def encrypt(value):
        return Fernet(settings.MODEL_ENCRYPTION_KEY).encrypt(value.encode()).decode()

    def configure(self, base_url, key=None, model="deepseek-flash"):
        self.config.base_url = base_url
        self.config.model = model
        if key is not None:
            self.config.encrypted_key = self.encrypt(key) if key else ""
        self.config.save()
        return self.config

    def test_probe_uses_safe_max_tokens_and_accepts_reasoning_only_response(self):
        server = self.start_loopback([strict_flash_response, strict_flash_response, strict_flash_response])
        for suffix in ("/v1", "/v1/", ""):
            with self.subTest(suffix=suffix):
                config = self.configure(self.base_url(server, suffix))
                ok, message = probe.probe(config)
                self.assertTrue(ok, message)
                self.assertEqual(message, "连接成功，模型已响应。")
        requests = self.loopback_requests(server)
        self.assertEqual([item["path"] for item in requests], [
            "/v1/chat/completions", "/v1/chat/completions", "/chat/completions",
        ])
        for request in requests:
            self.assertEqual(request["method"], "POST")
            self.assertEqual(request["headers"]["authorization"], "Bearer " + self.secret)
            self.assertEqual(request["headers"]["content-type"], "application/json")
            payload = json.loads(request["body"])
            self.assertEqual(set(payload), {"model", "messages", "max_tokens"})
            self.assertEqual(payload["max_tokens"], 32)
            self.assertEqual(payload["max_tokens"], probe.PROBE_MAX_TOKENS)
            self.assertEqual(payload["model"], "deepseek-flash")
            self.assertEqual(payload["messages"], [{"role": "user", "content": "Hi"}])
            self.assertNotIn(self.secret, request["body"].decode())

    def test_probe_accepts_plain_content_and_keyless_local_model(self):
        server = self.start_loopback([chat_response(), chat_response()])
        config = self.configure(self.base_url(server), key="")
        ok, message = probe.probe(config)
        self.assertTrue(ok, message)
        request = self.loopback_requests(server)[0]
        self.assertNotIn("authorization", request["headers"])
        config = self.configure(self.base_url(server), key="synthetic-key-gamma-0004")
        ok, message = probe.probe(config)
        self.assertTrue(ok, message)
        self.assertEqual(
            self.loopback_requests(server)[1]["headers"]["authorization"],
            "Bearer synthetic-key-gamma-0004",
        )

    def test_probe_status_messages_are_sanitized_and_actionable(self):
        marker = "synthetic-upstream-body"
        cases = (
            (400, "HTTP 400"),
            (401, "鉴权失败"),
            (403, "鉴权失败"),
            (404, "HTTP 404"),
            (402, "HTTP 402"),
            (429, "HTTP 429"),
            (500, "HTTP 500"),
            (418, "HTTP 418"),
        )
        responses = [
            {
                "status": status,
                "body": json.dumps({"error": {"message": marker + " " + self.secret}}).encode(),
            }
            for status, _ in cases
        ]
        server = self.start_loopback(responses)
        config = self.configure(self.base_url(server))
        for status, expected in cases:
            with self.subTest(status=status):
                ok, message = probe.probe(config)
                self.assertFalse(ok)
                self.assertIn(expected, message)
                self.assertNotIn(self.secret, message)
                self.assertNotIn(marker, message)
                if status == 400:
                    self.assertIn("max_tokens=32", message)
                    self.assertIn("POST …/chat/completions", message)
                if status == 404:
                    self.assertIn("/v1", message)

    def test_probe_rejects_invalid_success_payloads(self):
        server = self.start_loopback([
            chat_response(raw="<html>not json</html>"),
            chat_response(raw=json.dumps({"choices": []})),
            chat_response(message={}),
            chat_response(message="not-a-dict"),
            chat_response(raw=json.dumps({"choices": [{"message": {"content": "Hi"}}]})),
        ])
        config = self.configure(self.base_url(server))
        for index in range(4):
            with self.subTest(index=index):
                ok, message = probe.probe(config)
                self.assertFalse(ok)
                self.assertEqual(message, "响应不符合 OpenAI 对话接口格式，请检查配置。")

    def test_probe_timeout_message(self):
        server = self.start_loopback([{"status": 200, "body": b"{}", "delay": 0.2}])
        config = self.configure(self.base_url(server))
        with patch("workspace.probe.REQUEST_TIMEOUT", 0.05):
            ok, message = probe.probe(config)
        self.assertFalse(ok)
        self.assertIn("连接超时", message)


class ModelCatalogDiscoveryTests(LoopbackMixin, TestCase):
    def test_models_paths_auth_and_trailing_slash(self):
        for suffix, expected_path in (("", "/models"), ("/v1", "/v1/models"), ("/v1/", "/v1/models")):
            with self.subTest(suffix=suffix):
                server = self.start_loopback([
                    models_response(["deepseek-flash", "deepseek-reasoner"]),
                ])
                models = discover_models(self.base_url(server, suffix), "synthetic-key")
                self.assertEqual(models, ["deepseek-flash", "deepseek-reasoner"])
                request = self.loopback_requests(server)[0]
                self.assertEqual(request["method"], "GET")
                self.assertEqual(request["path"], expected_path)
                self.assertEqual(request["headers"]["authorization"], "Bearer synthetic-key")
                self.assertEqual(request["headers"]["accept"], "application/json")
                self.assertEqual(request["body"], b"")

    def test_keyless_request_omits_authorization(self):
        server = self.start_loopback([models_response(["local-model"])])
        self.assertEqual(discover_models(self.base_url(server), ""), ["local-model"])
        request = self.loopback_requests(server)[0]
        self.assertNotIn("authorization", request["headers"])

    def test_redirects_are_not_followed(self):
        for status in (301, 302, 303, 307, 308):
            with self.subTest(status=status):
                server = self.start_loopback([
                    models_response([], status=status, raw=b"", headers={"Location": "/elsewhere"}),
                ])
                with self.assertRaises(ModelCatalogError) as raised:
                    discover_models(self.base_url(server), "synthetic-secret-key")
                error = raised.exception
                self.assertEqual(error.code, "provider_redirect")
                self.assertEqual(error.status, 400)
                self.assertIn("重定向", error.message)
                self.assertNotIn("synthetic-secret-key", error.message)
                requests = self.loopback_requests(server)
                self.assertEqual(len(requests), 1)
                self.assertEqual(requests[0]["path"], "/v1/models")

    def test_provider_errors_are_sanitized(self):
        key = "synthetic-key-delta-0005"
        cases = (
            (401, "provider_auth_failed", 401, "鉴权失败"),
            (403, "provider_auth_failed", 401, "鉴权失败"),
            (404, "provider_not_found", 404, "手动填写"),
            (429, "provider_rate_limited", 429, "手动填写"),
            (500, "provider_error", 502, "HTTP 500"),
            (418, "provider_error", 502, "HTTP 418"),
        )
        for status, code, expected_status, expected_text in cases:
            with self.subTest(status=status):
                marker = "upstream-secret-body"
                server = self.start_loopback([
                    {"status": status, "body": f"<html>{marker} {key}</html>".encode()},
                ])
                with self.assertRaises(ModelCatalogError) as raised:
                    discover_models(self.base_url(server), key)
                error = raised.exception
                self.assertEqual(error.code, code)
                self.assertEqual(error.status, expected_status)
                self.assertIn(expected_text, error.message)
                self.assertNotIn(key, error.message)
                self.assertNotIn(marker, error.message)

    def test_invalid_json_and_non_openai_envelopes(self):
        for raw in ("<html>not json</html>", '{"data": "nope"}', '{"object": "list"}'):
            with self.subTest(raw=raw):
                server = self.start_loopback([models_response([], raw=raw)])
                with self.assertRaises(ModelCatalogError) as raised:
                    discover_models(self.base_url(server))
                self.assertEqual(raised.exception.code, "provider_invalid_response")
                self.assertEqual(raised.exception.status, 502)

    def test_empty_and_dirty_entries(self):
        server = self.start_loopback([models_response([], raw='{"object":"list","data":[]}')])
        self.assertEqual(discover_models(self.base_url(server)), [])
        key = "synthetic-key-delta-0005"
        raw = json.dumps({"data": [
            {"id": "deepseek-flash"},
            {"id": "deepseek-flash"},
            {"id": " "},
            {"id": "bad\u0000model"},
            {"id": key},
            {"id": "deepseek-reasoner"},
        ]})
        server = self.start_loopback([models_response([], raw=raw)])
        self.assertEqual(
            discover_models(self.base_url(server), key),
            ["deepseek-flash", "deepseek-reasoner"],
        )

    def test_oversized_response_is_stopped(self):
        server = self.start_loopback([
            {"status": 200, "body": b"x" * (MAX_MODELS_RESPONSE_BYTES + 1)},
        ])
        with self.assertRaises(ModelCatalogError) as raised:
            discover_models(self.base_url(server), "synthetic-key")
        self.assertEqual(raised.exception.code, "provider_response_too_large")
        self.assertEqual(raised.exception.status, 502)
        self.assertIn("手动填写", raised.exception.message)
        self.assertNotIn("synthetic-key", raised.exception.message)

    def test_timeout_is_sanitized(self):
        server = self.start_loopback([{"status": 200, "body": b'{"data": []}', "delay": 0.2}])
        with patch("workspace.model_catalog.MODEL_CATALOG_TIMEOUT", 0.05):
            with self.assertRaises(ModelCatalogError) as raised:
                discover_models(self.base_url(server), "synthetic-secret-key")
        error = raised.exception
        self.assertEqual(error.code, "provider_timeout")
        self.assertEqual(error.status, 504)
        self.assertIn("超时", error.message)
        self.assertIn("手动填写", error.message)
        self.assertNotIn("synthetic-secret-key", error.message)

    def test_invalid_base_urls_never_reach_network(self):
        urls = (
            "ftp://api.example.com/v1",
            "http://api.example.com/v1",
            "https://user:pass@api.example.com/v1",
            "https://api.example.com/v1?token=abc",
            "https://api.example.com/v1#fragment",
            "https://api.example.com\\v1",
            "https://api.example.com:0/v1",
            "https://api.example.com:99999/v1",
        )
        with patch("workspace.model_catalog.model_connection") as connect:
            for url in urls:
                with self.subTest(url=url):
                    with self.assertRaises(ModelCatalogError) as raised:
                        discover_models(url, "synthetic-key")
                    self.assertEqual(raised.exception.code, "invalid_request")
                    self.assertEqual(raised.exception.status, 400)
                    self.assertNotIn("synthetic-key", raised.exception.message)
                    self.assertNotIn("super-secret-password", raised.exception.message)
            connect.assert_not_called()
        with patch("workspace.model_catalog.model_connection") as connect:
            with self.assertRaises(ModelCatalogError) as raised:
                discover_models("https://api.example.com/v1", "bad\nkey")
            self.assertEqual(raised.exception.code, "invalid_request")
            self.assertNotIn("bad\nkey", raised.exception.message)
            connect.assert_not_called()


class ModelSettingsTests(LoopbackMixin, TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("owner")
        self.other = get_user_model().objects.create_user("other")
        self.client = Client()
        self.client.force_login(self.user)
        self.saved_key = "synthetic-saved-key"

    @staticmethod
    def encrypt(value):
        return Fernet(settings.MODEL_ENCRYPTION_KEY).encrypt(value.encode()).decode()

    def save_config(self, user=None, base_url="http://127.0.0.1:1/v1", key=None, model="deepseek-flash"):
        if key is None:
            key = self.saved_key
        return ModelConfig.objects.create(
            user=user or self.user,
            base_url=base_url,
            model=model,
            encrypted_key=self.encrypt(key) if key else "",
        )

    def post_json(self, client, url=None, data=None, **extra):
        return client.post(
            url or reverse("model_catalog"),
            data=json.dumps(data or {}),
            content_type="application/json",
            **extra,
        )

    def assert_catalog_error(self, response, status, code):
        self.assertEqual(response.status_code, status)
        self.assertEqual(response["Content-Type"].split(";")[0], "application/json")
        self.assertIn("no-store", response["Cache-Control"])
        payload = response.json()
        self.assertEqual(payload["error"]["code"], code)
        self.assertTrue(payload["error"]["message"])
        return payload["error"]["message"]

    def test_settings_save_and_test_flow_uses_probe_fix(self):
        server = self.start_loopback([strict_flash_response])
        key = "synthetic-key-save-0006"
        response = self.client.post(reverse("settings"), {
            "base_url": self.base_url(server, "/v1/"),
            "model": "deepseek-flash",
            "api_key": key,
            "enabled": "on",
            "action": "test",
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "连接成功，模型已响应。")
        self.assertNotContains(response, key)
        self.assertContains(response, "获取模型列表")
        self.assertContains(response, 'data-model-select')
        self.assertContains(response, 'data-model-autoload="true"')
        config = ModelConfig.objects.get(user=self.user)
        self.assertEqual(config.base_url, self.base_url(server, "/v1"))
        self.assertEqual(config.model, "deepseek-flash")
        self.assertTrue(config.enabled)
        self.assertNotEqual(config.encrypted_key, key)
        self.assertEqual(
            Fernet(settings.MODEL_ENCRYPTION_KEY).decrypt(config.encrypted_key.encode()).decode(),
            key,
        )
        request = self.loopback_requests(server)[0]
        self.assertEqual(request["method"], "POST")
        self.assertEqual(request["path"], "/v1/chat/completions")
        self.assertEqual(request["headers"]["authorization"], "Bearer " + key)
        payload = json.loads(request["body"])
        self.assertEqual(payload["model"], "deepseek-flash")
        self.assertEqual(payload["max_tokens"], 32)
        self.assertNotIn(key, request["body"].decode())

    def test_settings_keeps_key_on_same_address_and_requires_new_on_change(self):
        config = self.save_config()
        original_encrypted = config.encrypted_key
        response = self.client.post(reverse("settings"), {
            "base_url": config.base_url,
            "model": "deepseek-reasoner",
            "api_key": "",
            "enabled": "on",
        })
        self.assertEqual(response.status_code, 302)
        config.refresh_from_db()
        self.assertEqual(config.encrypted_key, original_encrypted)
        self.assertEqual(config.model, "deepseek-reasoner")
        response = self.client.post(reverse("settings"), {
            "base_url": "http://127.0.0.1:2/v1",
            "model": "deepseek-flash",
            "api_key": "",
            "enabled": "on",
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "更换接口地址时，请重新输入或清除密钥。")
        config.refresh_from_db()
        self.assertEqual(config.base_url, "http://127.0.0.1:1/v1")
        self.assertEqual(config.model, "deepseek-reasoner")
        self.assertEqual(config.encrypted_key, original_encrypted)
        response = self.client.post(reverse("settings"), {
            "base_url": "http://127.0.0.1:2/v1",
            "model": "deepseek-reasoner",
            "api_key": "",
            "clear_key": "on",
            "enabled": "on",
        })
        self.assertEqual(response.status_code, 302)
        config.refresh_from_db()
        self.assertEqual(config.base_url, "http://127.0.0.1:2/v1")
        self.assertEqual(config.encrypted_key, "")

    def test_settings_page_never_renders_saved_key_and_autoload_only_when_saved(self):
        fresh = self.client.get(reverse("settings"))
        self.assertEqual(fresh.status_code, 200)
        self.assertNotContains(fresh, "data-model-autoload")
        config = self.save_config()
        response = self.client.get(reverse("settings"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-model-autoload="true"')
        self.assertContains(response, f'data-saved-base-url="{config.base_url}"')
        self.assertContains(response, config.base_url)
        self.assertNotContains(response, self.saved_key)
        self.assertNotContains(response, config.encrypted_key)
        self.assertContains(response, 'name="api_key"')
        self.assertContains(response, "获取模型列表")
        self.assertContains(response, 'name="model"')
        self.save_config(user=self.other, key="")
        other_client = Client()
        other_client.force_login(self.other)
        keyless = other_client.get(reverse("settings"))
        self.assertEqual(keyless.status_code, 200)
        self.assertNotContains(keyless, "data-saved-base-url")
        self.assertContains(keyless, 'data-model-autoload="true"')

    def test_catalog_requires_login_post_and_valid_payload(self):
        server = self.start_loopback([])
        url = reverse("model_catalog")
        anonymous = Client()
        response = self.post_json(anonymous, data={"base_url": self.base_url(server)})
        self.assertEqual(self.assert_catalog_error(response, 401, "login_required"), "请先登录。")
        response = self.client.get(url)
        self.assertEqual(self.assert_catalog_error(response, 405, "method_not_allowed"), "请求方式不正确。")
        self.assertEqual(response["Allow"], "POST")
        for body in ("{invalid", "[]", '"text"'):
            with self.subTest(body=body):
                response = self.client.post(url, data=body, content_type="application/json")
                self.assert_catalog_error(response, 400, "invalid_request")
        response = self.client.post(url, data="base_url=x", content_type="text/plain")
        self.assert_catalog_error(response, 400, "invalid_request")
        response = self.post_json(self.client, data={
            "base_url": "https://example.com/v1",
            "padding": "x" * 17000,
        })
        self.assert_catalog_error(response, 400, "invalid_request")
        invalid_urls = (
            "ftp://api.example.com/v1",
            "http://api.example.com/v1",
            "https://user:pass@api.example.com/v1",
            "https://api.example.com/v1?token=abc",
        )
        for value in invalid_urls:
            with self.subTest(url=value):
                response = self.post_json(self.client, data={"base_url": value})
                message = self.assert_catalog_error(response, 400, "invalid_request")
                self.assertNotIn("super-secret-password", message)
        response = self.post_json(self.client, data={
            "base_url": self.base_url(server),
            "api_key": "不可回显的密钥",
        })
        message = self.assert_catalog_error(response, 400, "invalid_request")
        self.assertNotIn("不可回显的密钥", message)
        response = self.post_json(self.client, data={
            "base_url": self.base_url(server),
            "api_key": "synthetic-key",
            "clear_key": True,
        })
        message = self.assert_catalog_error(response, 400, "invalid_request")
        self.assertNotIn("synthetic-key", message)
        response = self.post_json(self.client, data={"base_url": ["not", "a", "string"]})
        self.assert_catalog_error(response, 400, "invalid_request")
        self.assertEqual(self.loopback_requests(server), [])

    def test_catalog_requires_csrf(self):
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.user)
        server = self.start_loopback([models_response(["deepseek-flash"])])
        url = reverse("model_catalog")
        data = {"base_url": self.base_url(server)}
        response = self.post_json(csrf_client, url, data)
        self.assertEqual(self.assert_catalog_error(response, 403, "csrf_failed"),
                         "安全校验失败，请刷新页面后重试。")
        response = self.post_json(csrf_client, url, data, HTTP_X_CSRFTOKEN="wrong-token")
        self.assertEqual(self.assert_catalog_error(response, 403, "csrf_failed"),
                         "安全校验失败，请刷新页面后重试。")
        self.assertEqual(self.loopback_requests(server), [])
        self.assertFalse(ModelConfig.objects.exists())
        page = csrf_client.get(reverse("settings"))
        self.assertEqual(page.status_code, 200)
        token = csrf_client.cookies["csrftoken"].value
        response = self.post_json(csrf_client, url, data, HTTP_X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"models": ["deepseek-flash"]})
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(len(self.loopback_requests(server)), 1)

    def test_catalog_reuses_saved_key_only_for_same_address(self):
        server = self.start_loopback([
            models_response(["model-a"]),
            models_response(["model-b"]),
            models_response(["model-c"]),
            models_response(["model-d"]),
        ])
        other_server = self.start_loopback([models_response(["other-model"])])
        config = self.save_config(base_url=self.base_url(server))
        original_encrypted = config.encrypted_key
        response = self.post_json(self.client, data={"base_url": self.base_url(server, "/v1/")})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"models": ["model-a"]})
        self.assertEqual(self.loopback_requests(server)[0]["headers"]["authorization"],
                         "Bearer " + self.saved_key)
        response = self.post_json(self.client, data={"base_url": self.base_url(server)})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.loopback_requests(server)[1]["headers"]["authorization"],
                         "Bearer " + self.saved_key)
        new_key = "synthetic-key-new-0007"
        response = self.post_json(self.client, data={
            "base_url": self.base_url(server),
            "api_key": new_key,
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.loopback_requests(server)[2]["headers"]["authorization"],
                         "Bearer " + new_key)
        response = self.post_json(self.client, data={
            "base_url": self.base_url(server),
            "clear_key": True,
        })
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("authorization", self.loopback_requests(server)[3]["headers"])
        changed_url = self.base_url(other_server)
        response = self.post_json(self.client, data={"base_url": changed_url})
        message = self.assert_catalog_error(response, 400, "key_required")
        self.assertIn("重新输入", message)
        self.assertIn("清除已保存的密钥", message)
        self.assertNotIn(self.saved_key, message)
        self.assertEqual(self.loopback_requests(other_server), [])
        response = self.post_json(self.client, data={
            "base_url": changed_url,
            "api_key": new_key,
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"models": ["other-model"]})
        request = self.loopback_requests(other_server)[0]
        self.assertEqual(request["headers"]["authorization"], "Bearer " + new_key)
        self.assertNotIn(self.saved_key, request["headers"]["authorization"])
        response = self.post_json(self.client, data={
            "base_url": changed_url,
            "api_key": new_key,
            "clear_key": True,
        })
        self.assert_catalog_error(response, 400, "invalid_request")
        self.assertEqual(len(self.loopback_requests(other_server)), 1)
        config.refresh_from_db()
        self.assertEqual(config.base_url, self.base_url(server))
        self.assertEqual(config.encrypted_key, original_encrypted)
        self.assertEqual(config.model, "deepseek-flash")

    def test_catalog_never_reuses_another_users_saved_key(self):
        server = self.start_loopback([models_response(["model-a"]), models_response(["model-b"])])
        owner_config = self.save_config(base_url=self.base_url(server))
        other_key = "synthetic-key-other-0008"
        response = self.post_json(self.client, data={"base_url": self.base_url(server)})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.loopback_requests(server)[0]["headers"]["authorization"],
                         "Bearer " + self.saved_key)
        other_client = Client()
        other_client.force_login(self.other)
        response = self.post_json(other_client, data={"base_url": self.base_url(server)})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"models": ["model-b"]})
        self.assertNotIn("authorization", self.loopback_requests(server)[1]["headers"])
        other_client.post(reverse("settings"), {
            "base_url": self.base_url(server),
            "model": "other-model",
            "api_key": other_key,
            "enabled": "on",
        })
        server2 = self.start_loopback([models_response(["model-c"])])
        other_config = ModelConfig.objects.get(user=self.other)
        other_config.base_url = self.base_url(server2)
        other_config.save(update_fields=["base_url"])
        response = self.post_json(other_client, data={"base_url": self.base_url(server2)})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.loopback_requests(server2)[0]["headers"]["authorization"],
                         "Bearer " + other_key)
        owner_config.refresh_from_db()
        self.assertEqual(
            Fernet(settings.MODEL_ENCRYPTION_KEY).decrypt(owner_config.encrypted_key.encode()).decode(),
            self.saved_key,
        )

    def test_catalog_is_keyless_when_no_saved_key(self):
        server = self.start_loopback([models_response(["local-model"]), models_response(["local-model"])])
        response = self.post_json(self.client, data={"base_url": self.base_url(server)})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"models": ["local-model"]})
        self.assertNotIn("authorization", self.loopback_requests(server)[0]["headers"])
        self.assertFalse(ModelConfig.objects.exists())
        self.save_config(key="")
        response = self.post_json(self.client, data={"base_url": self.base_url(server)})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("authorization", self.loopback_requests(server)[1]["headers"])
        self.assertEqual(ModelConfig.objects.count(), 1)

    def test_catalog_provider_errors_are_sanitized(self):
        marker = "upstream-secret-body"
        cases = (
            (401, "provider_auth_failed", 401, "鉴权失败"),
            (404, "provider_not_found", 404, "手动填写"),
            (429, "provider_rate_limited", 429, "手动填写"),
            (500, "provider_error", 502, "HTTP 500"),
        )
        responses = [
            {"status": status, "body": f"<html>{marker} {self.saved_key}</html>".encode()}
            for status, _, _, _ in cases
        ]
        responses += [
            models_response([], raw=f"<html>{marker} {self.saved_key}</html>"),
            models_response([], status=302, raw=b"", headers={"Location": "/elsewhere"}),
        ]
        server = self.start_loopback(responses)
        config = self.save_config(base_url=self.base_url(server))
        for status, code, expected_status, expected_text in cases:
            with self.subTest(status=status):
                response = self.post_json(self.client, data={"base_url": self.base_url(server)})
                message = self.assert_catalog_error(response, expected_status, code)
                self.assertIn(expected_text, message)
                self.assertNotIn(self.saved_key, message)
                self.assertNotIn(marker, message)
                self.assertNotIn(self.saved_key, response.content.decode())
        response = self.post_json(self.client, data={"base_url": self.base_url(server)})
        message = self.assert_catalog_error(response, 502, "provider_invalid_response")
        self.assertNotIn(self.saved_key, message)
        self.assertNotIn(marker, message)
        response = self.post_json(self.client, data={"base_url": self.base_url(server)})
        message = self.assert_catalog_error(response, 400, "provider_redirect")
        self.assertIn("重定向", message)
        self.assertNotIn(self.saved_key, message)
        config.refresh_from_db()
        self.assertEqual(config.base_url, self.base_url(server))
        self.assertEqual(len(self.loopback_requests(server)), len(responses))

    def test_catalog_empty_list_and_dirty_entries(self):
        key = self.saved_key
        raw = json.dumps({"object": "list", "data": [
            {"id": "deepseek-flash"},
            {"id": "deepseek-flash"},
            {"id": None},
            {"id": "bad\u0007model"},
            {"id": key},
            {"id": "deepseek-reasoner"},
        ]})
        server = self.start_loopback([
            models_response([], raw='{"object":"list","data":[]}'),
            models_response([], raw=raw),
        ])
        self.save_config(base_url=self.base_url(server))
        response = self.post_json(self.client, data={"base_url": self.base_url(server)})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"models": []})
        response = self.post_json(self.client, data={"base_url": self.base_url(server)})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"models": ["deepseek-flash", "deepseek-reasoner"]})
        self.assertNotIn(key, response.content.decode())

    def test_catalog_timeout_is_sanitized(self):
        server = self.start_loopback([{"status": 200, "body": b'{"data": []}', "delay": 0.2}])
        self.save_config(base_url=self.base_url(server))
        with patch("workspace.model_catalog.MODEL_CATALOG_TIMEOUT", 0.05):
            response = self.post_json(self.client, data={"base_url": self.base_url(server)})
        message = self.assert_catalog_error(response, 504, "provider_timeout")
        self.assertIn("超时", message)
        self.assertIn("手动填写", message)
        self.assertNotIn(self.saved_key, message)
        self.assertNotIn(self.saved_key, response.content.decode())
