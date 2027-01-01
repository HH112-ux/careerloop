#!/usr/bin/env python
"""Seed an isolated synthetic account for the internal beta."""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django

django.setup()

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from facts.models import Fact, FactVersion, Selection
from workspace.models import Job, JobVersion, Resume, ResumeVersion


RESUME_LINE = "使用 SQL 完成校园社团活动数据统计。"
RESUME_TEXT = RESUME_LINE + "\n参与校园社团活动，整理报名名单并核对统计口径。"
JD_TEXT = "要求 SQL、每周至少四天；Python 加分。"


@transaction.atomic
def seed(username, password):
    User = get_user_model()
    user, _ = User.objects.update_or_create(
        username=username,
        defaults={
            "email": "beta.tester@example.invalid",
            "is_active": True,
        },
    )
    user.set_password(password)
    user.save(update_fields=["email", "is_active", "password"])

    resume = Resume.objects.filter(
        user=user, title="林舟 · 数据分析实习简历（合成）", erased=False
    ).first()
    if resume is None:
        resume = Resume.objects.create(user=user, title="林舟 · 数据分析实习简历（合成）")
    resume_version = resume.versions.first()
    if resume_version is None:
        resume_version = ResumeVersion.objects.create(
            record=resume, number=1, text=RESUME_TEXT
        )

    job = Job.objects.filter(user=user, source="").order_by("pk").first()
    if job is None:
        job = Job.objects.create(user=user, source="")
    job_version = job.versions.first()
    if job_version is None:
        job_version = JobVersion.objects.create(
            record=job,
            number=1,
            title="数据分析实习生（合成）",
            company="虚构星河",
            link="",
            text=JD_TEXT,
            metadata={},
        )

    fact = Fact.objects.filter(
        source=resume_version, origin="manual", line=1
    ).order_by("pk").first()
    if fact is None:
        fact = Fact.objects.create(
            source=resume_version, origin="manual", line=1
        )
    fact_version = fact.versions.first()
    if fact_version is None:
        fact_version = FactVersion.objects.create(
            fact=fact,
            number=1,
            category="skill",
            text=RESUME_LINE,
            action="confirm",
            confirmed_at=timezone.now(),
        )
    if fact_version.confirmed_at is not None:
        Selection.objects.get_or_create(
            version=fact_version, jd=job_version, resume=resume_version
        )

    return {
        "user": user.username,
        "resume_id": resume.pk,
        "job_id": job.pk,
        "fact_id": fact.pk,
        "fact_confirmed": fact_version.confirmed_at is not None,
        "resume_versions": resume.versions.count(),
        "job_versions": job.versions.count(),
    }


def main():
    username = os.getenv("BETA_ACCOUNT", "beta.tester").strip()
    password = os.getenv("BETA_PASSWORD", "")
    if not username or not password:
        raise SystemExit("BETA_ACCOUNT 和 BETA_PASSWORD 必须设置为非空值")
    summary = seed(username, password)
    print(
        "Seeded isolated synthetic beta account: "
        f"user={summary['user']} resume={summary['resume_id']} "
        f"job={summary['job_id']} fact={summary['fact_id']} "
        f"fact_confirmed={summary['fact_confirmed']}"
    )


if __name__ == "__main__":
    main()
