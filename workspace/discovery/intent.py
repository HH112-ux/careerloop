import http.client
import json
import re
from urllib.parse import urlsplit

from cryptography.fernet import Fernet, InvalidToken
from django import forms
from django.conf import settings
from django.core import signing
from django.db import transaction
from django.utils.crypto import salted_hmac
from django.views.decorators.debug import sensitive_variables

from workspace.models import ModelConfig
from workspace.probe import model_connection, uses_local_qwen
from .source import TOPIC_CHOICES

PURPOSE = "求职意向解析"
FIELDS = "仅用户主动提交的求职意向文字"
RULES = {"city": "工作城市", "days": "每周最多出勤天数", "salary": "最低月薪",
         "remote": "允许远程或混合办公"}
LEVELS = [("hard", "硬条件"), ("prefer", "偏好")]
CURRENCY_CHOICES = [("", "未指定（不比较）"), ("CNY", "人民币 CNY"), ("SEK", "瑞典克朗 SEK")]
PERIOD_CHOICES = [("", "未指定"), ("monthly", "月薪"), ("daily", "日薪")]
PROMPT = (
    "仅解析用户描述，返回 JSON 对象，不要代码块。严格包含以下键，未提及用空字符串，"
    "不猜测、不换算货币。topic 是检索主题：当描述提到国内岗位方向时必须选择最匹配的中文项"
    "（例如“数据分析实习”填“数据分析”），否则取空字符串或英文项 python, java, data, "
    "software, design, marketing, internship。可用中文项：数据分析、Python、Java、后端开发、"
    "前端开发、算法、人工智能、产品经理、运营、测试。"
    "city 为工作城市原名（例如上海、北京、杭州、深圳；瑞典岗位用市镇原名），"
    "days 为每周最多能出勤的整数天数，salary 为最低月薪整数（按描述原币种；仅提到日薪时留空），"
    "salary_currency 仅在描述明确提到人民币/CNY/元 或 克朗/SEK 时填 CNY 或 SEK，未提及填空字符串，"
    "不猜测；salary_period 为 monthly（月薪）或 daily（日薪，且 salary 留空），未提及填空字符串。"
    "remote 要求允许远程或混合时填 yes。city,days,salary,remote 各有同名加 _level 的键，"
    "必须是 hard 或 prefer；明确必须填 hard，偏好或未明确时填 prefer。"
)


class Description(forms.Form):
    description = forms.CharField(label="求职意向", max_length=800, widget=forms.Textarea(
        attrs={"rows": 3, "placeholder": "例如，想找上海的数据分析实习，每周最多出勤 5 天。"}))
    consent = forms.BooleanField(required=False, label="授权按上述范围发送，直到撤回或范围变化")

    def clean_description(self):
        value = self.cleaned_data["description"]
        if re.search(r"@|https?://|(?:\d[ .()+-]*){7}", value, re.I):
            raise forms.ValidationError("请先去掉联系方式、链接或长号码。")
        return value


class Conditions(forms.Form):
    topic = forms.ChoiceField(label="检索主题", required=False,
                              choices=[("", "不限主题"), *((k, k) for k in TOPIC_CHOICES)])
    city = forms.CharField(label=RULES["city"], max_length=80, required=False)
    days = forms.IntegerField(label=RULES["days"], min_value=1, max_value=7, required=False)
    salary = forms.IntegerField(label=RULES["salary"], min_value=1, max_value=999999, required=False)
    salary_currency = forms.ChoiceField(label="薪资币种", required=False, choices=CURRENCY_CHOICES)
    salary_period = forms.ChoiceField(label="薪资周期", required=False, choices=PERIOD_CHOICES)
    remote = forms.ChoiceField(label=RULES["remote"], required=False,
                               choices=[("", "不限定"), ("yes", "是")])
    city_level = forms.ChoiceField(choices=LEVELS, initial="prefer")
    days_level = forms.ChoiceField(choices=LEVELS, initial="prefer")
    salary_level = forms.ChoiceField(choices=LEVELS, initial="prefer")
    remote_level = forms.ChoiceField(choices=LEVELS, initial="prefer")

    def pairs(self):
        return [(self[k], self[k + "_level"]) for k in RULES]

    def clean(self):
        data = super().clean()
        for key in RULES:
            if not data.get(key):
                data[key + "_level"] = "prefer"
        if not data.get("salary"):
            data["salary_currency"] = ""
            data["salary_period"] = ""
        else:
            data["salary_currency"] = str(data.get("salary_currency") or "").strip().upper()
            data["salary_period"] = str(data.get("salary_period") or "").strip().lower() or "monthly"
        return data


def scope(config):
    return salted_hmac("discovery", json.dumps([config.base_url, config.model, PURPOSE, FIELDS]),
                       algorithm="sha256").hexdigest()


def ticket(config):
    return signing.dumps([config.pk, config.consent_revision, scope(config)], salt="intent")


