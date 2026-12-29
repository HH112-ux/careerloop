"""Permitted job sources. See docs/07-job-discovery.md."""
import http.client
import json
import re
import ssl
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import truststore
from django.utils import timezone

from workspace.models import SourceGate
from . import jobflow

SOURCE = "JobSearch"
TOPICS = ("python", "java", "data", "software", "design", "marketing", "internship")
SHIXISENG = "Shixiseng"
BOSS = "BOSS"
CN_TOPICS = ("数据分析", "Python", "Java", "后端开发", "前端开发", "算法", "人工智能", "产品经理", "运营", "测试")
CN_TOPIC_ALIASES = {
    "python": "Python", "java": "Java", "data": "数据分析", "software": "后端开发",
    "design": "前端开发", "marketing": "运营", "internship": "实习",
}
TOPIC_CHOICES = TOPICS + CN_TOPICS
CN_SUPPORTED = frozenset(CN_TOPICS) | frozenset(CN_TOPIC_ALIASES)
CN_REVIEW_BY = date(2027, 1, 29)
PURPOSES = frozenset({"search", "display", "store", "analysis"})
DERIVED_FIELDS = frozenset({
    "days", "days_quote", "salary", "salary_quote", "remote",
    "salary_min", "salary_max", "salary_unit", "currency", "city_normalized",
})
DAY_TERM = re.compile(
    r"每周至少([一二三四五六七1-7])天|"
    r"(?:required:\s*)?at least ([1-7]) days (?:per|a) week|"
    r"minst ([1-7]) dagar (?:per|i) veckan?", re.I)


@dataclass(frozen=True)
class Policy:
    purposes: frozenset
    review_by: date
    search: Callable
    contextual: bool = False
    topics: tuple = ()
    label: str = ""
    permission: str = "CC0"

    def allows(self, *purposes):
        return timezone.localdate() < self.review_by and self.purposes.issuperset(purposes)

    def supports(self, conditions):
        topic = (conditions or {}).get("topic") or ""
        return not topic or not self.topics or topic in self.topics


class Restricted(Exception):
    pass


def source_time(value):
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=ZoneInfo("Europe/Stockholm"))


def disclosed_terms(text, salary):
    """Use only unambiguous, standalone requirements. Keep the source wording."""
    days, salaries = set(), {}
    day_quote = None
    for line in text.splitlines():
        line = line.strip(" \t-•")
        # Collect every mention, even inside a prefix such as “要求每周至少四天，”.
        # Only a standalone requirement may supply affirmative evidence.
        for match in DAY_TERM.finditer(line):
            digit = next(x for x in match.groups() if x)
            days.add(int(digit) if digit.isdigit() else "一二三四五六七".index(digit) + 1)
            if line[match.end():] not in ("", ".", "。"):
                continue
            if not match.start() or (match[1] and re.fullmatch(r"要求(?:[^。；;，,]+[，,])?\s*", line[:match.start()])):
                day_quote = line
    for line in (salary or "").splitlines():
        match = re.fullmatch(
            r"(?:lön:\s*|salary:\s*)?([1-9]\d{0,2}(?:[ \xa0]?\d{3})?)\s*"
            r"(?:kr|sek)\s*(?:/|per )\s*(?:mån(?:ad)?|month)\.?", line.strip(), re.I)
        if match:
            salaries[int("".join(match[1].split()))] = line.strip()
    data = {}
    if day_quote and len(days) == 1:
        data["days"], data["days_quote"] = days.pop(), day_quote
    if len(salaries) == 1:
        data["salary"], data["salary_quote"] = next(iter(salaries.items()))
    return data


