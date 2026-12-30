"""Synthetic inputs shared by the offline contract and the Django integration check."""
from datetime import UTC, datetime
from types import SimpleNamespace

from .inputs import Selection, _collect

RESUME = "使用 SQL 完成校园社团活动数据统计。"
SUPPLEMENT = "独立核对重复报名记录并向负责人解释口径。"
JD = "要求 SQL、每周至少四天；Python 加分。"
MANUAL = {"company": "虚构星河", "title": "数据分析实习生", "text": JD}
FEED = {"company": "合成企业", "title": "合成分析岗", "text": JD,
        "link": "https://jobs.invalid/7"}
NOW = datetime(2026, 12, 29, tzinfo=UTC)

J2 = Selection(10, 11, 21, frozenset({31}))
J1 = Selection(12, 13, 21, frozenset({31}))


def job_sample(selection):
    common = {"job_id": selection.job_id, "jd_version_id": selection.jd_version_id,
              "source_time": None, "source_timestamp": None, "expires_at": None}
    if selection == J2:
        return common | MANUAL | {
            "link": None, "source_type": "manual", "source": "用户提供", "source_id": None,
            "source_channel": None, "fetched_at": None, "verified_at": None,
            "status": "外部未核验", "permission": "用户提供",
        }
    if selection == J1:
        return common | FEED | {
            "source_type": "feed", "source": "fixture", "source_id": "7",
            "source_channel": "synthetic", "fetched_at": NOW, "verified_at": NOW,
            "status": "已核验", "permission": "CC0",
        }
    raise ValueError("unknown sample")


def fact_sample(selection):
    return {"fact_id": 30, "fact_version_id": 31, "resume_version_id": 20,
            "target_resume_version_id": 21, "jd_version_id": selection.jd_version_id,
            "source": "local", "source_type": "paste", "line": 1, "category": "skill",
            "text": RESUME, "confirmed": True, "confirmed_at": NOW}


def example(selection, *, expected=None):
    """Fixed, offline M2/M3 outputs. No database, network, or model."""
    return _collect(
        SimpleNamespace(pk=1, is_authenticated=True), selection, expected=expected,
        read_job=lambda *_: job_sample(selection),
        read_resume=lambda *_: SimpleNamespace(pk=21, text=RESUME),
        read_facts=lambda *_: [fact_sample(selection)],
    )


if __name__ == "__main__":
    for name, selection in (("J2", J2), ("J1", J1)):
        inputs = example(selection)
        print(name, inputs.binding, inputs.job["source_type"], inputs.job["status"])
