"""Synthetic M5 inputs and mock-model outputs for offline and integration checks."""
import json

SUMMARY = "使用 SQL 完成校园社团活动数据统计。"
DETAIL = "独立核对重复报名记录并向负责人解释口径。"
ROSTER = "每周整理社团报名名单。"
EXTRA = "具备 Python 基础。"
BASELINE = "\n".join((SUMMARY, ROSTER, EXTRA))
ROLLING_BASELINE = "\n".join((SUMMARY, ROSTER))
JD = "要求 SQL、每周至少四天；Python 加分。\n负责数据核对与周报整理。"


def match_analysis_json(fact1_id, fact2_id):
    return json.dumps({
        "items": [
            {
                "kind": "hard",
                "requirement": "具备 SQL 经验",
                "jd_quote": "要求 SQL、每周至少四天",
                "conclusion": "evidenced",
                "reason": "已确认事实与简历均体现 SQL 统计经历。",
                "evidence": [{
                    "fact_version_id": fact1_id,
                    "relation": "supports",
                    "resume_quote": SUMMARY,
                    "explanation": "事实和简历原句一致。",
                }],
            },
            {
                "kind": "hard",
                "requirement": "每周至少四天到岗",
                "jd_quote": "每周至少四天",
                "conclusion": "insufficient",
                "reason": "已确认事实没有到岗天数。",
                "evidence": [],
            },
            {
                "kind": "bonus",
                "requirement": "Python 加分",
                "jd_quote": "Python 加分",
                "conclusion": "insufficient",
                "reason": "没有已确认的 Python 使用事实。",
                "evidence": [],
            },
            {
                "kind": "hard",
                "requirement": "数据核对与周报整理",
                "jd_quote": "负责数据核对与周报整理",
                "conclusion": "experience_not_expressed",
                "reason": "已确认事实支持核对与整理经历，但简历尚未写清。",
                "evidence": [{
                    "fact_version_id": fact2_id,
                    "relation": "supports",
                    "resume_quote": None,
                    "explanation": "独立核对和整理记录是相关经历。",
                }],
            },
        ],
        "questions": [
            {"requirement_index": 1, "question": "你每周最多可以到岗几天？", "why": "JD 有最低出勤天数要求。"},
            {"requirement_index": 2, "question": "你是否使用过 Python？", "why": "Python 是加分项。"},
        ],
        "risks": ["出勤天数与 Python 经验仍未知。"],
        "next_steps": ["核对未知项后再决定是否进入改写审核。"],
    }, ensure_ascii=False)


def four_proposals_json(fact1_id, fact2_id, fact3_id):
    return json.dumps({
        "proposals": [
            {
                "kind": "modify",
                "target_block_id": "b1",
                "anchor_block_id": None,
                "placement": None,
                "original_text": SUMMARY,
                "suggested_text": "使用 SQL 完成校园社团活动数据统计并核对重复报名记录。",
                "reason": "把已确认的核对经历写入首段，直接对应 JD 的数据核对要求。",
                "jd_quote": "负责数据核对与周报整理",
                "fact_version_ids": [fact1_id, fact2_id],
                "order_after": None,
            },
            {
                "kind": "add",
                "target_block_id": None,
                "anchor_block_id": "b2",
                "placement": "after",
                "original_text": None,
                "suggested_text": DETAIL,
                "reason": "补充 JD 要求的独立核对经历，方便招聘方直接看到。",
                "jd_quote": "负责数据核对与周报整理",
                "fact_version_ids": [fact2_id],
                "order_after": None,
            },
            {
                "kind": "delete",
                "target_block_id": "b3",
                "anchor_block_id": None,
                "placement": None,
                "original_text": EXTRA,
                "suggested_text": None,
                "reason": "该表述没有已确认事实支持，删除避免保留无依据主张。",
                "jd_quote": "Python 加分",
                "fact_version_ids": [],
                "order_after": None,
            },
            {
                "kind": "reorder",
                "target_block_id": "b3",
                "anchor_block_id": "b1",
                "placement": "before",
                "original_text": None,
                "suggested_text": None,
                "reason": "把基础能力段落放到前面，调整阅读顺序。",
                "jd_quote": "要求 SQL、每周至少四天",
                "fact_version_ids": [],
                "order_after": ["b3", "b1", "b2"],
            },
        ],
        "no_changes_reason": None,
        "hints": [],
    }, ensure_ascii=False)


def same_block_proposals_json(fact1_id, fact2_id, fact3_id):
    return json.dumps({
        "proposals": [
            {
                "kind": "modify",
                "target_block_id": "b1",
                "anchor_block_id": None,
                "placement": None,
                "original_text": SUMMARY,
                "suggested_text": "使用 SQL 完成校园社团活动数据统计并核对重复报名记录。",
                "reason": "补充已确认的核对经历。",
                "jd_quote": "负责数据核对与周报整理",
                "fact_version_ids": [fact1_id, fact2_id],
                "order_after": None,
            },
            {
                "kind": "modify",
                "target_block_id": "b1",
                "anchor_block_id": None,
                "placement": None,
                "original_text": ROSTER,
                "suggested_text": "每周整理社团报名名单并核对重复报名记录。",
                "reason": "把已确认的重复报名核对工作写入同一段。",
                "jd_quote": "负责数据核对与周报整理",
                "fact_version_ids": [fact3_id, fact2_id],
                "order_after": None,
            },
        ],
        "no_changes_reason": None,
        "hints": [],
    }, ensure_ascii=False)


def no_changes_json(reason="已确认事实与当前草稿一致，不需要提出修改。"):
    return json.dumps({
        "proposals": [],
        "no_changes_reason": reason,
        "hints": [],
    }, ensure_ascii=False)


def unsupported_json(fact1_id):
    return json.dumps({
        "proposals": [
            {
                "kind": "modify",
                "target_block_id": "b1",
                "anchor_block_id": None,
                "placement": None,
                "original_text": SUMMARY,
                "suggested_text": "使用 SQL 完成校园社团活动数据统计，将效率提升 40%。",
                "reason": "强调 SQL 统计带来的效率提升。",
                "jd_quote": "要求 SQL、每周至少四天",
                "fact_version_ids": [fact1_id],
                "order_after": None,
            },
            {
                "kind": "modify",
                "target_block_id": "b1",
                "anchor_block_id": None,
                "placement": None,
                "original_text": SUMMARY,
                "suggested_text": "使用 Python 完成校园社团活动数据统计。",
                "reason": "突出 Python 工具能力。",
                "jd_quote": "Python 加分",
                "fact_version_ids": [fact1_id],
                "order_after": None,
            },
        ],
        "no_changes_reason": None,
        "hints": [],
    }, ensure_ascii=False)