def posting(row):
    key = row["id"]
    link = row["webpage_url"]
    if not key.isdecimal() or link != f"https://arbetsformedlingen.se/platsbanken/annonser/{key}":
        raise ValueError("unexpected posting identifier")
    title, company, text = row["headline"], row["employer"]["name"], row["description"]["text"]
    if not all(isinstance(s, str) and s.strip() for s in (title, company, text)):
        raise ValueError("incomplete job")
    dates = [source_time(row.get(k)) for k in ("application_deadline", "last_publication_date")]
    published = row.get("publication_date")
    source_time(published)  # reject malformed source dates
    mode = (row.get("workplace_model") or {}).get("label")
    terms = disclosed_terms(text, row.get("salary_description"))
    return {
        "external_id": key,
        "expires_at": min(filter(None, dates), default=None),
        "version": {
            "title": title, "company": company, "link": link, "text": text,
            "metadata": {
                "published": published, "timestamp": row.get("timestamp"),
                "city": (row.get("workplace_address") or {}).get("municipality"),
                "mode": mode,
                "remote": {"Arbete på plats": False, "Hybridarbete": True,
                           "Distansarbete": True}.get(mode),
                "salary_description": row.get("salary_description"),
                "currency": "SEK" if "salary" in terms else None,
                "salary_unit": "monthly" if "salary" in terms else "unknown",
                "channel": row["source_type"],
                **terms,
            },
        },
    }


def search(topic):
    if topic and topic not in TOPICS:
        raise ValueError("unsupported topic")
    params = {"q": topic} if topic else {}
    params["limit"] = 10
    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    conn = http.client.HTTPSConnection("jobsearch.api.jobtechdev.se", timeout=12, context=context)
    try:
        conn.request("GET", "/search?" + urlencode(params), headers={"Accept": "application/json"})
        response = conn.getresponse()
        if (300 <= response.status < 500 and response.status != 408
                or "html" in response.getheader("Content-Type", "").lower()):
            raise Restricted
        if response.status != 200:
            raise ConnectionError
        payload = response.read(2_000_001)
        if payload.lstrip().startswith(b"<"):
            raise Restricted
        if len(payload) > 2_000_000:
            raise ValueError("unexpected response size")
        data = json.loads(payload)
        if "captcha" in data or "challenge" in data:
            raise Restricted
        hits = data["hits"]
        if not isinstance(hits, list):
            raise ValueError("invalid hits")
        rows = []
        for row in hits:
            if row["source_type"] != "VIA_JOBPOSTING":
                continue
            if row["removed"] is True:
                rows.append({"external_id": row["id"], "removed": True})
            elif row["removed"] is False:
                rows.append(posting(row))
            else:
                raise ValueError("unknown job status")
        return rows
    finally:
        conn.close()


def _cn_search(source_name, conditions):
    topic = str((conditions or {}).get("topic") or "").strip()
    keyword = CN_TOPIC_ALIASES.get(topic, topic)
    if topic and topic not in CN_SUPPORTED:
        raise ValueError("unsupported topic")
    city = str((conditions or {}).get("city") or "").strip()
    if len(city) > 40 or any(ord(char) < 32 for char in city):
        raise ValueError("invalid city")
    try:
        return jobflow.search(source_name, keyword, city)
    except jobflow.JobFlowDenied as exc:
        raise Restricted from exc


def search_shixiseng(conditions):
    return _cn_search(SHIXISENG, conditions)


def search_boss(conditions):
    return _cn_search(BOSS, conditions)


SOURCES = {
    SOURCE: Policy(PURPOSES, date(2027, 3, 29), search, topics=TOPICS,
                   label="JobSearch", permission="CC0"),
    SHIXISENG: Policy(PURPOSES, CN_REVIEW_BY, search_shixiseng, contextual=True,
                      topics=CN_SUPPORTED, label="实习僧",
                      permission="Owner 授权采集（平台条款待复核）"),
    BOSS: Policy(PURPOSES, CN_REVIEW_BY, search_boss, contextual=True,
                 topics=CN_SUPPORTED, label="BOSS直聘",
                 permission="Owner 授权采集（平台条款待复核）"),
}


def permission_for(source):
    policy = SOURCES.get(source)
    return policy.permission if policy else "用户提供"


def allowed(source, *purposes):
    if source not in SOURCES or not SOURCES[source].allows(*purposes):
        return False
    return not SourceGate.objects.filter(source=source, paused=True).exists()
