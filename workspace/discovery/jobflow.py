"""Thin adapter for the vendored JobFlow collectors (MIT, lvzaixian/jobflow a1c6775)."""

import json
import os
import re
import shutil
import subprocess
import unicodedata
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.conf import settings
from django.utils import timezone

SCRIPTS_DIR = Path(__file__).resolve().parent / "vendor" / "jobflow"
SCRIPT_NAMES = {"shixiseng_collect", "boss_collect"}
RESULT_PREFIX = "__JOBFLOW_RESULT__:"
DEFAULT_MAX_JOBS = 3
DEFAULT_TIMEOUT = 180
SHANGHAI = ZoneInfo("Asia/Shanghai")


class JobFlowError(RuntimeError):
    pass


class JobFlowDenied(JobFlowError):
    def __init__(self, status, message=""):
        super().__init__(message or status)
        self.status = status
        self.message = message


def max_jobs():
    try:
        return max(1, min(10, int(os.getenv("JOBFLOW_MAX_JOBS", DEFAULT_MAX_JOBS))))
    except ValueError:
        return DEFAULT_MAX_JOBS


def _ego_browser():
    binary = shutil.which("ego-browser")
    if binary:
        return binary
    candidate = Path.home() / ".local" / "bin" / "ego-browser"
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return str(candidate)
    return None


def _write_private(path, text):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)


def _parse_result(stdout, output_path):
    if output_path.is_file():
        try:
            data = json.loads(output_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            pass
    for line in reversed((stdout or "").splitlines()):
        if line.startswith(RESULT_PREFIX):
            try:
                data = json.loads(line[len(RESULT_PREFIX):])
                if isinstance(data, dict):
                    return data
            except ValueError:
                pass
    return None


def run_collector(script, config, *, timeout=None):
    if script not in SCRIPT_NAMES:
        raise ValueError("unsupported JobFlow collector")
    entry = SCRIPTS_DIR / f"{script}.mjs"
    prelude = SCRIPTS_DIR / "_shared.mjs"
    if not entry.is_file() or not prelude.is_file():
        raise JobFlowError("JobFlow scripts are unavailable")
    binary = _ego_browser()
    if not binary:
        raise JobFlowError("ego-browser is unavailable")
    runs_root = settings.PRIVATE_DIR / "jobflow-runs"
    runs_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    runs_root.chmod(0o700)
    run_dir = runs_root / f"{script}-{uuid4().hex}"
    run_dir.mkdir(mode=0o700)
    output_path = run_dir / "result.json"
    checkpoint_path = run_dir / "checkpoint.json"
    config_path = run_dir / "config.json"
    run_config = {
        **config,
        "output_path": str(output_path),
        "_checkpoint_path": str(checkpoint_path),
    }
    _write_private(config_path, json.dumps(run_config, ensure_ascii=False))
    program = (
        f"const __JOBFLOW_CONFIG_PATH__ = {json.dumps(str(config_path))};\n"
        + prelude.read_text(encoding="utf-8").rstrip()
        + "\n"
        + entry.read_text(encoding="utf-8")
    )
    try:
        process = subprocess.run(
            [binary, "nodejs"], input=program, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout or DEFAULT_TIMEOUT, check=False,
        )
    except subprocess.TimeoutExpired:
        result = _parse_result("", output_path)
        if result is not None and result.get("records"):
            result["status"] = "partial"
            result.setdefault("stop_reason", "timeout_recovered")
            return result
        raise JobFlowError("JobFlow collector timed out")
    _write_private(run_dir / "stdout.log", process.stdout or "")
    _write_private(run_dir / "stderr.log", process.stderr or "")
    result = _parse_result(process.stdout, output_path) or _parse_result(process.stderr, output_path)
    if result is None:
        raise JobFlowError(f"JobFlow collector produced no result (exit {process.returncode})")
    return result


def _normalize_jd(text):
    value = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in value.split("\n")]
    value = "\n".join(lines).strip()
    return re.sub(r"\n{4,}", "\n\n\n", value)


