import http.client
import ipaddress
import json
import socket
import ssl
from contextlib import closing
from urllib.parse import urlsplit

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.views.decorators.debug import sensitive_variables

from .models import ModelConfig

PROBE_MAX_TOKENS = 32
REQUEST_TIMEOUT = 12


def uses_local_qwen(config):
    # Only this Ollama endpoint and model were verified with structured output.
    return (config.base_url == "http://127.0.0.1:11434/v1"
            and config.model == "qwen3.5:9b-mlx" and not config.encrypted_key)


@sensitive_variables()
def probe(config):
    url = urlsplit(config.base_url)
    headers = {"Content-Type": "application/json"}
    payload = json.dumps({
        "model": config.model,
        "messages": [{"role": "user", "content": "Hi"}],
        "max_tokens": PROBE_MAX_TOKENS,
    })
    try:
        if config.encrypted_key:
            key = Fernet(settings.MODEL_ENCRYPTION_KEY).decrypt(config.encrypted_key.encode())
            headers["Authorization"] = "Bearer " + key.decode()
        with model_connection(url) as conn:
            if not ModelConfig.objects.filter(
                pk=config.pk, user_id=config.user_id, user__is_active=True,
                base_url=config.base_url, model=config.model, encrypted_key=config.encrypted_key,
            ).exists():
                return False, "模型配置已失效，请重新核对。"
            conn.request("POST", endpoint_path(url, "chat/completions"), payload, headers)
            response = conn.getresponse()
            if response.status in (401, 403):
                return False, "鉴权失败，请检查 API Key 和模型权限。"
            if response.status == 400:
                return False, (
                    "服务返回 HTTP 400：测试请求 POST …/chat/completions"
                    f"（JSON 含 model、messages、max_tokens={PROBE_MAX_TOKENS}）未被接受。"
                    "请检查 Base URL、模型名称及服务是否支持该参数。"
                )
            if response.status == 404:
                return False, "服务返回 HTTP 404，请检查 Base URL 的路径（例如是否需要 /v1）与模型名称。"
            if response.status == 402:
                return False, "服务返回 HTTP 402，请检查账户余额或计费状态。"
            if response.status == 429:
                return False, "服务返回 HTTP 429，请求过于频繁或额度受限，请稍后重试。"
            if response.status >= 500:
                return False, f"服务暂时不可用（HTTP {response.status}），请稍后重试。"
            if response.status != 200:
                return False, f"服务返回 HTTP {response.status}，请检查接口地址、模型名称与服务状态。"
            data = json.loads(response.read(65536))
            message = data["choices"][0]["message"]
            if isinstance(message, dict) and any(
                key in message for key in ("content", "reasoning_content", "tool_calls", "function_call")
            ):
                return True, "连接成功，模型已响应。"
    except InvalidToken:
        return False, "无法解密，请重新填写密钥。"
    except TimeoutError:
        return False, "连接超时，请确认模型已启动后重试。"
    except (OSError, http.client.HTTPException, UnicodeError):
        return False, "无法连接，请检查地址、网络和服务状态。"
    except (ValueError, KeyError, IndexError, TypeError, RecursionError):
        pass
    return False, "响应不符合 OpenAI 对话接口格式，请检查配置。"


def endpoint_path(url, suffix):
    base_path = url.path.rstrip("/")
    return f"{base_path}/{suffix.lstrip('/')}"


def model_connection(url, timeout=None):
    """Pin the vetted address while retaining the original TLS and Host name."""
    if timeout is None:
        timeout = REQUEST_TIMEOUT
    local = url.hostname in ("localhost", "127.0.0.1", "::1")
    port = url.port or (443 if url.scheme == "https" else 80)
    if url.scheme == "https":
        conn = http.client.HTTPSConnection(url.hostname, port, timeout=timeout)
    else:
        conn = http.client.HTTPConnection(url.hostname, port, timeout=timeout)
    for _, _, _, _, address in socket.getaddrinfo(url.hostname, port, type=socket.SOCK_STREAM):
        ip = ipaddress.ip_address(address[0])
        if not (ip.is_loopback if local else ip.is_global and not ip.is_multicast):
            continue
        try:
            conn.sock = socket.create_connection((str(ip), port), timeout=timeout)
        except OSError:
            continue
        if url.scheme == "https":
            conn.sock = ssl.create_default_context().wrap_socket(conn.sock, server_hostname=url.hostname)
        return closing(conn)
    raise ConnectionError
