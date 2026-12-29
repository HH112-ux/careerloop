from collections import defaultdict
from datetime import timedelta

from django.db.models import OuterRef, Prefetch, Q, Subquery
from django.shortcuts import get_object_or_404
from django.utils import timezone

from workspace.models import Job, JobVersion
from .intent import RULES
from .source import SOURCES, allowed, permission_for

CACHE = timedelta(hours=24)
PASS, UNKNOWN, FAIL = "符合", "信息不足", "不符合"


def freshness(job):
    if not job.source:
        return "外部未核验"
    now = timezone.now()
    if job.expires_at and job.expires_at <= now:
        return "已过期"
    if not job.verified_at or job.verified_at + CACHE <= now:
        return "核验已失效"
    return "已核验"


def visible_jobs(user):
    sources = [s for s in SOURCES if allowed(s, "display", "store")]
    return Job.objects.filter(user=user, source__in=["", *sources])


def permitted_job_history(user):
    """Reference labels may only use accessible, unexpired records."""
    now = timezone.now()
    sources = [s for s in SOURCES if allowed(s, "display", "store", "analysis")]
    active = (Q(record__source__in=sources, record__verified_at__gt=now - CACHE)
              & (Q(record__expires_at__isnull=True) | Q(record__expires_at__gt=now)))
    return JobVersion.objects.filter(Q(record__source="") | active, record__user=user)


def available_job_versions(user):
    """Query for downstream selectors. Recheck permission at consumption time."""
    latest = JobVersion.objects.filter(record_id=OuterRef("record_id")).values("pk")[:1]
    return permitted_job_history(user).filter(pk=Subquery(latest))


def get_job_snapshot(user, job_id, jd_version_id):
    """Read the current version only. Analysis also requires separate user consent."""
    version = get_object_or_404(available_job_versions(user).select_related("record"),
                                record_id=job_id, pk=jd_version_id)
    job = version.record
    return {
        "job_id": job.pk, "jd_version_id": version.pk, "title": version.title,
        "company": version.company, "text": version.text, "link": version.link or None,
        "source_type": "feed" if job.source else "manual", "source": job.source or "用户提供",
        "source_id": job.external_id or None, "source_time": version.metadata.get("published"),
        "source_channel": version.metadata.get("channel"),
        "source_timestamp": version.metadata.get("timestamp"),
        "fetched_at": version.created_at if job.source else None,
        "verified_at": job.verified_at, "expires_at": job.expires_at, "status": freshness(job),
        "permission": permission_for(job.source) if job.source else "用户提供",
    }


def evaluate(conditions, data):
    evidence = []
    rank = 0
    status = PASS
    for key, label in RULES.items():
        target = conditions.get(key)
        if not target:
            continue
        actual = data.get(key)
        result = UNKNOWN
        if actual is not None:
            if key == "days":
                result = PASS if actual <= target else FAIL
            elif key == "salary":
                target_currency = str(conditions.get("salary_currency") or "").strip().upper()
                target_period = str(conditions.get("salary_period") or "").strip().lower()
                actual_currency = str(data.get("currency") or "").strip().upper()
                actual_period = str(data.get("salary_unit") or "").strip().lower()
                if (target_currency and target_period and actual_currency == target_currency
                        and actual_period == target_period):
                    result = PASS if actual >= target else FAIL
            elif key == "remote":
                result = PASS if actual else FAIL
            elif key == "city":
                actual_city = data.get("city_normalized") or actual
                result = PASS if (str(actual_city).strip().removesuffix("市").casefold()
                                  == str(target).strip().removesuffix("市").casefold()) else FAIL
            else:
                result = PASS if actual.casefold() == target.casefold() else FAIL
        if key == "remote":
            target = "是"
            actual = {True: "是", False: "否", None: None}[actual]
        hard = conditions[key + "_level"] == "hard"
        if hard:
            if result == FAIL or status == PASS:
                status = result
        elif result == PASS:
            rank += 1
        value = actual if actual is not None else "未披露"
        if key == "days" and actual is not None:
            value = f"至少 {actual} 天"
        if key == "salary" and actual is not None:
            currency = str(data.get("currency") or "").strip().upper() or "币种未知"
            period = {"monthly": "月薪", "daily": "日薪"}.get(
                str(data.get("salary_unit") or "").strip().lower(), "周期未知")
            value = f"{actual} {currency}/{period}"
        quote = data.get(key + "_quote") or (data.get("mode") if key == "remote" else None)
        if quote:
            value = f"{value}（{quote}）"
        evidence.append(f"{'硬条件' if hard else '偏好'} · {label} {target} ／ 岗位 {value} · {result}")
    return status, rank, evidence


def results(intent, runs):
    groups = {PASS: [], UNKNOWN: [], FAIL: []}
    similar = defaultdict(list)
    for run in runs:
        if not allowed(run.source, "display", "store"):
            run.state = "已暂停"
            continue
        if not allowed(run.source, "search"):
            run.state = "已暂停"
        analysis = allowed(run.source, "analysis")
        jobs = run.matches.filter(user_id=intent.user_id, source=run.source).prefetch_related(
            Prefetch("versions", queryset=JobVersion.objects.defer("text")[:1], to_attr="latest"))
        for job in jobs:
            if freshness(job) != "已核验":
                continue
            v = job.latest[0]
            data = v.metadata
            status, rank, evidence = evaluate(intent.conditions, data)
            item = {"job": job, "v": v, "rank": rank, "evidence": evidence,
                    "cached": run.state != "已刷新", "status": status,
                    "analysis": analysis, "permission": permission_for(run.source)}
            groups[status].append(item)
            if data.get("city"):
                similar[tuple(s.casefold().strip() for s in (v.company, v.title, data["city"]))].append(item)
    for items in similar.values():
        if len(items) > 1:
            for item in items:
                item["duplicates"] = [(other["job"], other["v"]) for other in items if item is not other]
    for items in groups.values():
        items.sort(key=lambda item: -item["rank"])
    return groups