def parse_cny_salary(text):
    """Parse visible salary text; daily pay is never converted to a monthly figure."""
    raw = str(text or "").strip()
    result = {"unit": "unknown", "min": None, "max": None,
              "monthly": None, "monthly_max": None}
    if not raw or "面议" in raw:
        return result
    value = unicodedata.normalize("NFKC", raw).replace(",", "").replace("，", "")
    daily = re.search(
        r"(\d+(?:\.\d+)?)\s*(?:[-~–—至到]\s*(\d+(?:\.\d+)?))?\s*元?\s*[/／每]\s*[天日]", value)
    if daily:
        low = float(daily.group(1))
        high = float(daily.group(2)) if daily.group(2) else low
        result.update(unit="daily", min=int(round(low)), max=int(round(max(low, high))))
        return result
    monthly_k = (
        re.search(r"(\d+(?:\.\d+)?)\s*[kK千]\s*[-~–—至到]\s*(\d+(?:\.\d+)?)\s*[kK千]", value)
        or re.search(r"(\d+(?:\.\d+)?)\s*[-~–—至到]\s*(\d+(?:\.\d+)?)\s*[kK千]", value)
        or re.search(r"(\d+(?:\.\d+)?)\s*[kK千]", value)
    )
    if monthly_k:
        low = float(monthly_k.group(1)) * 1000
        high = float(monthly_k.group(2) or monthly_k.group(1)) * 1000
        result.update(unit="monthly", min=int(round(low)), max=int(round(max(low, high))),
                      monthly=int(round(low)), monthly_max=int(round(max(low, high))))
        return result
    monthly = re.search(
        r"(\d{3,6})\s*(?:[-~–—至到]\s*(\d{3,6}))?\s*元?\s*[/／每]\s*月", value)
    if monthly:
        low = float(monthly.group(1))
        high = float(monthly.group(2) or monthly.group(1))
        result.update(unit="monthly", min=int(low), max=int(max(low, high)),
                      monthly=int(low), monthly_max=int(max(low, high)))
    return result


def parse_days(attendance):
    value = unicodedata.normalize("NFKC", str(attendance or ""))
    days = {int(match.group(1)) for match in re.finditer(r"(\d)\s*天\s*/\s*周", value)}
    return next(iter(days)) if len(days) == 1 else None


def parse_published(value):
    raw = str(value or "").strip()
    if not raw:
        return None
    cleaned = re.sub(r"\s*(?:刷新|发布|更新|发布时间)\s*$", "", raw).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
                "%Y/%m/%d %H:%M:%S", "%Y/%m/%d"):
        try:
            parsed = datetime.strptime(cleaned, fmt).replace(tzinfo=SHANGHAI)
            return parsed.isoformat()
        except ValueError:
            continue
    return raw


def normalize_city(raw):
    text = str(raw or "").strip()
    if not text:
        return None, None
    base = re.split(r"[·\-—\s]", text)[0].strip()
    if base.endswith("市") and len(base) > 1:
        base = base[:-1]
    return text, base or text


def _canonical_url(source, external_id, url):
    parsed = urlsplit(str(url or "").strip())
    if parsed.scheme != "https" or not parsed.hostname:
        return None
    host = parsed.hostname.lower()
    if source == "Shixiseng":
        if host not in {"www.shixiseng.com", "shixiseng.com"}:
            return None
        if not re.fullmatch(r"inn_[A-Za-z0-9_-]{4,100}", external_id):
            return None
        path = parsed.path.rstrip("/")
        if path != f"/intern/{external_id}":
            return None
        return f"https://www.shixiseng.com/intern/{external_id}"
    if source == "BOSS":
        if not host.endswith(".zhipin.com") and host != "zhipin.com":
            return None
        if not re.fullmatch(r"[A-Za-z0-9_-]{4,120}", external_id):
            return None
        path = parsed.path or "/"
        if re.search(r"/job_detail/" + re.escape(external_id) + r"(?:\.html|/|$)", path):
            return f"https://www.zhipin.com{path}"
        return f"https://www.zhipin.com{path}?encryptJobId={external_id}"
    return None


def _fetched_iso(value):
    if isinstance(value, datetime):
        return value.isoformat()
    if value:
        return str(value)
    return timezone.now().isoformat()


