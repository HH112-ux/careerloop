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
        "max_tokens": 1,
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
            conn.request("POST", url.path + "/chat/completions", payload, headers)
            response = conn.getresponse()
            if response.status in (401, 403):
                return False, "鉴权失败，请检查 API Key 和模型权限。"
            if response.status != 200:
                return False, f"服务返回 HTTP {response.status}，请检查接口地址与模型名称。"
            data = json.loads(response.read(65536))
            if isinstance(data["choices"][0]["message"], dict):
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


def model_connection(url):
    """Pin the vetted address while retaining the original TLS and Host name."""
    local = url.hostname in ("localhost", "127.0.0.1", "::1")
    port = url.port or (443 if url.scheme == "https" else 80)
    conn = http.client.HTTPConnection(url.hostname, port, timeout=12)
    for _, _, _, _, address in socket.getaddrinfo(url.hostname, port, type=socket.SOCK_STREAM):
        ip = ipaddress.ip_address(address[0])
        if not (ip.is_loopback if local else ip.is_global and not ip.is_multicast):
            continue
        try:
            conn.sock = socket.create_connection((str(ip), port), timeout=12)
        except OSError:
            continue
        if url.scheme == "https":
            conn.sock = ssl.create_default_context().wrap_socket(conn.sock, server_hostname=url.hostname)
        return closing(conn)
    raise ConnectionError