@transaction.atomic
def authorize(user, token, consent):
    config = ModelConfig.objects.select_for_update().get(user=user, enabled=True)
    if signing.loads(token, salt="intent") != [config.pk, config.consent_revision, scope(config)]:
        raise PermissionError
    if consent:
        config.intent_scope = scope(config)
        config.save(update_fields=["intent_scope"])
    if config.intent_scope != scope(config):
        raise PermissionError
    return config


def validate(data):
    if not isinstance(data, dict):
        raise ValueError
    data = dict(data)
    data.pop("topic_level", None)
    data.setdefault("salary_currency", "")
    data.setdefault("salary_period", "")
    if data.keys() != Conditions.base_fields.keys():
        raise ValueError
    for key in RULES:
        if data[key] is None:
            data[key] = ""
        if data[key + "_level"] is None:
            data[key + "_level"] = ""
    for key in ("salary_currency", "salary_period"):
        if data[key] is None:
            data[key] = ""
        if isinstance(data[key], str):
            data[key] = data[key].strip()
    if isinstance(data["salary_currency"], str):
        data["salary_currency"] = data["salary_currency"].upper()
    if isinstance(data["salary_period"], str):
        data["salary_period"] = data["salary_period"].lower()
    if isinstance(data["remote"], bool):
        data["remote"] = "yes" if data["remote"] else ""
    elif isinstance(data["remote"], str):
        remote = data["remote"].strip().casefold()
        if remote in ("yes", "true", "是"):
            data["remote"] = "yes"
        elif remote in ("", "no", "false", "否", "无"):
            data["remote"] = ""
    for key, value in data.items():
        if key in ("days", "salary"):
            if value != "" and type(value) is not int:
                raise ValueError
        elif not isinstance(value, str) or "\x00" in value:
            raise ValueError
    for key in RULES:
        level = key + "_level"
        if data[key] == "":
            if data[level] not in ("", "prefer", "hard"):
                raise ValueError
            data[level] = "prefer"
        else:
            if isinstance(data[key], str) and not data[key].strip():
                raise ValueError
            if data[level] == "":
                data[level] = "prefer"
            elif data[level] not in ("prefer", "hard"):
                raise ValueError
    draft = Conditions(data)
    if not draft.is_valid():
        raise ValueError
    return draft.cleaned_data


def _intent_response_format():
    def enum(values):
        return {"type": "string", "enum": list(values)}

    number = {"anyOf": [{"type": "integer"}, enum([""])]}
    properties = {
        "topic": enum(["", *TOPIC_CHOICES]),
        "city": {"type": "string"},
        "days": number,
        "salary": number,
        "salary_currency": enum(key for key, _ in CURRENCY_CHOICES),
        "salary_period": enum(key for key, _ in PERIOD_CHOICES),
        "remote": enum(["", "yes"]),
        **{key + "_level": enum(["prefer", "hard"]) for key in RULES},
    }
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "intent", "strict": True,
            "schema": {"type": "object", "properties": properties,
                       "required": list(properties), "additionalProperties": False},
        },
    }


@sensitive_variables()
def parse(user, form, token):
    try:
        config = authorize(user, token, form.cleaned_data["consent"])
        url = urlsplit(config.base_url)
        payload = {
            "model": config.model,
            "messages": [
                {"role": "system", "content": PROMPT},
                {"role": "user", "content": form.cleaned_data["description"]},
            ],
            "max_tokens": 500,
        }
        if url.hostname in ("localhost", "127.0.0.1", "::1"):
            payload["reasoning_effort"] = "none"
        if uses_local_qwen(config):
            payload["temperature"] = 0
            payload["response_format"] = _intent_response_format()
            payload["messages"][0]["content"] += (
                "只填模板规定的字段。只有明确强制的条件才用 hard。意愿、希望及未强调必须的城市均为 prefer。"
                "无薪资信息时薪资、币种和周期全留空。允许远程的偏好也填 yes。"
            )
        body = json.dumps(payload)
        with model_connection(url) as conn:
            # Re-check after DNS/TLS setup, including manual retries.
            config = authorize(user, token, False)
            headers = {"Content-Type": "application/json"}
            if config.encrypted_key:
                key = Fernet(settings.MODEL_ENCRYPTION_KEY).decrypt(config.encrypted_key.encode())
                headers["Authorization"] = "Bearer " + key.decode()
            conn.request("POST", url.path + "/chat/completions", body, headers)
            response = conn.getresponse()
            if response.status != 200:
                raise ValueError
            content = json.loads(response.read(65536))["choices"][0]["message"]["content"]
            result = validate(json.loads(content))
            authorize(user, token, False)
            return result
    except (PermissionError, ModelConfig.DoesNotExist, signing.BadSignature):
        form.add_error(None, "模型未启用、授权已撤回或范围已变化。请核对后重新授权。")
    except (OSError, http.client.HTTPException, InvalidToken, ValueError, KeyError,
            IndexError, RecursionError, TypeError):
        form.add_error(None, "模型连接失败或草稿字段无效，意向未保存。请重试或手动核对条件。")