def map_record(source, record, *, fetched_at=None):
    if source not in {"Shixiseng", "BOSS"}:
        raise ValueError("unsupported source")
    if not isinstance(record, dict):
        raise ValueError("invalid record")
    external_id = str(record.get("source_external_id") or "").strip()
    link = _canonical_url(source, external_id, record.get("source_url"))
    if not link:
        raise ValueError("unexpected posting identifier or URL")
    title = str(record.get("job_title") or "").strip()
    company = str(record.get("company_name") or "").strip()
    text = _normalize_jd(record.get("clean_full_jd") or record.get("raw_jd"))
    if not title or not company or not text:
        raise ValueError("incomplete job")
    salary_raw = str(record.get("salary_text") or "").strip() or None
    salary = parse_cny_salary(salary_raw)
    attendance = str(record.get("attendance_terms") or "").strip() or None
    days = parse_days(attendance)
    city_raw, city_base = normalize_city(record.get("city"))
    metadata = {
        "published": parse_published(record.get("published_at")),
        "timestamp": _fetched_iso(fetched_at),
        "city": city_raw[:80] if city_raw else None,
        "city_normalized": city_base[:80] if city_base else None,
        "mode": None,
        "remote": None,
        "salary_description": salary_raw,
        "salary": salary["monthly"],
        "salary_min": salary["min"],
        "salary_max": salary["max"],
        "salary_unit": salary["unit"],
        "currency": "CNY" if salary["unit"] in {"daily", "monthly"} else None,
        "salary_quote": salary_raw,
        "attendance_terms": attendance,
        "channel": str(record.get("channel") or source.lower()),
    }
    if days is not None:
        metadata["days"] = days
        metadata["days_quote"] = attendance
    for key in ("employment_type", "hr_active", "apply_method", "apply_url"):
        if record.get(key):
            metadata[key] = str(record[key])
    return {
        "external_id": external_id,
        "expires_at": None,
        "version": {
            "title": title[:160],
            "company": company[:160],
            "link": link[:1000],
            "text": text,
            "metadata": metadata,
        },
    }


def rows_from_result(source, result, *, fetched_at=None):
    status = result.get("status")
    if status in {"auth_expired", "paused_risk"}:
        raise JobFlowDenied(status, result.get("stop_reason") or result.get("error") or "")
    if status not in {"success", "partial"}:
        raise JobFlowError(result.get("error") or result.get("stop_reason") or f"status {status}")
    records = result.get("records")
    if not isinstance(records, list):
        raise JobFlowError("invalid JobFlow result")
    rows = []
    for record in records:
        try:
            rows.append(map_record(source, record, fetched_at=fetched_at))
        except (KeyError, TypeError, ValueError):
            continue
    if records and not rows:
        raise JobFlowError("no valid JobFlow records")
    if status == "partial" and not rows:
        raise JobFlowError(result.get("error") or "partial JobFlow result without records")
    return rows


def collector_config(source, topic, city, *, max_items=None):
    cap = max_items or max_jobs()
    unattended = os.getenv("JOBFLOW_UNATTENDED", "1") != "0"
    if source == "Shixiseng":
        return {
            "task_name": "cl-cn-shixiseng",
            "cities": [city] if city and city != "全国" else [],
            "keywords": [topic] if topic else [],
            "include_feed": not topic,
            "max_pages_per_keyword": 1,
            "max_jobs_per_keyword": cap,
            "max_pages_budget": 2,
            "max_details_budget": cap,
            "max_feed_pages": 1,
            "max_feed_jobs": cap,
            "unattended": unattended,
        }
    if source == "BOSS":
        return {
            "task_name": "cl-cn-boss",
            "cities": [city or "全国"],
            "keywords": [topic] if topic else [],
            "include_feed": not topic,
            "max_pages_per_keyword": 1,
            "max_jobs_per_keyword": cap,
            "max_pages_budget": 2,
            "max_details_budget": cap,
            "max_feed_pages": 1,
            "max_feed_jobs": cap,
            "unattended": unattended,
        }
    raise ValueError("unsupported source")


def search(source, topic, city=""):
    if source == "Shixiseng":
        config = collector_config(source, topic, city)
        result = run_collector("shixiseng_collect", config)
    elif source == "BOSS":
        config = collector_config(source, topic, city)
        result = run_collector("boss_collect", config)
    else:
        raise ValueError("unsupported source")
    return rows_from_result(source, result)
