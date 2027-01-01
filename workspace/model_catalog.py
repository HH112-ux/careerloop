import http.client
import json
from urllib.parse import urlsplit

from django.views.decorators.debug import sensitive_variables

from .probe import endpoint_path, model_connection

MAX_MODELS_RESPONSE_BYTES = 262144
MAX_MODELS = 500
MAX_MODEL_ID_LENGTH = 160
MODEL_CATALOG_TIMEOUT = 12


class ModelCatalogError(Exception):
    def __init__(self, code, message, status=502):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def _read_limited(response):
    length = response.getheader("Content-Length")
    if length:
        try:
            if int(length) > MAX_MODELS_RESPONSE_BYTES:
                raise ModelCatalogError(
                    "provider_response_too_large",
                    "模型列表响应过大，已停止读取；请手动填写模型名称。",
                )
        except ValueError:
            pass
    raw = response.read(MAX_MODELS_RESPONSE_BYTES + 1)
    if len(raw) > MAX_MODELS_RESPONSE_BYTES:
        raise ModelCatalogError(
            "provider_response_too_large",
            "模型列表响应过大，已停止读取；请手动填写模型名称。",
        )
    return raw


def parse_models(envelope, api_key=""):
    if not isinstance(envelope, dict) or not isinstance(envelope.get("data"), list):
        raise ModelCatalogError(
            "provider_invalid_response",
            "模型列表响应不符合 OpenAI 接口格式，请手动填写模型名称或检查接口地址。",
        )
    models = []
    seen = set()
    for item in envelope["data"]:
        if len(models) >= MAX_MODELS:
            break
        if not isinstance(item, dict):
            continue
        value = item.get("id")
        if not isinstance(value, str):
            continue
        model_id = value.strip()
        if not model_id or len(model_id) > MAX_MODEL_ID_LENGTH:
            continue
        if any(not char.isprintable() for char in model_id):
            continue
        if api_key and (model_id == api_key or (len(api_key) >= 8 and api_key in model_id)):
            continue
        if model_id in seen:
            continue
        seen.add(model_id)
        models.append(model_id)
    return models


@sensitive_variables("api_key")
def discover_models(base_url, api_key=""):
    if api_key and (not api_key.isascii() or not api_key.isprintable()):
        raise ModelCatalogError("invalid_request", "请检查密钥格式。", 400)
    url = urlsplit(base_url)
    try:
        port = url.port
    except ValueError:
        port = 0
    if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
            or url.query or url.fragment or "\\" in base_url or port == 0):
        raise ModelCatalogError("invalid_request", "请填写有效的 HTTP(S) 接口地址。", 400)
    if url.scheme == "http" and url.hostname not in ("localhost", "127.0.0.1", "::1"):
        raise ModelCatalogError("invalid_request", "仅本机模型可使用 HTTP，其他服务请使用 HTTPS。", 400)
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    try:
        with model_connection(url, timeout=MODEL_CATALOG_TIMEOUT) as conn:
            conn.request("GET", endpoint_path(url, "models"), headers=headers)
            response = conn.getresponse()
            status = response.status
            if status in (301, 302, 303, 307, 308):
                raise ModelCatalogError(
                    "provider_redirect",
                    f"模型列表地址返回重定向（HTTP {status}），请填写最终接口地址后重试。",
                    400,
                )
            if status in (401, 403):
                raise ModelCatalogError(
                    "provider_auth_failed",
                    "鉴权失败，请检查该接口地址对应的 API Key 和模型权限。",
                    401,
                )
            if status == 404:
                raise ModelCatalogError(
                    "provider_not_found",
                    "服务未提供模型列表（HTTP 404）；请检查 Base URL，或直接手动填写模型名称。",
                    404,
                )
            if status == 429:
                raise ModelCatalogError(
                    "provider_rate_limited",
                    "模型列表请求被限流（HTTP 429），请稍后重试或手动填写模型名称。",
                    429,
                )
            if status != 200:
                raise ModelCatalogError(
                    "provider_error",
                    f"模型列表服务返回 HTTP {status}，请检查 Base URL，或手动填写模型名称。",
                )
            raw = _read_limited(response)
    except ModelCatalogError:
        raise
    except TimeoutError:
        raise ModelCatalogError(
            "provider_timeout",
            "获取模型列表超时，请检查服务状态，或手动填写模型名称后重试。",
            504,
        ) from None
    except (OSError, http.client.HTTPException, UnicodeError):
        raise ModelCatalogError(
            "provider_unreachable",
            "无法连接模型服务，请检查接口地址、网络，或手动填写模型名称。",
        ) from None
    try:
        envelope = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError, RecursionError):
        raise ModelCatalogError(
            "provider_invalid_response",
            "模型列表响应不是有效 JSON，请手动填写模型名称或检查接口地址。",
        ) from None
    return parse_models(envelope, api_key)
