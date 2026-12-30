"""OpenAI-compatible BYO model adapter for M4. No automatic retries or logs."""
import http.client
import json
from urllib.parse import urlsplit

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.views.decorators.debug import sensitive_variables

from workspace.probe import model_connection

MAX_RESPONSE_BYTES = 131072


class ProviderError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


class OpenAICompatibleProvider:
    name = "openai-compatible"

    def __init__(self, config):
        self.config = config

    @sensitive_variables("messages", "payload", "body", "headers", "key")
    def complete(self, messages, *, before_request):
        url = urlsplit(self.config.base_url)
        headers = {"Content-Type": "application/json; charset=utf-8"}
        payload = {
            "model": self.config.model,
            "messages": messages,
            "max_tokens": 2400,
        }
        if url.hostname in ("localhost", "127.0.0.1", "::1"):
            payload["reasoning_effort"] = "none"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            if self.config.encrypted_key:
                key = Fernet(settings.MODEL_ENCRYPTION_KEY).decrypt(
                    self.config.encrypted_key.encode()
                )
                headers["Authorization"] = "Bearer " + key.decode()
        except (InvalidToken, UnicodeError):
            raise ProviderError(
                "auth_failed",
                "模型密钥无法解密，请重新保存密钥后重试。",
            ) from None

        try:
            before_request()
            with model_connection(url) as conn:
                # Re-check after DNS/TLS setup, immediately before sending any bytes.
                before_request()
                conn.request("POST", url.path + "/chat/completions", body, headers)
                response = conn.getresponse()
                if response.status in (401, 403):
                    raise ProviderError(
                        "auth_failed",
                        "模型鉴权失败，请检查 API Key、模型权限和启用状态。",
                    )
                if response.status != 200:
                    raise ProviderError(
                        "provider_error",
                        f"模型服务返回 HTTP {response.status}，未应用本次结果。请检查配置后重试。",
                    )
                raw = response.read(MAX_RESPONSE_BYTES + 1)
        except ProviderError:
            raise
        except (TimeoutError, OSError, http.client.HTTPException, UnicodeError):
            raise ProviderError(
                "network_failed",
                "模型连接失败或超时，请检查服务状态后重试。",
            ) from None

        if len(raw) > MAX_RESPONSE_BYTES:
            raise ProviderError("invalid_response", "模型响应过大，未应用本次结果。")
        try:
            envelope = json.loads(raw.decode("utf-8"))
            content = envelope["choices"][0]["message"]["content"]
        except (UnicodeError, ValueError, TypeError, KeyError, IndexError, RecursionError):
            raise ProviderError(
                "invalid_response",
                "模型响应不符合 OpenAI 对话接口格式，未应用本次结果。请重试。",
            ) from None
        if not isinstance(content, str):
            raise ProviderError(
                "invalid_response",
                "模型响应缺少文本内容，未应用本次结果。请重试。",
            )
        return content


def get_provider(config):
    factory = getattr(settings, "MATCH_PROVIDER_FACTORY", None)
    if factory is not None:
        return factory(config)
    return OpenAICompatibleProvider(config)
