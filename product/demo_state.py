from copy import deepcopy
from datetime import date, timedelta
import hashlib
import re

from .demo_fixture import DEMO_NOW, DEMO_TODAY, default_state, RESUME_V1


SESSION_KEY = "careerloop_demo_v1"
CATEGORIES = ("教育", "技能", "项目", "实习", "个人贡献", "其他经历")
JOB_KINDS = ("明确要求", "加分项", "系统推断")


def _find(items, item_id):
    return next((item for item in items if item.get("id") == item_id), None)


def job_by_id(state, job_id):
    return _find(state["jobs"], job_id)


def fact_by_id(state, fact_id):
    return _find(state["facts"], fact_id)


def resume_by_id(state, resume_id):
    return _find(state["resumes"], resume_id)


def progress_by_job(state, job_id):
    return state["progress"].get(job_id)


def consent_by_id(state, consent_id):
    return _find(state["consents"], consent_id)


def retention_by_id(state, retention_id):
    return _find(state["retention"], retention_id)


def consent_active(state, consent_id):
    item = consent_by_id(state, consent_id)
    return bool(item and item["status"] == "active")


def _next_fact_code(state):
    highest = 0
    for fact in state["facts"]:
        match = re.search(r"(\d+)$", fact.get("code", ""))
        if match:
            highest = max(highest, int(match.group(1)))
    return f"F{highest + 1}"


def _phrases_for_text(text):
    stripped = text.strip()
    if not stripped:
        return []
    return [stripped, stripped.rstrip("。")]


def _fact_ref_label(fact):
    if fact["status"] == "confirmed":
        return f"{fact['code']} · v{fact['version']} · {fact['confirmed_at']} 确认"
    return f"{fact['code']} · v{fact['version']} · 待确认"


def _job_parsed_version(job, number):
    return deepcopy(job.get("parsed_by_version", {}).get(str(number), job["parsed"]))


def initial_state():
    state = default_state()
    state["progress"]["b"]["approval"]["acknowledged_conflict"] = True
    state["progress"]["b"]["approval"]["conflicts"] = [
        "每周到岗天数：原文要求每周至少 5 天，与硬条件“≤ 3 天”冲突"
    ]
    for job in state["jobs"]:
        job_id = job["id"]
        version_number = job["jd_versions"][0]["number"]
        if job_id == "a":
            match_status = "complete"
            ran_at = "2026-12-30 09:18"
            stale_reason = ""
            run_number = 2
        elif job_id == "b":
            match_status = "complete"
            ran_at = "2026-12-29 17:15"
            stale_reason = ""
            run_number = 1
        elif job_id == "c":
            match_status = "stale"
            ran_at = "2026-12-28 16:25"
            stale_reason = "关联 JD 已更新至第 2 版，旧报告绑定的是第 1 版。"
            run_number = 1
        else:
            match_status = "complete" if job_id == "d" else "not_started"
            ran_at = "2026-12-30 09:20" if job_id == "d" else ""
            stale_reason = ""
            run_number = 1
        state["match"][job_id] = {
            "status": match_status,
            "run": run_number,
            "ran_at": ran_at,
            "stale_reason": stale_reason,
            "last_error": "",
            "items": build_match_items(state, job_id),
            "binding": _binding_for(state, job_id, version_number),
        }
    for progress in state["progress"].values():
        _ensure_progress_defaults(progress)
    return state


def get_state(request):
    stored = request.session.get(SESSION_KEY)
    if not isinstance(stored, dict) or stored.get("version") != 1:
        state = initial_state()
        save_state(request, state)
        return deepcopy(state)
    state = deepcopy(stored)
    for progress in state.get("progress", {}).values():
        _ensure_progress_defaults(progress)
    return state


def save_state(request, state):
    request.session[SESSION_KEY] = deepcopy(state)
    request.session.modified = True


def reset_state(request):
    state = initial_state()
    save_state(request, state)
    return state


def blank_state():
    """Start from nothing: no resume, facts, jobs or versions.

    The same account, model consent and sourcing configuration stay active so
    a first-time visitor can walk the whole chain from a blank workbench.
    """
    state = default_state()
    state["account_deleted"] = False
    state["resumes"] = []
    state["facts"] = []
    state["jobs"] = []
    state["progress"] = {}
    state["match"] = {}
    state["questions"] = {}
    state["retention"] = []
    state["deletions"] = []
    state["selected_job"] = None
    state.setdefault("ui", {})["edit_error"] = None
    return state


def _sample_skill_fact(state):
    for fact in state.get("facts", []):
        if fact.get("category") == "技能" and "SQL" in fact.get("text", "").upper():
            return fact
    return None


def _seed_sample_proposals(state, job_id="a"):
    """Attach the three sample rewrite proposals for job a once.

    Fact ids differ when the visitor imports a resume after starting blank,
    so proposals reference whichever confirmed/pending SQL skill fact exists.
    """
    progress = progress_by_job(state, job_id)
    if not progress or progress.get("proposals") or progress.get("proposals_seeded"):
        return False
    if job_id != "a":
        return False
    skill = _sample_skill_fact(state)
    if not skill:
        return False
    fixture = default_state()["progress"]["a"]["proposals"]
    proposals = deepcopy(fixture)
    for proposal in proposals:
        if proposal.get("fact_refs"):
            proposal["fact_refs"] = [skill["id"]]
    progress["proposals"] = proposals
    progress["proposals_seeded"] = True
    snapshot = progress.get("saved_snapshot")
    if snapshot is not None:
        snapshot["proposal_statuses"] = {p["id"]: p["status"] for p in proposals}
        snapshot["proposal_edited"] = {p["id"]: p.get("edited_text", "") for p in proposals}
    return True


def _seed_sample_resume_facts(state, resume_id):
    """Create pending fact drafts from the fictional sample resume.

    Uses the same canonical roles as the seeded sample workspace so the
    blank-start walkthrough stays semantically consistent with the match and
    rewrite steps (education, SQL skill, club activity, available days).
    """
    base = {fact["id"]: fact for fact in default_state()["facts"]}
    for fact_id in ("f0", "f1", "f3", "f4"):
        source = base.get(fact_id)
        if not source:
            continue
        fact = deepcopy(source)
        fact["status"] = "pending"
        fact["version"] = 1
        fact["origin"] = "本地提取（演示）"
        fact["source_resume"] = resume_id
        fact["source_version"] = 1
        fact["confirmed_at"] = None
        fact["selected_for"] = []
        fact.pop("conflict_with", None)
        fact.pop("conflict_note", None)
        fact["history"] = [
            {
                "number": 1,
                "action": "初稿",
                "text": fact["text"],
                "created_at": DEMO_NOW,
                "status": "待确认",
            }
        ]
        state["facts"].append(fact)


def load_sample_resume(state):
    existing = [r for r in state.get("resumes", []) if not r.get("deleted")]
    if existing:
        return existing[-1], "已有一份简历，可直接核对经历或继续下一步。"
    resume, message = add_resume(
        state,
        "林舟 · 数据分析实习简历",
        RESUME_V1,
        original_name="林舟_简历初稿_演示.pdf",
        source_type="示例原稿（虚构演示）",
        extract_facts=False,
    )
    if resume:
        _seed_sample_resume_facts(state, resume["id"])
        message = (
            f"已放入示例简历《{resume['title']}》并生成 4 项待确认经历草稿。"
            "请逐项核对是否真实做过。"
        )
        for progress in state.get("progress", {}).values():
            if not progress.get("lines"):
                lines = resume["versions"][-1]["text"].splitlines()
                progress["lines"] = deepcopy(lines)
                progress["saved_lines"] = deepcopy(lines)
    return resume, message


def load_sample_jobs(state):
    if state.get("jobs"):
        return False, "当前已有岗位，无需重复载入示例岗位。"
    base = default_state()
    for job in base["jobs"]:
        if job["id"] in ("a", "c2", "d"):
            state["jobs"].append(deepcopy(job))
    resume = next(
        (r for r in state.get("resumes", []) if not r.get("deleted") and r.get("versions")),
        None,
    )
    lines = (
        resume["versions"][-1]["text"].splitlines()
        if resume and resume.get("versions")
        else []
    )
    progress = {
        "resume_title": "林舟 · 星河科技 数据分析实习生",
        "status": "draft",
        "lines": deepcopy(lines),
        "saved_lines": deepcopy(lines),
        "saved_version": 1,
        "saved_at": DEMO_NOW,
        "dirty": False,
        "undo_stack": [],
        "skills_position": "end",
        "saved_skills_position": "end",
        "approval": None,
        "approval_history": [],
        "proposals": [],
        "deleted": False,
    }
    _ensure_progress_defaults(progress)
    progress["version_history"] = [
        {
            "label": "v1",
            "status": "draft",
            "saved_at": DEMO_NOW,
            "note": "从当前简历初稿生成",
        }
    ]
    state.setdefault("progress", {})["a"] = progress
    for job_id in ("a", "c2", "d"):
        state.setdefault("match", {})[job_id] = {
            "status": "not_started",
            "run": 0,
            "ran_at": "",
            "stale_reason": "",
            "last_error": "",
            "items": [],
            "binding": _binding_for(state, job_id, 1),
        }
        state.setdefault("questions", {})[job_id] = []
    _seed_sample_proposals(state, "a")
    return True, "已载入 3 个虚构演示岗位（数据分析实习生 / 数据助理实习生 / 商业数据实习生）。请选择一个目标岗位继续。"


def _binding_for(state, job_id, jd_version=None):
    job = job_by_id(state, job_id)
    if not job:
        return {}
    progress = progress_by_job(state, job_id)
    jd_version = jd_version or job["jd_versions"][0]["number"]
    selected_refs = []
    for fact in state["facts"]:
        if fact["status"] == "confirmed" and job_id in fact["selected_for"]:
            selected_refs.append(
                {
                    "id": fact["id"],
                    "code": fact["code"],
                    "version": fact["version"],
                    "text": fact["text"],
                }
            )
    resume_version = progress.get("saved_version", 1) if progress else 1
    return {
        "job_id": job_id,
        "job_label": f"{job['name']} · {job['company']} · {job['title']}",
        "jd_version": jd_version,
        "resume_version": resume_version,
        "selected_facts": selected_refs,
    }


def _fact_for_role(state, keywords, categories=(), fallback_id=None):
    best = None
    for fact in state.get("facts", []):
        if fact.get("conflict_with"):
            continue
        haystack = f"{fact.get('category', '')} {fact.get('text', '')} {fact.get('quote', '')}"
        if not (
            any(word in haystack for word in keywords)
            or (categories and fact.get("category") in categories)
        ):
            continue
        if best is None:
            best = fact
        elif fact.get("status") == "confirmed" and best.get("status") != "confirmed":
            best = fact
    if best is None and fallback_id:
        best = fact_by_id(state, fallback_id)
    return best


def _confirmed_selected_fact(state, fact_id, job_id):
    fact = fact_by_id(state, fact_id)
    if fact and fact["status"] == "confirmed" and job_id in fact["selected_for"]:
        return fact
    return None


def _confirmed_selected(state, fact, job_id):
    if fact and fact["status"] == "confirmed" and job_id in fact.get("selected_for", []):
        return fact
    return None


def _target_lines_for(state, job_id):
    progress = progress_by_job(state, job_id)
    if progress and not progress.get("deleted"):
        return progress.get("saved_lines") or progress.get("lines") or []
    resume = resume_by_id(state, "r1")
    if resume and resume.get("versions"):
        return resume["versions"][-1]["text"].splitlines()
    return []


def _line_containing(lines, keywords):
    for line in lines:
        if all(keyword in line for keyword in keywords):
            return line
    return "未体现"


def _item(
    parsed,
    *,
    item_label=None,
    conclusion,
    evidence,
    resume_quote,
    reason,
    source_ref,
    fact_id=None,
):
    return {
        "id": parsed["id"],
        "kind": parsed["kind"],
        "original_kind": parsed.get("original_kind", parsed["kind"]),
        "item_label": item_label or parsed["label"],
        "quote": parsed["quote"],
        "conclusion": conclusion,
        "conclusion_tone": {
            "已体现": "success",
            "有经历但没写清": "info",
            "明确缺口": "danger",
            "信息不足": "warning",
            "待核对": "review",
        }.get(conclusion, "neutral"),
        "evidence": evidence,
        "resume_quote": resume_quote,
        "reason": reason,
        "source_ref": source_ref,
        "fact_id": fact_id,
    }


def build_match_items(state, job_id, lines_override=None):
    job = job_by_id(state, job_id)
    if not job:
        return []
    lines = lines_override if lines_override is not None else _target_lines_for(state, job_id)
    joined = "\n".join(lines)
    f0 = _fact_for_role(state, ("大学", "学校", "学院", "本科", "硕士", "专业"), (), "f0")
    f1 = _fact_for_role(state, ("SQL", "数据统计"), (), "f1")
    f2 = _fact_for_role(state, ("核对", "口径", "解释"), (), "f2")
    f3 = _fact_for_role(state, ("每周", "可实习", "到岗", "实习时间"), (), "f3")
    selected_f1 = _confirmed_selected(state, f1, job_id)
    selected_f2 = _confirmed_selected(state, f2, job_id)
    selected_f3 = _confirmed_selected(state, f3, job_id)
    selected_f0 = _confirmed_selected(state, f0, job_id)
    f0_id = f0["id"] if f0 else None
    f1_id = f1["id"] if f1 else None
    f2_id = f2["id"] if f2 else None
    f3_id = f3["id"] if f3 else None
    items = []

    for parsed in job["parsed"]:
        pid = parsed["id"]
        if job_id == "a":
            if pid == "req_sql":
                resume_quote = _line_containing(lines, ["SQL"])
                if selected_f1:
                    conclusion = "已体现" if "SQL" in joined else "有经历但没写清"
                    reason = (
                        "已确认事实 F1 支持 SQL 与基础数据统计，当前正文也明确写出 SQL。"
                        if conclusion == "已体现"
                        else "F1 已确认，但当前正文没有写出 SQL。"
                    )
                    items.append(
                        _item(
                            parsed,
                            conclusion=conclusion,
                            evidence=f"{_fact_ref_label(selected_f1)}：{selected_f1['text']}",
                            resume_quote=resume_quote,
                            reason=reason,
                            source_ref=_fact_ref_label(selected_f1),
                            fact_id=f1_id,
                        )
                    )
                else:
                    note = (
                        "F1 已确认，但尚未为 A 岗显式选用；不自动继承其他岗位的选用上下文。"
                        if f1 and f1["status"] == "confirmed"
                        else "尚无为本岗选用的 SQL 已确认事实。"
                    )
                    items.append(
                        _item(
                            parsed,
                            conclusion="信息不足",
                            evidence=note,
                            resume_quote=resume_quote,
                            reason="先核对并显式选用事实，再判断正文是否表达。",
                            source_ref="无可用事实",
                        )
                    )
            elif pid == "req_days":
                resume_quote = _line_containing(lines, ["可实习时间"])
                if selected_f3:
                    items.append(
                        _item(
                            parsed,
                            conclusion="明确缺口",
                            evidence=f"{_fact_ref_label(selected_f3)}：{selected_f3['text']}",
                            resume_quote=resume_quote,
                            reason="已确认信息直接冲突：A 岗要求每周至少四天，你确认最多三天。远程只是偏好，不能抵消硬条件；继续分析时仍持续显示该冲突。",
                            source_ref=_fact_ref_label(selected_f3),
                            fact_id=f3_id,
                        )
                    )
                else:
                    items.append(
                        _item(
                            parsed,
                            conclusion="信息不足",
                            evidence="A 岗未显式选用可实习时间事实，或 F3 尚未确认。",
                            resume_quote=resume_quote,
                            reason="不继承其他岗位的私有上下文；请核对并选用 F3。",
                            source_ref="无可用事实",
                        )
                    )
            elif pid == "req_verify":
                resume_quote = _line_containing(lines, ["核对", "口径"])
                if selected_f2:
                    expressed = "独立核对" in joined and ("口径" in joined or "解释" in joined)
                    conclusion = "已体现" if expressed else "有经历但没写清"
                    reason = (
                        "已确认事实 F2 支持该经历，当前正文也已写出。"
                        if expressed
                        else "已确认事实 F2 支持独立核对并解释口径，但目标正文尚未写出这项经历；可到改写工作台逐项审核。"
                    )
                    items.append(
                        _item(
                            parsed,
                            conclusion=conclusion,
                            evidence=f"{_fact_ref_label(selected_f2)}：{selected_f2['text']}",
                            resume_quote=resume_quote,
                            reason=reason,
                            source_ref=_fact_ref_label(selected_f2),
                            fact_id=f2_id,
                        )
                    )
                elif f2 and f2["status"] == "pending":
                    items.append(
                        _item(
                            parsed,
                            conclusion="信息不足",
                            evidence=f"{_fact_ref_label(f2)}：{f2['text']}（贡献追问草稿，不计入已确认依据）",
                            resume_quote=resume_quote,
                            reason="回答先成为待确认事实草稿；确认并显式选用后才能影响报告和改写提案。",
                            source_ref=_fact_ref_label(f2),
                            fact_id=f2_id,
                        )
                    )
                elif f2 and f2["status"] == "confirmed":
                    items.append(
                        _item(
                            parsed,
                            conclusion="信息不足",
                            evidence=f"{_fact_ref_label(f2)}：F2 已确认，但尚未为 A 岗显式选用。",
                            resume_quote=resume_quote,
                            reason="公共经历需逐岗显式选用；在事实详情或本页选用后重新分析。",
                            source_ref=_fact_ref_label(f2),
                            fact_id=f2_id,
                        )
                    )
                else:
                    items.append(
                        _item(
                            parsed,
                            conclusion="信息不足",
                            evidence="未提供独立核对与口径沟通经历。",
                            resume_quote=resume_quote,
                            reason="无材料不等于不会；可回答贡献追问补充真实经历，或保持未知。",
                            source_ref="无可用事实",
                        )
                    )
            elif pid == "bonus_python":
                items.append(
                    _item(
                        parsed,
                        conclusion="信息不足",
                        evidence="未提供 Python 经历，也未明确否认。",
                        resume_quote=_line_containing(lines, ["Python"]),
                        reason="未提及不能推断为不会；Python 是加分项，不能升格为硬要求，也不阻断处理其他有依据提案。",
                        source_ref="无可用事实",
                    )
                )
            elif pid == "infer_report":
                if selected_f1 and "SQL" in joined:
                    items.append(
                        _item(
                            parsed,
                            conclusion="已体现",
                            evidence=f"{_fact_ref_label(selected_f1)}：{selected_f1['text']}",
                            resume_quote=_line_containing(lines, ["SQL"]),
                            reason="由岗位方向与原句推断出的补充提示，不可升格为硬要求；确认事实与正文支持基础数据统计。",
                            source_ref=_fact_ref_label(selected_f1),
                            fact_id=f1_id,
                        )
                    )
                else:
                    items.append(
                        _item(
                            parsed,
                            conclusion="信息不足",
                            evidence="系统推断，不等于 JD 明确要求。",
                            resume_quote=_line_containing(lines, ["SQL"]),
                            reason="推断独立标注，不升格为硬要求。",
                            source_ref="系统推断",
                        )
                    )
        elif job_id == "b":
            if pid == "b_sql":
                if selected_f1:
                    items.append(
                        _item(
                            parsed,
                            conclusion="已体现",
                            evidence=f"{_fact_ref_label(selected_f1)}：{selected_f1['text']}",
                            resume_quote=_line_containing(lines, ["SQL"]),
                            reason="F1 已确认并为 B 岗选用，正文明确写出 SQL 使用。",
                            source_ref=_fact_ref_label(selected_f1),
                            fact_id=f1_id,
                        )
                    )
                else:
                    items.append(
                        _item(
                            parsed,
                            conclusion="信息不足",
                            evidence="尚未为 B 岗选用 SQL 事实。",
                            resume_quote=_line_containing(lines, ["SQL"]),
                            reason="需显式选用已确认事实。",
                            source_ref="无可用事实",
                        )
                    )
            elif pid == "b_review":
                items.append(
                    _item(
                        parsed,
                        conclusion="信息不足",
                        evidence="没有确认的运营复盘产出事实。",
                        resume_quote=_line_containing(lines, ["复盘", "周报"]),
                        reason="缺少可核实产出；不从 SQL 技能推断周报经验，也不生成无依据提案。",
                        source_ref="无可用事实",
                    )
                )
            elif pid == "b_comm":
                if selected_f2:
                    expressed = "核对" in joined and ("口径" in joined or "解释" in joined)
                    items.append(
                        _item(
                            parsed,
                            conclusion="已体现" if expressed else "有经历但没写清",
                            evidence=f"{_fact_ref_label(selected_f2)}：{selected_f2['text']}",
                            resume_quote=_line_containing(lines, ["核对", "口径"]),
                            reason=(
                                "B 岗已显式选用 F2；若正文未写出可逐项生成提案。"
                                if not expressed
                                else "已确认事实与正文共同支持该要求。"
                            ),
                            source_ref=_fact_ref_label(selected_f2),
                            fact_id=f2_id,
                        )
                    )
                else:
                    items.append(
                        _item(
                            parsed,
                            conclusion="信息不足",
                            evidence="B 岗未显式选用 F2，不继承 A 岗私有上下文。",
                            resume_quote=_line_containing(lines, ["核对", "口径"]),
                            reason="同一用户的公共经历也需逐岗显式选用；选用前该要求保持信息不足。",
                            source_ref="无可用事实",
                        )
                    )
            elif pid == "b_major":
                if selected_f0:
                    items.append(
                        _item(
                            parsed,
                            conclusion="已体现",
                            evidence=f"{_fact_ref_label(selected_f0)}：{selected_f0['text']}",
                            resume_quote=_line_containing(lines, ["大学"]),
                            reason="专业背景与加分项相符，但加分项不升格为硬要求。",
                            source_ref=_fact_ref_label(selected_f0),
                            fact_id=f0_id,
                        )
                    )
                else:
                    items.append(
                        _item(
                            parsed,
                            conclusion="信息不足",
                            evidence="F0 尚未确认为 B 岗选用。",
                            resume_quote=_line_containing(lines, ["大学"]),
                            reason="加分项只作补充，不升格为硬要求。",
                            source_ref="无可用事实",
                            fact_id=f0_id,
                        )
                    )
            elif pid == "b_days":
                items.append(
                    _item(
                        parsed,
                        conclusion="信息不足",
                        evidence="B 岗未显式选用 F3；不继承 A 岗的每周三天上下文。",
                        resume_quote=_line_containing(lines, ["可实习时间"]),
                        reason="若要核对全职五天要求，请由用户为 B 岗显式选用 F3 后重新分析。",
                        source_ref="无可用事实",
                        fact_id=f3_id,
                    )
                )
            elif pid == "b_infer":
                items.append(
                    _item(
                        parsed,
                        conclusion="信息不足",
                        evidence="系统推断，不等于明确要求。",
                        resume_quote=_line_containing(lines, ["复盘", "周报"]),
                        reason="推断独立标注，不升格为硬要求。",
                        source_ref="系统推断",
                    )
                )
        elif job_id in ("c", "c2"):
            if pid == "c_days":
                if selected_f3:
                    items.append(
                        _item(
                            parsed,
                            conclusion="已体现",
                            evidence=f"{_fact_ref_label(selected_f3)}：{selected_f3['text']}",
                            resume_quote=_line_containing(lines, ["可实习时间"]),
                            reason="C 岗要求每周三天，与已确认 F3“最多三天”一致，正文也已写明。",
                            source_ref=_fact_ref_label(selected_f3),
                            fact_id=f3_id,
                        )
                    )
                else:
                    items.append(
                        _item(
                            parsed,
                            conclusion="信息不足",
                            evidence="尚未为 C 岗选用可实习天数事实。",
                            resume_quote=_line_containing(lines, ["可实习时间"]),
                            reason="需显式选用 F3 后再判断。",
                            source_ref="无可用事实",
                        )
                    )
            elif pid == "c_sql":
                if selected_f1:
                    items.append(
                        _item(
                            parsed,
                            conclusion="已体现",
                            evidence=f"{_fact_ref_label(selected_f1)}：{selected_f1['text']}",
                            resume_quote=_line_containing(lines, ["SQL"]),
                            reason="已确认 SQL 事实并写入正文。",
                            source_ref=_fact_ref_label(selected_f1),
                            fact_id=f1_id,
                        )
                    )
                else:
                    items.append(
                        _item(
                            parsed,
                            conclusion="信息不足",
                            evidence="尚未为 C 岗选用 F1。",
                            resume_quote=_line_containing(lines, ["SQL"]),
                            reason="需显式选用已确认事实。",
                            source_ref="无可用事实",
                            fact_id=f1_id,
                        )
                    )
            elif pid == "c_check":
                if selected_f2:
                    expressed = "核对" in joined and ("口径" in joined or "解释" in joined)
                    items.append(
                        _item(
                            parsed,
                            conclusion="已体现" if expressed else "有经历但没写清",
                            evidence=f"{_fact_ref_label(selected_f2)}：{selected_f2['text']}",
                            resume_quote=_line_containing(lines, ["核对", "口径"]),
                            reason=(
                                "已确认事实与正文共同支持该要求。"
                                if expressed
                                else "已确认事实支持该要求；正文尚未写出。"
                            ),
                            source_ref=_fact_ref_label(selected_f2),
                            fact_id=f2_id,
                        )
                    )
                elif f2 and f2["status"] == "pending":
                    items.append(
                        _item(
                            parsed,
                            conclusion="信息不足",
                            evidence=f"{_fact_ref_label(f2)}：F2 尚未确认。",
                            resume_quote=_line_containing(lines, ["核对", "口径"]),
                            reason="待确认草稿不计入依据；若 C 岗需要该经历，须确认并显式选用。",
                            source_ref=_fact_ref_label(f2),
                            fact_id=f2_id,
                        )
                    )
                else:
                    items.append(
                        _item(
                            parsed,
                            conclusion="信息不足",
                            evidence="尚未为 C 岗选用 F2。",
                            resume_quote=_line_containing(lines, ["核对", "口径"]),
                            reason="不继承 A 岗选用上下文。",
                            source_ref="无可用事实",
                        )
                    )
            elif pid == "c_remote":
                items.append(
                    _item(
                        parsed,
                        conclusion="已体现",
                        evidence="来源原文披露远程办公，与偏好一致。",
                        resume_quote="偏好项不要求正文证明",
                        reason="偏好只影响排序，不抵消硬条件。",
                        source_ref="JD 原句",
                    )
                )
            elif pid == "c_infer":
                if selected_f2 and ("核对" in joined and "口径" in joined):
                    items.append(
                        _item(
                            parsed,
                            conclusion="已体现",
                            evidence=f"{_fact_ref_label(selected_f2)}：{selected_f2['text']}",
                            resume_quote=_line_containing(lines, ["核对", "口径"]),
                            reason="系统推断独立标注，不升格为硬要求。",
                            source_ref=_fact_ref_label(selected_f2),
                            fact_id=f2_id,
                        )
                    )
                else:
                    items.append(
                        _item(
                            parsed,
                            conclusion="信息不足",
                            evidence="系统推断，不等于明确要求。",
                            resume_quote=_line_containing(lines, ["核对", "口径"]),
                            reason="推断仅作补充说明，不升格为硬要求。",
                            source_ref="系统推断",
                        )
                    )
        elif job_id == "d":
            if pid == "d_excel":
                items.append(
                    _item(
                        parsed,
                        conclusion="信息不足",
                        evidence="未提供 Excel 经历，也未明确否认。",
                        resume_quote=_line_containing(lines, ["Excel"]),
                        reason="无材料不是不会；需补充真实经历或保持未知。",
                        source_ref="无可用事实",
                    )
                )
            elif pid == "d_report":
                items.append(
                    _item(
                        parsed,
                        conclusion="信息不足",
                        evidence="没有确认的周报分析经历。",
                        resume_quote=_line_containing(lines, ["周报", "复盘"]),
                        reason="不能从 SQL 统计推断周报协作经验。",
                        source_ref="无可用事实",
                    )
                )
            elif pid == "d_city":
                items.append(
                    _item(
                        parsed,
                        conclusion="信息不足",
                        evidence="简历未提供地点或现场办公意愿。",
                        resume_quote=_line_containing(lines, ["上海"]),
                        reason="不猜测所在地；如需核对可补充真实信息。",
                        source_ref="无可用事实",
                    )
                )
            else:
                items.append(
                    _item(
                        parsed,
                        conclusion="信息不足",
                        evidence="系统推断，不等于明确要求。",
                        resume_quote=_line_containing(lines, ["Excel", "数据"]),
                        reason="推断独立标注，不升格为硬要求。",
                        source_ref="系统推断",
                    )
                )
        else:
            items.append(
                _item(
                    parsed,
                    conclusion="信息不足",
                    evidence="演示适配器尚未为手贴岗位生成针对该条目的证据。",
                    resume_quote=_line_containing(lines, [parsed["quote"][:6]]) if parsed.get("quote") else "未体现",
                    reason="手贴岗位的解析条目可编辑；与已确认事实的对应关系需在真实 M4 后端接入后生成，当前不猜测结论。",
                    source_ref="无可用事实",
                )
            )
    return items


def evaluate_job(state, job):
    conditions = [item for item in state["intent"]["conditions"] if item["level"] != "off"]
    hard = [item for item in conditions if item["level"] == "hard"]
    checks = []
    conflict = False
    unknown = False
    preference_hits = 0

    for condition in conditions:
        kind = condition.get("kind")
        if kind == "days":
            threshold = condition.get("threshold")
            disclosed = job.get("schedule_days")
            if condition["level"] == "preference":
                if disclosed is not None and threshold is not None and disclosed <= threshold:
                    preference_hits += 1
                continue
            if disclosed is None:
                state_label = "信息不足"
                evidence = "JD 未披露每周到岗天数"
                unknown = True
            elif threshold is not None and disclosed <= threshold:
                state_label = "符合"
                evidence = f"原文披露每周 {disclosed} 天，满足“{condition['value']}”"
            else:
                state_label = "不符合"
                evidence = (
                    f"原文要求每周至少 {disclosed} 天，与硬条件“{condition['value']}”冲突"
                )
                conflict = True
            checks.append(
                {
                    "id": condition["id"],
                    "label": condition["label"],
                    "value": condition["value"],
                    "state": state_label,
                    "tone": {"符合": "success", "不符合": "danger", "信息不足": "warning"}[state_label],
                    "evidence": evidence,
                    "job_quote": (
                        "原文未披露"
                        if disclosed is None
                        else f"原文每周至少 {disclosed} 天"
                    ),
                }
            )
        elif kind == "role":
            wanted = condition.get("role_values") or []
            matched = bool(wanted and set(job.get("role_tags", [])) & set(wanted))
            if condition["level"] == "preference":
                preference_hits += 1 if matched else 0
                continue
            state_label = "符合" if matched else "不符合"
            if not matched:
                conflict = True
            checks.append(
                {
                    "id": condition["id"],
                    "label": condition["label"],
                    "value": condition["value"],
                    "state": state_label,
                    "tone": "success" if matched else "danger",
                    "evidence": "岗位方向与意向一致" if matched else "岗位方向未命中意向条件",
                    "job_quote": f"{job.get('company', '')} · {job.get('title', '')}",
                }
            )
        elif kind == "remote":
            remote = job.get("remote")
            if condition["level"] == "preference":
                if remote is True:
                    preference_hits += 2
                elif remote is None:
                    preference_hits += 1
                checks.append(
                    {
                        "id": condition["id"],
                        "label": condition["label"],
                        "value": condition["value"],
                        "state": "偏好命中" if remote is True else ("偏好未知" if remote is None else "偏好未命中"),
                        "tone": "success" if remote is True else "neutral",
                        "evidence": "偏好只影响排序，不抵消硬条件冲突",
                        "job_quote": job.get("mode", "办公方式未知"),
                    }
                )
                continue
            if remote is None:
                state_label = "信息不足"
                unknown = True
            elif remote:
                state_label = "符合"
            else:
                state_label = "不符合"
                conflict = True
            checks.append(
                {
                    "id": condition["id"],
                    "label": condition["label"],
                    "value": condition["value"],
                    "state": state_label,
                    "tone": {"符合": "success", "不符合": "danger", "信息不足": "warning"}[state_label],
                    "evidence": f"来源披露：{job.get('mode', '未知')}",
                    "job_quote": job.get("mode", "办公方式未知"),
                }
            )
        elif condition["level"] == "hard":
            unknown = True
            checks.append(
                {
                    "id": condition["id"],
                    "label": condition["label"],
                    "value": condition["value"],
                    "state": "信息不足",
                    "tone": "warning",
                    "evidence": "自定义条件暂无结构化来源字段，需人工核对 JD 原文",
                    "job_quote": "待人工核对",
                }
            )

    if conflict:
        group = "不符合"
    elif unknown:
        group = "信息不足"
    else:
        group = "符合"
    return {
        "job": job,
        "group": group,
        "preference_hits": preference_hits,
        "checks": checks,
        "no_hard": not hard,
        "hard_count": len(hard),
    }


def search_groups(state):
    groups = {"符合": [], "信息不足": [], "不符合": []}
    results = [evaluate_job(state, job) for job in state["jobs"]]
    for result in results:
        job = result["job"]
        duplicates = []
        if job.get("duplicate_of"):
            other = job_by_id(state, job["duplicate_of"])
            if other:
                duplicates.append(other)
        result["duplicates"] = duplicates
        groups[result["group"]].append(result)
    for items in groups.values():
        items.sort(key=lambda item: (-item["preference_hits"], item["job"]["company"], item["job"]["title"]))
    return groups


def parse_intent(state, description):
    description = description.strip()
    if not description:
        return "请先写下自然语言求职意向。"
    days_match = re.search(
        r"(?:最多|不超过|至多|每周|一周)[^。；\n]{0,5}?([一二两三四五六七1-7])天",
        description,
    )
    days_map = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7}
    days_value = None
    if days_match:
        raw = days_match.group(1)
        days_value = int(raw) if raw.isdigit() else days_map.get(raw)
    conditions = []
    if days_value:
        conditions.append(
            {
                "id": "days",
                "label": "每周到岗天数",
                "value": f"≤ {days_value} 天",
                "threshold": days_value,
                "kind": "days",
                "level": "hard",
                "evidence": f"最多到岗 {days_value} 天",
            }
        )
    if "数据" in description or "分析" in description:
        conditions.append(
            {
                "id": "role",
                "label": "岗位方向",
                "value": "数据分析 / 运营分析",
                "role_values": ["data", "ops"],
                "kind": "role",
                "level": "hard",
                "evidence": "数据分析相关实习",
            }
        )
    elif "运营" in description:
        conditions.append(
            {
                "id": "role",
                "label": "岗位方向",
                "value": "运营分析",
                "role_values": ["ops"],
                "kind": "role",
                "level": "hard",
                "evidence": "运营相关岗位",
            }
        )
    if "远程" in description:
        conditions.append(
            {
                "id": "remote",
                "label": "办公方式",
                "value": "优先远程",
                "kind": "remote",
                "level": "preference",
                "evidence": "优先远程",
            }
        )
    if not conditions:
        conditions.append(
            {
                "id": "custom",
                "label": "自定义偏好",
                "value": description[:30],
                "kind": "custom",
                "level": "preference",
                "evidence": description[:30],
            }
        )
    state["intent"].update(
        {
            "description": description,
            "conditions": conditions,
            "parsed": True,
            "parsed_at": DEMO_NOW,
            "confirmed": False,
        }
    )
    return "意向已解析为演示条件草稿。请核对硬条件与偏好后确认，不会自动发送。"


def confirm_intent(state, post):
    intent = state["intent"]
    description = (post.get("description") or intent["description"]).strip()
    if not description:
        return "求职意向不能为空。"
    intent["description"] = description
    for condition in intent["conditions"]:
        cond_id = condition["id"]
        value = (post.get(f"value_{cond_id}") or condition["value"]).strip()
        level = post.get(f"level_{cond_id}", condition["level"])
        if level not in ("hard", "preference", "off"):
            level = condition["level"]
        condition["value"] = value or condition["value"]
        condition["level"] = level
        if cond_id == "days":
            match = re.search(r"(\d+|[一二两三四五六七])", condition["value"])
            if match:
                raw = match.group(1)
                mapping = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7}
                condition["threshold"] = (
                    int(raw) if raw.isdigit() else mapping.get(raw, condition.get("threshold"))
                )
    extra_label = (post.get("extra_label") or "").strip()
    extra_value = (post.get("extra_value") or "").strip()
    extra_level = post.get("extra_level", "preference")
    if extra_label and extra_value:
        next_id = f"extra_{len(intent['conditions']) + 1}"
        intent["conditions"].append(
            {
                "id": next_id,
                "label": extra_label[:24],
                "value": extra_value[:60],
                "kind": "custom",
                "level": extra_level if extra_level in ("hard", "preference") else "preference",
                "evidence": "用户手动补充",
            }
        )
    intent["confirmed"] = True
    intent["confirmed_at"] = DEMO_NOW
    intent["version"] = intent.get("version", 0) + 1
    has_hard = any(item["level"] == "hard" for item in intent["conditions"])
    if has_hard:
        return "已确认条件并完成演示首轮检索。来源状态、缓存与失败已分别标注。"
    return "已确认条件：未设硬条件，已按偏好排序并完成演示检索。"


def select_job(state, job_id):
    job = job_by_id(state, job_id)
    if not job:
        return "岗位不存在。"
    state["selected_job"] = job_id
    return f"已保留当前选择：{job['name']} · {job['company']} · {job['title']}。当前筛选结果与冲突仍持续显示。"


def retry_source(state, source_id, action):
    source = _find(state["sources"], source_id)
    if not source:
        return "来源不存在。"
    if action == "resume" and source["state"] == "已暂停":
        source.update(
            {
                "state": "已核验（演示恢复）",
                "tone": "success",
                "last_run": DEMO_NOW,
                "progress": "本人完成来源验证后恢复；其他来源不受影响",
                "action": "refresh",
                "action_label": "检查增量刷新（演示）",
            }
        )
        for job in state["jobs"]:
            if job.get("source_type") == source["name"]:
                job["cached"] = False
                job["cached_at"] = None
                job["status"] = "已核验"
        return f"{source['name']} 已恢复并核验，缓存标记已清除。"
    if action == "retry" and source["state"] == "暂时失败":
        source.update(
            {
                "state": "已核验（重试成功）",
                "tone": "success",
                "last_run": DEMO_NOW,
                "progress": "重试成功 · 新增 0 · 更新 0 · 幂等重放",
                "action": "refresh",
                "action_label": "检查增量刷新（演示）",
            }
        )
        for job in state["jobs"]:
            if job.get("source_type") == source["name"]:
                job["cached"] = False
                job["cached_at"] = None
                job["status"] = "已核验"
        return f"{source['name']} 暂时失败已重试成功；未重复插入岗位或版本。"
    if action == "refresh":
        source["last_run"] = DEMO_NOW
        source["progress"] = "检查完成 · 新增 0 · 更新 0 · 未变原文不新增版本"
        return f"{source['name']} 已检查到期刷新；幂等结果未新增重复岗位。"
    return "当前来源状态无需执行该操作。"


def _invalidate_approval(progress, reason):
    approval = progress.get("approval")
    if approval and approval.get("status") == "valid":
        approval["status"] = "invalid"
        approval["invalid_reason"] = reason
        approval["invalidated_at"] = DEMO_NOW
        for entry in progress.get("approval_history", []):
            if entry.get("id") == approval.get("id"):
                entry.update({
                    "status": "invalid",
                    "invalid_reason": reason,
                    "invalidated_at": DEMO_NOW,
                })
    if progress.get("status") == "approved" and (
        not approval or approval.get("status") != "valid"
    ):
        progress["status"] = "needs_review"


def _invalidate_job(state, job_id, reason):
    match = state["match"].get(job_id)
    if match:
        match["status"] = "stale"
        match["stale_reason"] = reason
        match["last_error"] = ""
    progress = progress_by_job(state, job_id)
    if progress:
        _invalidate_approval(progress, reason)
        if progress.get("status") == "approved":
            progress["status"] = "needs_review"


def add_manual_job(state, title, company, link, text):
    title = (title or "").strip()
    company = (company or "").strip()
    text = (text or "").strip()
    link = (link or "").strip()
    if not title or not company or not text:
        return None, "岗位名称、公司和 JD 原文均为必填；链接可留空。"
    if link and not re.match(r"^https?://[^\s]+\.[^\s]+", link):
        return None, "请填写有效的 HTTP(S) 链接，或留空。"
    next_number = len(state["jobs"]) + 1
    job_id = f"j{next_number}"
    while job_by_id(state, job_id):
        next_number += 1
        job_id = f"j{next_number}"
    parsed = []
    for index, line in enumerate(text.splitlines(), 1):
        cleaned = re.sub(r"^\s*\d+[.、)]\s*", "", line).strip()
        if len(cleaned) < 8 or cleaned.endswith("：") or "：" in cleaned[:8]:
            continue
        kind = "加分项" if any(word in cleaned for word in ("优先", "加分")) else "明确要求"
        parsed.append(
            {
                "id": f"custom_{index}",
                "kind": kind,
                "original_kind": kind,
                "label": cleaned[:34],
                "quote": cleaned,
            }
        )
    if not parsed:
        first_line = text.splitlines()[0]
        parsed = [
            {
                "id": "custom_1",
                "kind": "明确要求",
                "original_kind": "明确要求",
                "label": first_line[:34],
                "quote": first_line,
            }
        ]
    job = {
        "id": job_id,
        "name": f"手贴岗 {job_id.upper()}",
        "title": title[:160],
        "company": company[:160],
        "source_type": "用户手贴 JD",
        "source_id": f"manual-{job_id}",
        "status": "用户提供／外部未核验",
        "link": link,
        "salary": "未披露",
        "mode": "原文未说明",
        "city": "未披露",
        "published": "未披露",
        "fetched_at": DEMO_NOW,
        "verified_at": "未执行外部核验",
        "permission": "用户提供原文；链接存在不等于已核验，不宣传为真实可投岗位",
        "permission_uses": [
            {"label": "展示", "state": "用户自备"},
            {"label": "快照", "state": "用户原文"},
            {"label": "AI 分析", "state": "需模型授权"},
        ],
        "schedule_days": None,
        "remote": None,
        "role_tags": ["data"] if "数据" in title or "分析" in title else ["ops"],
        "cached": False,
        "cached_at": None,
        "duplicate_of": None,
        "jd_versions": [{"number": 1, "created_at": DEMO_NOW, "text": text}],
        "parsed": parsed,
        "parsed_by_version": {"1": deepcopy(parsed)},
    }
    state["jobs"].append(job)
    state["questions"][job_id] = []
    state["match"][job_id] = {
        "status": "not_started",
        "run": 0,
        "ran_at": "",
        "stale_reason": "",
        "last_error": "",
        "items": [],
        "binding": _binding_for(state, job_id, 1),
    }
    state["selected_job"] = job_id
    return job, "已保存用户手贴 JD 第 1 版，并标记“用户提供／外部未核验”。可继续编辑解析或进入匹配。"


def edit_job_parse(state, job_id, item_id, kind, label, quote):
    job = job_by_id(state, job_id)
    if not job:
        return False, "岗位不存在。"
    item = _find(job["parsed"], item_id)
    if not item:
        return False, "解析条目不存在。"
    if item.get("original_kind") == "系统推断" and kind == "明确要求":
        return False, "系统推断不能升格为明确要求；可保留推断或改为加分项并重新核对。"
    if kind not in JOB_KINDS:
        return False, "解析类型无效。"
    label = (label or "").strip()
    quote = (quote or "").strip()
    if not label or not quote:
        return False, "条目标题与原句均不能为空。"
    item["kind"] = kind
    item["label"] = label[:120]
    item["quote"] = quote[:500]
    version_number = str(job["jd_versions"][0]["number"])
    job["parsed_by_version"][version_number] = deepcopy(job["parsed"])
    _invalidate_job(state, job_id, "JD 解析条目已由用户纠正，旧报告和审批需重新核对。")
    progress = progress_by_job(state, job_id)
    if progress:
        for proposal in progress.get("proposals", []):
            if proposal["status"] in ("pending", "accepted"):
                proposal["status"] = "needs_review"
                proposal["status_note"] = "JD 解析已由用户纠正，需按当前 JD 重新核对本提案。"
    return True, "已保存解析修正。系统推断未升格为硬要求；旧报告、审批与相关提案已标记需复核。"


# ---------------------------------------------------------------------------
# Progress helpers, view-model support and local state transitions (demo only)
# ---------------------------------------------------------------------------


def _date_plus(days):
    base = date.fromisoformat(DEMO_TODAY)
    return (base + timedelta(days=days)).isoformat()


def _ensure_progress_defaults(progress):
    if "saved_snapshot" not in progress:
        progress["saved_snapshot"] = {
            "lines": deepcopy(progress.get("saved_lines", [])),
            "proposal_statuses": {
                p["id"]: p["status"] for p in progress.get("proposals", [])
            },
            "proposal_edited": {
                p["id"]: p.get("edited_text", "") for p in progress.get("proposals", [])
            },
            "skills_position": progress.get("saved_skills_position", "end"),
        }
    progress.setdefault("undo_stack", [])
    progress.setdefault("proposals", [])
    progress.setdefault("approval_history", [])
    progress.setdefault("dirty", progress.get("lines") != progress.get("saved_lines"))
    if "version_history" not in progress:
        progress["version_history"] = [
            {
                "label": f"v{progress.get('saved_version', 1)}",
                "status": progress.get("status", "draft"),
                "saved_at": progress.get("saved_at", DEMO_NOW),
                "note": "已终审绑定" if progress.get("status") == "approved" else "初始已保存版本",
            }
        ]
    if "deleted" not in progress:
        progress["deleted"] = False


def ensure_progress(state, job_id):
    progress = progress_by_job(state, job_id)
    if progress is not None:
        _ensure_progress_defaults(progress)
        return progress
    job = job_by_id(state, job_id)
    if not job:
        return None
    resume = resume_by_id(state, "r1")
    lines = (
        resume["versions"][-1]["text"].splitlines()
        if resume and resume.get("versions")
        else []
    )
    progress = {
        "resume_title": f"{state['account']['name']} · {job['company']} {job['title']}",
        "status": "draft",
        "lines": deepcopy(lines),
        "saved_lines": deepcopy(lines),
        "saved_version": 1,
        "saved_at": DEMO_NOW,
        "dirty": False,
        "undo_stack": [],
        "skills_position": "end",
        "saved_skills_position": "end",
        "approval": None,
        "approval_history": [],
        "proposals": [],
        "deleted": False,
    }
    _ensure_progress_defaults(progress)
    progress["version_history"] = [
        {
            "label": "v1",
            "status": "draft",
            "saved_at": DEMO_NOW,
            "note": "从当前简历初稿生成",
        }
    ]
    state["progress"][job_id] = progress
    state.setdefault("questions", {}).setdefault(job_id, [])
    if job_id not in state["match"]:
        state["match"][job_id] = {
            "status": "not_started",
            "run": 0,
            "ran_at": "",
            "stale_reason": "",
            "last_error": "",
            "items": [],
            "binding": _binding_for(state, job_id, job["jd_versions"][0]["number"]),
        }
    return progress


def _touch_retention(state, kind, target_id, note="主动操作后重算 90 天"):
    for item in state.get("retention", []):
        target = item.get("target") or {}
        if target.get("kind") == kind and target.get("id") == target_id and item.get("status") != "deleted":
            item["last_active"] = DEMO_NOW
            item["expires"] = _date_plus(90)
            item["days_left"] = 90
            item["status"] = "active"
            item["timer_note"] = note
            item["reminders"] = [
                {"day": 7, "status": "pending", "label": "到期前 7 天提醒"},
                {"day": 1, "status": "pending", "label": "到期前 1 天再次提醒"},
            ]


def current_fact_refs(state, job_id):
    refs = []
    for fact in state["facts"]:
        if fact["status"] == "confirmed" and job_id in fact.get("selected_for", []):
            refs.append(
                {
                    "id": fact["id"],
                    "code": fact["code"],
                    "version": fact["version"],
                    "text": fact["text"],
                    "confirmed_at": fact["confirmed_at"],
                }
            )
    return refs


def _fact_ref_label_for(fact):
    return _fact_ref_label(fact)


def _append_fact_history(fact, action, status, text=None):
    fact["history"].insert(
        0,
        {
            "number": fact["version"],
            "action": action,
            "text": text if text is not None else fact["text"],
            "created_at": DEMO_NOW,
            "status": status,
        },
    )


def _invalidate_fact_dependents(state, fact, reason):
    job_ids = set(fact.get("selected_for", []))
    for job_id, progress in state.get("progress", {}).items():
        for proposal in progress.get("proposals", []):
            if fact["id"] in (proposal.get("fact_refs") or []):
                job_ids.add(job_id)
    for job_id in sorted(job_ids):
        _invalidate_job(state, job_id, reason)
        progress = progress_by_job(state, job_id)
        if progress:
            for proposal in progress.get("proposals", []):
                if fact["id"] in (proposal.get("fact_refs") or []):
                    if proposal["status"] in ("pending", "accepted", "needs_review"):
                        proposal["status"] = "needs_review"
                        proposal["status_note"] = (
                            f"引用事实 {fact['code']} 已变更或停用，需按当前正文重新核对。"
                        )
    fact["selected_for"] = []


def confirm_fact(state, fact_id):
    fact = fact_by_id(state, fact_id)
    if not fact:
        return False, "事实不存在。"
    if fact["status"] == "confirmed":
        return False, f"{fact['code']} 已经是确认状态。"
    conflict_id = fact.get("conflict_with")
    if conflict_id:
        other = fact_by_id(state, conflict_id)
        if other and other["status"] == "confirmed":
            return (
                False,
                f"材料矛盾待核对：{fact.get('conflict_note') or '与已确认事实冲突'} "
                f"请先修正或删除草稿 {fact['code']}，澄清前不能确认。",
            )
    fact["status"] = "confirmed"
    fact["confirmed_at"] = DEMO_NOW
    _append_fact_history(fact, "逐项确认", "已确认")
    return True, (
        f"已确认 {fact['code']}（第 {fact['version']} 版）。"
        "只有在事实详情中为目标岗位显式选用后，它才会进入该岗匹配依据。"
    )


def withdraw_fact(state, fact_id):
    fact = fact_by_id(state, fact_id)
    if not fact:
        return False, "事实不存在。"
    if fact["status"] != "confirmed":
        return False, f"{fact['code']} 当前不是已确认状态。"
    affected = list(fact.get("selected_for", []))
    _invalidate_fact_dependents(
        state,
        fact,
        f"已确认事实 {fact['code']} 撤回确认，原引用、匹配报告与审批失效。",
    )
    fact["status"] = "pending"
    fact["confirmed_at"] = None
    _append_fact_history(fact, "撤回确认", "待确认")
    suffix = f"原引用岗位 {len(affected)} 个的匹配报告与审批已失效。" if affected else ""
    return True, f"已撤回 {fact['code']} 的确认；待确认草稿不可作为依据。{suffix}"


def edit_fact(state, fact_id, category, text):
    fact = fact_by_id(state, fact_id)
    if not fact:
        return False, "事实不存在。"
    text = (text or "").strip()
    category = (category or "").strip()
    if not text:
        return False, "事实内容不能为空。"
    if category not in CATEGORIES:
        return False, "事实类别无效。"
    if text == fact["text"] and category == fact["category"]:
        return False, "内容与类别没有变化，没有生成新版本。"
    affected = list(fact.get("selected_for", []))
    number = fact["version"] + 1
    _invalidate_fact_dependents(
        state,
        fact,
        f"已确认事实 {fact['code']} 修改为第 {number} 版待确认；原引用、匹配报告与审批失效。",
    )
    fact["version"] = number
    fact["text"] = text
    fact["category"] = category
    fact["status"] = "pending"
    fact["confirmed_at"] = None
    fact["origin"] = "用户修正"
    _append_fact_history(fact, "用户修正", "待确认", text)
    suffix = (
        f"受影响岗位 {len(affected)} 个的引用、匹配报告及审批已失效，相关提案标为需复核。"
        if affected
        else "请重新确认后按岗选用。"
    )
    return True, f"已保存 {fact['code']} 第 {number} 版修正，状态回到待确认。{suffix}"


def split_fact(state, fact_id, category, text, second_category, second_text):
    fact = fact_by_id(state, fact_id)
    if not fact:
        return False, "事实不存在。"
    category = (category or fact["category"]).strip()
    text = (text or "").strip()
    second_category = (second_category or "").strip()
    second_text = (second_text or "").strip()
    if category not in CATEGORIES or second_category not in CATEGORIES:
        return False, "事实类别无效。"
    if not text or not second_text:
        return False, "拆分后的两项内容都不能为空。"
    affected = list(fact.get("selected_for", []))
    number = fact["version"] + 1
    _invalidate_fact_dependents(
        state,
        fact,
        f"已确认事实 {fact['code']} 被拆分为两项待确认草稿，原引用、匹配报告与审批失效。",
    )
    fact["version"] = number
    fact["category"] = category
    fact["text"] = text
    fact["status"] = "pending"
    fact["confirmed_at"] = None
    fact["origin"] = "用户拆分"
    _append_fact_history(fact, "用户拆分", "待确认", text)
    new_fact = _new_fact(
        state,
        category=second_category,
        text=second_text,
        origin="用户拆分",
        source_resume=fact.get("source_resume"),
        source_version=fact.get("source_version"),
        line=fact.get("line"),
        quote=fact.get("quote") or "拆分自同一条经历，无独立原文位置",
        action="用户拆分草稿",
    )
    suffix = f"受影响岗位 {len(affected)} 个已标记需复核。" if affected else ""
    return (
        True,
        f"已拆为两项待确认草稿：{fact['code']}（第 {number} 版）与 {new_fact['code']}。{suffix}",
    )


def _new_fact(
    state,
    *,
    category,
    text,
    origin,
    source_resume=None,
    source_version=None,
    line=None,
    quote="用户补充，无原文位置",
    action="用户补充草稿",
    conflict_with=None,
    conflict_note="",
):
    code = _next_fact_code(state)
    fact_id = f"f{code[1:]}"
    while fact_by_id(state, fact_id):
        fact_id = f"{fact_id}x"
    fact = {
        "id": fact_id,
        "code": code,
        "category": category,
        "text": text,
        "status": "pending",
        "version": 1,
        "origin": origin,
        "source_resume": source_resume,
        "source_version": source_version,
        "line": line,
        "quote": quote,
        "confirmed_at": None,
        "selected_for": [],
        "phrases": _phrases_for_text(text),
        "history": [
            {
                "number": 1,
                "action": action,
                "text": text,
                "created_at": DEMO_NOW,
                "status": "待确认",
            }
        ],
    }
    if conflict_with:
        fact["conflict_with"] = conflict_with
        fact["conflict_note"] = conflict_note
    state["facts"].append(fact)
    return fact


def add_fact(state, category, text):
    category = (category or "").strip()
    text = (text or "").strip()
    if category not in CATEGORIES:
        return False, "请选择有效的事实类别。"
    if not text:
        return False, "请填写真实经历内容。"
    if len(text) > 500:
        return False, "事实内容请控制在 500 字以内，保持为可核对的一条经历。"
    fact = _new_fact(
        state,
        category=category,
        text=text,
        origin="用户补充",
        quote="用户补充，无原文位置",
        action="用户补充草稿",
    )
    return (
        True,
        f"已补充 {fact['code']} 为待确认草稿（用户补充，第 1 版）。确认后才可为目标岗位选用。",
    )


def toggle_fact_selection(state, fact_id, job_id, select):
    fact = fact_by_id(state, fact_id)
    if not fact:
        return False, "事实不存在。"
    job = job_by_id(state, job_id)
    if not job:
        return False, "岗位不存在。"
    if select:
        if fact["status"] != "confirmed":
            return False, f"{fact['code']} 尚未确认，不能为目标岗位选用。"
        if job_id in fact["selected_for"]:
            return False, f"{fact['code']} 已为 {job['name']} 选用。"
        fact["selected_for"].append(job_id)
        _invalidate_job(
            state,
            job_id,
            f"已确认事实 {fact['code']} 新选用到本岗；旧报告与旧审批需重新核对。",
        )
        return (
            True,
            f"已为 {job['name']} 显式选用 {fact['code']}（第 {fact['version']} 版）。"
            "请重新分析匹配报告后再写入正文。",
        )
    if job_id not in fact["selected_for"]:
        return False, f"{fact['code']} 未为 {job['name']} 选用。"
    fact["selected_for"] = [jid for jid in fact["selected_for"] if jid != job_id]
    _invalidate_job(
        state,
        job_id,
        f"已确认事实 {fact['code']} 取消对本岗的选用；旧报告与审批失效。",
    )
    progress = progress_by_job(state, job_id)
    if progress:
        for proposal in progress.get("proposals", []):
            if fact["id"] in (proposal.get("fact_refs") or []) and proposal["status"] in (
                "pending",
                "accepted",
                "needs_review",
            ):
                proposal["status"] = "needs_review"
                proposal["status_note"] = (
                    f"引用事实 {fact['code']} 已取消本岗选用，需按当前正文重新核对。"
                )
    return (
        True,
        f"已取消 {fact['code']} 对 {job['name']} 的选用；相关提案标为需复核，正文未被自动替换。",
    )


def _line_matches_phrases(line, phrases):
    stripped = line.strip().rstrip("。")
    if not stripped:
        return False
    for phrase in phrases or []:
        p = (phrase or "").strip()
        if not p:
            continue
        p_clean = p.rstrip("。")
        if stripped == p_clean or p_clean in line or stripped in p:
            return True
    return False


def _remove_lines_for_fact(lines, fact):
    kept, removed = [], []
    for line in lines:
        if _line_matches_phrases(line, fact.get("phrases", [])):
            removed.append(line)
        else:
            kept.append(line)
    return kept, removed


def fact_impact(state, fact_id):
    fact = fact_by_id(state, fact_id)
    if not fact:
        return None
    job_ids = set(fact.get("selected_for", []))
    for job_id, progress in state.get("progress", {}).items():
        for proposal in progress.get("proposals", []):
            if fact["id"] in (proposal.get("fact_refs") or []):
                job_ids.add(job_id)
        for key in ("lines", "saved_lines"):
            for line in progress.get(key, []):
                if _line_matches_phrases(line, fact.get("phrases", [])):
                    job_ids.add(job_id)
                    break
    versions = []
    for job_id in sorted(job_ids):
        progress = progress_by_job(state, job_id)
        if not progress:
            continue
        removed = [
            line
            for line in progress.get("lines", [])
            if _line_matches_phrases(line, fact.get("phrases", []))
        ]
        versions.append(
            {
                "job_id": job_id,
                "job": job_by_id(state, job_id),
                "resume_title": progress.get("resume_title", ""),
                "selected": job_id in fact.get("selected_for", []),
                "proposal_refs": [
                    p["title"]
                    for p in progress.get("proposals", [])
                    if fact["id"] in (p.get("fact_refs") or [])
                ],
                "removed_lines": removed,
                "approval": progress.get("approval"),
                "status": progress.get("status"),
            }
        )
    retention_hit = any(
        (item.get("target") or {}).get("kind") == "fact"
        and (item.get("target") or {}).get("id") == fact_id
        for item in state.get("retention", [])
    )
    return {"fact": fact, "versions": versions, "retention": retention_hit}


def _delete_fact_internal(state, fact_id):
    fact = fact_by_id(state, fact_id)
    if not fact:
        return None
    impact = fact_impact(state, fact_id)
    affected_jobs = []
    for version in impact["versions"]:
        job_id = version["job_id"]
        progress = progress_by_job(state, job_id)
        if not progress:
            continue
        removed_all = []
        for key in ("lines", "saved_lines"):
            kept, removed = _remove_lines_for_fact(progress.get(key, []), fact)
            progress[key] = kept
            removed_all.extend(removed)
        snapshot = progress.get("saved_snapshot")
        if snapshot:
            kept, removed = _remove_lines_for_fact(snapshot.get("lines", []), fact)
            snapshot["lines"] = kept
        progress["dirty"] = progress.get("lines") != progress.get("saved_lines")
        for proposal in progress.get("proposals", []):
            if fact["id"] in (proposal.get("fact_refs") or []):
                proposal["status"] = "needs_review"
                proposal["status_note"] = (
                    f"引用事实 {fact['code']} 已删除，相关正文已清除，提案需按当前正文重新核对。"
                )
        had_approval = bool(progress.get("approval"))
        _invalidate_job(
            state,
            job_id,
            f"所依赖的事实 {fact['code']} 已删除，相关内容已从正文清除，其余保留为待复核草稿，原审批失效。",
        )
        if had_approval or removed_all or version["selected"]:
            progress["status"] = "needs_review"
        if progress.get("approval"):
            progress["approval"]["status"] = "invalid"
            if not progress["approval"].get("invalid_reason"):
                progress["approval"]["invalid_reason"] = (
                    f"所依赖的事实 {fact['code']} 已删除，审批失效。"
                )
            for entry in progress.get("approval_history", []):
                if entry.get("id") == progress["approval"].get("id"):
                    entry["status"] = "invalid"
                    entry["invalid_reason"] = progress["approval"]["invalid_reason"]
                    entry["invalidated_at"] = DEMO_NOW
        affected_jobs.append(
            {
                "job_id": job_id,
                "job": version["job"],
                "resume_title": progress.get("resume_title"),
                "removed_lines": removed_all,
            }
        )
    for question_list in state.get("questions", {}).values():
        for question in question_list:
            if question.get("draft_fact_id") == fact_id:
                question["draft_fact_id"] = None
                question["draft_removed"] = True
    state["facts"] = [f for f in state["facts"] if f["id"] != fact_id]
    state["retention"] = [
        item
        for item in state.get("retention", [])
        if not (
            (item.get("target") or {}).get("kind") == "fact"
            and (item.get("target") or {}).get("id") == fact_id
        )
    ]
    state.setdefault("deletions", []).insert(
        0,
        {
            "kind": "manual",
            "name": f"{fact['code']} · {fact['text'][:28]}",
            "time": DEMO_NOW,
            "detail": (
                "用户确认删除经历事实；在线副本立即清除，引用版本相关正文已清除并保留为待复核草稿，"
                "受影响审批失效。备份隔离与 30 天内清除由真实 M7 回执记录，演示仅清除会话状态。"
            ),
            "tone": "warning",
        },
    )
    return {"fact": fact, "jobs": affected_jobs}


def delete_fact(state, fact_id):
    result = _delete_fact_internal(state, fact_id)
    if not result:
        return False, "事实不存在。"
    job_labels = "、".join(
        job["job"]["name"] for job in result["jobs"] if job.get("job")
    )
    suffix = f"受影响版本：{job_labels}。" if job_labels else "没有按岗版本引用它。"
    return (
        True,
        f"已删除 {result['fact']['code']} 并清除引用版本中的相关内容；其余内容保留为待复核草稿，审批失效。{suffix}",
    )


def resume_delete_impact(state, resume_id):
    resume = resume_by_id(state, resume_id)
    if not resume or resume.get("deleted"):
        return None
    facts = [f for f in state["facts"] if f.get("source_resume") == resume_id]
    affected = {}
    for fact in facts:
        impact = fact_impact(state, fact["id"]) or {"versions": []}
        for version in impact["versions"]:
            entry = affected.setdefault(
                version["job_id"],
                {
                    "job_id": version["job_id"],
                    "job": version["job"],
                    "resume_title": version["resume_title"],
                    "facts": [],
                    "removed_lines": [],
                    "approval": version["approval"],
                    "status": version["status"],
                },
            )
            entry["facts"].append(fact["code"])
            for line in version["removed_lines"]:
                if line not in entry["removed_lines"]:
                    entry["removed_lines"].append(line)
    return {"resume": resume, "facts": facts, "versions": list(affected.values())}


def delete_resume(state, resume_id):
    impact = resume_delete_impact(state, resume_id)
    if not impact:
        return False, "原稿不存在。"
    jobs = set()
    for fact in impact["facts"]:
        result = _delete_fact_internal(state, fact["id"])
        for job in result["jobs"] if result else []:
            jobs.add(job["job_id"])
    resume = impact["resume"]
    resume["deleted"] = True
    state["resumes"] = [r for r in state["resumes"] if r["id"] != resume_id]
    state["retention"] = [
        item
        for item in state.get("retention", [])
        if not (
            (item.get("target") or {}).get("kind") == "resume"
            and (item.get("target") or {}).get("id") == resume_id
        )
    ]
    state.setdefault("deletions", []).insert(
        0,
        {
            "kind": "manual",
            "name": resume.get("original_name") or resume["title"],
            "time": DEMO_NOW,
            "detail": (
                "用户确认删除原稿；在线副本立即清除，衍生事实与引用版本中的相关内容已清除，"
                "受影响版本保留为待复核草稿且审批失效。"
            ),
            "tone": "warning",
        },
    )
    suffix = f"受影响按岗版本 {len(jobs)} 个。" if jobs else ""
    return (
        True,
        f"已删除原稿《{resume['title']}》及 {len(impact['facts'])} 项衍生事实。{suffix}",
    )


def add_resume(
    state,
    title,
    text,
    original_name="",
    source_type="粘贴文本",
    extract_facts=True,
):
    text = (text or "").strip("\n")
    if not text.strip():
        return None, "请粘贴简历正文，或选择文本型 PDF。"
    cleaned_title = (title or "").strip()
    if not cleaned_title:
        first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
        cleaned_title = first_line[:40] or "未命名初稿"
    next_number = len(state["resumes"]) + 1
    resume_id = f"r{next_number}"
    while resume_by_id(state, resume_id):
        next_number += 1
        resume_id = f"r{next_number}"
    resume = {
        "id": resume_id,
        "title": cleaned_title,
        "original_name": original_name or "粘贴文本（无上传文件）",
        "source_type": source_type,
        "uploaded": DEMO_NOW,
        "updated": DEMO_NOW,
        "current_version": 1,
        "status": "解析完成",
        "deleted": False,
        "versions": [
            {"number": 1, "created_at": DEMO_NOW, "action": "导入原稿", "text": text}
        ],
    }
    state["resumes"].append(resume)
    # Create a small number of pending drafts so the demo flow continues.
    created = []
    for index, line in enumerate(text.splitlines(), 1) if extract_facts else []:
        cleaned = line.strip()
        if len(cleaned) < 6 or "@" in cleaned or "电话" in cleaned or "手机" in cleaned:
            continue
        if any(word in cleaned for word in ("大学", "学校", "学院", "本科", "硕士")):
            category = "教育"
        elif any(word in cleaned for word in ("技能", "SQL", "Python", "Excel", "工具")):
            category = "技能"
        elif any(word in cleaned for word in ("实习", "公司")):
            category = "实习"
        elif any(word in cleaned for word in ("项目", "核对", "负责", "贡献")):
            category = "个人贡献"
        else:
            category = "其他经历"
        created.append(
            _new_fact(
                state,
                category=category,
                text=cleaned[:180],
                origin="本地提取（演示）",
                source_resume=resume_id,
                source_version=1,
                line=index,
                quote=cleaned,
                action="初稿",
            )
        )
        if len(created) >= 3:
            break
    state.setdefault("retention", []).append(
        {
            "id": f"ret_resume_{resume_id}",
            "type": "原稿",
            "name": original_name or cleaned_title,
            "target": {"kind": "resume", "id": resume_id},
            "last_active": DEMO_NOW,
            "expires": _date_plus(90),
            "days_left": 90,
            "status": "active",
            "timer_note": "导入后开始 90 天计时；查看不重置",
            "reminders": [
                {"day": 7, "status": "pending", "label": "到期前 7 天提醒"},
                {"day": 1, "status": "pending", "label": "到期前 1 天再次提醒"},
            ],
        }
    )
    draft_note = f"并生成 {len(created)} 项待确认事实草稿" if created else ""
    return (
        resume,
        f"已导入演示原稿《{cleaned_title}》并保存第 1 版{draft_note}。原稿只读保留，后续修正另存版本。",
    )


def edit_resume(state, resume_id, text, expected_version):
    resume = resume_by_id(state, resume_id)
    if not resume or resume.get("deleted"):
        return False, "原稿不存在。"
    try:
        expected = int(expected_version)
    except (TypeError, ValueError):
        return False, "缺少版本信息，请刷新核对后再保存。"
    if expected != resume["current_version"]:
        return False, "已有新版本。请复制未保存的内容，刷新核对后再保存。"
    if not text or not text.strip():
        return False, "简历正文不能为空。"
    if text == resume["versions"][-1]["text"]:
        return False, "内容未变化，没有生成新版本。"
    number = resume["current_version"] + 1
    resume["versions"].append(
        {"number": number, "created_at": DEMO_NOW, "action": "用户修正", "text": text}
    )
    resume["current_version"] = number
    resume["updated"] = DEMO_NOW
    _touch_retention(state, "resume", resume_id, note="主动编辑后重算 90 天")
    return True, f"已保存第 {number} 版修正；原稿与历史版本保留，90 天计时已按主动编辑重算。"


def delete_version(state, job_id):
    progress = progress_by_job(state, job_id)
    if not progress:
        return False, "按岗简历版本不存在。", False
    job = job_by_id(state, job_id)
    name = progress.get("resume_title") or (job["title"] if job else job_id)
    approval_valid = bool(
        progress.get("approval") and progress["approval"].get("status") == "valid"
    )
    del state["progress"][job_id]
    state["retention"] = [
        item
        for item in state.get("retention", [])
        if not (
            (item.get("target") or {}).get("kind") == "version"
            and (item.get("target") or {}).get("id") == job_id
        )
    ]
    state.setdefault("deletions", []).insert(
        0,
        {
            "kind": "manual",
            "name": name,
            "time": DEMO_NOW,
            "detail": (
                "用户确认删除按岗简历；在线副本、草稿与审批立即清除。岗位与 JD 保留，"
                "可重新进入工作台生成新版本。"
            ),
            "tone": "warning",
        },
    )
    return (
        True,
        f"已删除按岗简历《{name}》及其草稿与审批；岗位与 JD 保留。",
        approval_valid,
    )


def set_consent(state, consent_id, action):
    consent = consent_by_id(state, consent_id)
    if not consent:
        return False, "授权记录不存在。"
    if action == "revoke":
        if consent["status"] != "active":
            return False, "该授权当前不是有效状态。"
        consent["status"] = "revoked"
        consent["status_label"] = "已撤回"
        consent["status_tone"] = "danger"
        consent["action_label"] = "重新授权"
        consent["revoked_at"] = DEMO_NOW
        state.setdefault("consent_log", []).insert(
            0,
            {
                "time": DEMO_NOW,
                "event": "授权撤回",
                "scope": consent["purpose"],
                "result": "停止后续发送；本地资料保留，已发送内容无法追回",
                "tone": "warning",
            },
        )
        return (
            True,
            f"已撤回“{consent['purpose']}”授权：后续发送、排队与失败重试均已停止；"
            "本地已输入内容保留，已发送内容无法追回。",
        )
    if action == "grant":
        if consent["status"] == "active":
            return False, "该授权当前有效，无需重复授权。"
        consent["status"] = "active"
        consent["status_label"] = "有效"
        consent["status_tone"] = "success"
        consent["action_label"] = "撤回授权"
        consent["granted_at"] = DEMO_NOW
        consent.pop("revoked_at", None)
        state.setdefault("consent_log", []).insert(
            0,
            {
                "time": DEMO_NOW,
                "event": "重新授权",
                "scope": consent["purpose"],
                "result": "接收方、用途与字段范围不变，授权持续有效",
                "tone": "success",
            },
        )
        return True, f"已重新授权“{consent['purpose']}”；仅发送列明字段。"
    return False, "未知授权操作。"


def update_model(state, base_url, model, enabled):
    base_url = (base_url or "").strip().rstrip("/")
    model = (model or "").strip()
    if not base_url.startswith(("http://", "https://")) or " " in base_url or not model:
        return False, "请填写以 http:// 或 https:// 开头的接口地址与模型名称。"
    if base_url.startswith("http://") and not any(
        host in base_url for host in ("localhost", "127.0.0.1", "[::1]")
    ):
        return False, "仅本机演示端点可使用 HTTP，其他接收方请使用 HTTPS。"
    account_model = state["account"]["model"]
    changed = account_model["base_url"] != base_url or account_model["model"] != model
    account_model["base_url"] = base_url
    account_model["model"] = model
    account_model["enabled"] = bool(enabled)
    message = "模型配置已保存（演示）。"
    if changed:
        account_model["test_status"] = "untested"
        account_model["tested_at"] = ""
        account_model["test_message"] = "接收方或模型已变更，尚未重新测试连接。"
        revoked = 0
        for consent in state.get("consents", []):
            if consent["status"] == "active":
                consent["status"] = "revoked"
                consent["status_label"] = "需重新授权"
                consent["status_tone"] = "warning"
                consent["action_label"] = "重新授权"
                revoked += 1
        if revoked:
            state.setdefault("consent_log", []).insert(
                0,
                {
                    "time": DEMO_NOW,
                    "event": "接收方变更",
                    "scope": f"{revoked} 项授权",
                    "result": "接收方变化须重新授权，已停止后续发送",
                    "tone": "warning",
                },
            )
            message = (
                "模型配置已保存（演示）。接收方已变更："
                f"{revoked} 项授权需要重新授权，未授权前不会发送。"
            )
    return True, message


def test_model(state):
    account_model = state["account"]["model"]
    if not account_model.get("enabled"):
        return False, "模型已停用，未发起连接测试。"
    base_url = account_model.get("base_url", "")
    if not base_url.startswith(("http://", "https://")):
        account_model["test_status"] = "error"
        account_model["tested_at"] = DEMO_NOW
        account_model["test_message"] = "接口地址格式无效，未发起连接。"
        return False, account_model["test_message"]
    if "fail" in base_url.lower() or "error" in base_url.lower():
        account_model["test_status"] = "error"
        account_model["tested_at"] = DEMO_NOW
        account_model["test_message"] = "演示连接失败：地址不可达，请检查后重试。"
        return False, account_model["test_message"]
    account_model["test_status"] = "success"
    account_model["tested_at"] = DEMO_NOW
    account_model["test_message"] = (
        "演示连接成功：接收方与模型字段校验通过，未发起真实网络请求。"
    )
    return True, account_model["test_message"]


def run_match(state, job_id):
    job = job_by_id(state, job_id)
    if not job:
        return False, "岗位不存在。"
    match = state["match"].setdefault(
        job_id,
        {
            "status": "not_started",
            "run": 0,
            "ran_at": "",
            "stale_reason": "",
            "last_error": "",
            "items": [],
            "binding": _binding_for(state, job_id, job["jd_versions"][0]["number"]),
        },
    )
    if not consent_active(state, "match"):
        match["last_error"] = (
            "模型处理授权已撤回或未授权：未发送岗位、简历或事实资料。"
            "本地内容保留；请到“账户与授权”重新授权后重试。"
        )
        return False, match["last_error"]
    progress = progress_by_job(state, job_id)
    if progress is not None:
        _ensure_progress_defaults(progress)
    items = build_match_items(state, job_id)
    match["run"] = match.get("run", 0) + 1
    match["status"] = "complete"
    match["ran_at"] = DEMO_NOW
    match["stale_reason"] = ""
    match["last_error"] = ""
    match["items"] = items
    match["binding"] = _binding_for(state, job_id, job["jd_versions"][0]["number"])
    if job_id == "a":
        _seed_sample_proposals(state, "a")
    return (
        True,
        f"已完成 {job['name']} 演示匹配分析（第 {match['run']} 次，虚构演示数据，未调用真实模型）。"
        "旧提案若引用的事实或 JD 版本已变化，已标为需复核。",
    )


def answer_question(state, job_id, question_id, answer):
    job = job_by_id(state, job_id)
    if not job:
        return False, "岗位不存在。"
    questions = state.setdefault("questions", {}).setdefault(job_id, [])
    question = _find(questions, question_id)
    if not question:
        return False, "追问不存在。"
    answer = (answer or "").strip()
    if not answer:
        return False, "请先写下真实回答，再保存为待确认事实草稿。"
    if len(answer) > 500:
        return False, "回答请控制在 500 字以内，保持为可核对的一条事实。"
    question["status"] = "answered"
    question["answer"] = answer
    question["answered_at"] = DEMO_NOW
    draft = fact_by_id(state, question.get("draft_fact_id")) if question.get("draft_fact_id") else None
    if draft is None:
        draft = _new_fact(
            state,
            category="个人贡献",
            text=answer,
            origin="贡献追问回答",
            source_resume=None,
            source_version=None,
            line=None,
            quote=f"来自 {job['name']} 贡献追问回答 · 尚未确认",
            action="追问回答草稿",
        )
        question["draft_fact_id"] = draft["id"]
        question.pop("draft_removed", None)
    elif draft["status"] == "pending":
        if draft["text"] != answer:
            draft["version"] += 1
            draft["text"] = answer
            draft["phrases"] = _phrases_for_text(answer)
            _append_fact_history(draft, "追问回答修订", "待确认", answer)
    else:
        # Previously confirmed draft: keep it, create a new draft for the changed answer.
        draft = _new_fact(
            state,
            category="个人贡献",
            text=answer,
            origin="贡献追问回答",
            source_resume=None,
            source_version=None,
            line=None,
            quote=f"来自 {job['name']} 贡献追问回答 · 尚未确认",
            action="追问回答草稿",
        )
        question["draft_fact_id"] = draft["id"]
    return (
        True,
        f"回答已保存为待确认事实草稿 {draft['code']}（第 {draft['version']} 版）。"
        "它尚未确认、也未为本岗选用，不会进入报告或提案依据；请到经历事实核对确认后再重新分析。",
    )


def skip_question(state, job_id, question_id):
    job = job_by_id(state, job_id)
    if not job:
        return False, "岗位不存在。"
    questions = state.setdefault("questions", {}).setdefault(job_id, [])
    question = _find(questions, question_id)
    if not question:
        return False, "追问不存在。"
    if question["status"] == "skipped":
        return False, "该题已跳过；跳过不视为否认，可稍后重新回答。"
    question["status"] = "skipped"
    question["skipped_at"] = DEMO_NOW
    draft = fact_by_id(state, question.get("draft_fact_id")) if question.get("draft_fact_id") else None
    note = (
        f"已有草稿 {draft['code']} 保留为待确认，未确认前不作为依据。"
        if draft and draft["status"] == "pending"
        else "该项保持信息不足；可随时重新回答。"
    )
    return True, f"已跳过本题；跳过不视为否认，也不妨碍处理其他有依据提案。{note}"


def reopen_question(state, job_id, question_id):
    questions = state.setdefault("questions", {}).setdefault(job_id, [])
    question = _find(questions, question_id)
    if not question:
        return False, "追问不存在。"
    question["status"] = "open"
    return True, "已重新打开本题，可修改回答或再次跳过。"


def _proposal_by_id(progress, proposal_id):
    return _find(progress.get("proposals", []), proposal_id)


def proposal_block_reason(state, job_id, proposal):
    progress = progress_by_job(state, job_id)
    for fact_id in proposal.get("fact_refs") or []:
        fact = fact_by_id(state, fact_id)
        if not fact:
            return f"引用事实 {fact_id.upper()} 已不存在，提案需复核。"
        if fact["status"] != "confirmed":
            return (
                f"引用事实 {fact['code']} 当前为待确认（第 {fact['version']} 版），"
                "未确认前不能接受该提案。"
            )
        if job_id not in fact.get("selected_for", []):
            return f"引用事实 {fact['code']} 尚未为本岗显式选用，不能作为本岗依据。"
    dep_id = proposal.get("depends_on")
    if dep_id:
        dep = _proposal_by_id(progress, dep_id) if progress else None
        if not dep or dep["status"] != "accepted":
            return "依赖的新增提案尚未接受；请先处理新增提案，再决定此排序提案。"
    if proposal.get("type") == "排序" and progress:
        if not any(line.strip().startswith("技能") for line in progress.get("lines", [])):
            return "当前正文没有技能摘要行，无法执行该排序提案。"
    return ""


_EDIT_DENY_WORDS = (
    "python",
    "java",
    "excel",
    "tableau",
    "power bi",
    "自动化",
    "提升",
    "转化率",
    "转化",
    "节省",
    "效率",
    "增长",
    "%",
    "％",
)


def edit_text_issue(state, proposal, text):
    text = (text or "").strip()
    if not text:
        return "编辑后的内容不能为空。"
    if len(text) > 120:
        return "编辑后的内容过长（最多 120 字），请保持为单句可核对事实。"
    facts = [fact_by_id(state, fid) for fid in proposal.get("fact_refs") or []]
    facts = [fact for fact in facts if fact]
    if not facts:
        return "该提案没有已确认事实依据，不能接受含事实主张的编辑。"
    supported = " ".join(
        fact["text"] + " " + " ".join(fact.get("phrases", [])) for fact in facts
    )
    supported_lower = supported.lower()
    for word in _EDIT_DENY_WORDS:
        if word in text.lower() and word not in supported_lower:
            return (
                f"编辑后的内容包含引用事实不支持的表述“{word}”，"
                "不能作为已确认事实接受。请只写已确认事实支持的内容。"
            )
    for number in re.findall(r"\d+(?:\.\d+)?", text):
        if number not in supported:
            return (
                f"编辑后的内容包含引用事实中没有的数字“{number}”，"
                "不能作为已确认事实接受。系统不会补写收益或数量。"
            )
    for token in re.findall(
        r"[零一二两三四五六七八九十百]+(?=天|次|人|倍|项|个|小时|分钟|%)", text
    ):
        if token not in supported:
            return (
                f"编辑后的内容包含引用事实中没有的数量“{token}…”，"
                "不能作为已确认事实接受。"
            )
    return ""


def _progress_snapshot(progress):
    return {
        "lines": deepcopy(progress.get("lines", [])),
        "skills_position": progress.get("skills_position", "end"),
        "proposals": {
            p["id"]: {
                "status": p["status"],
                "edited_text": p.get("edited_text", ""),
                "decision": p.get("decision", ""),
                "decided_at": p.get("decided_at", ""),
                "status_note": p.get("status_note", ""),
            }
            for p in progress.get("proposals", [])
        },
    }


def _apply_proposal_effect(progress, proposal, text):
    lines = progress["lines"]
    ptype = proposal.get("type")
    if ptype == "删除":
        target = (proposal.get("original") or "").strip()
        if not target:
            return
        progress["lines"] = [
            line
            for line in lines
            if line.strip() != target and not (target in line and target != "（当前正文没有技能区）")
        ]
        return
    if ptype == "排序":
        skill_idx = next(
            (i for i, line in enumerate(lines) if line.strip().startswith("技能")), None
        )
        if skill_idx is None:
            return
        skill_line = lines.pop(skill_idx)
        edu_idx = next(
            (
                i
                for i, line in enumerate(progress["lines"])
                if ("大学" in line or "教育" in line or "学校" in line)
            ),
            None,
        )
        insert_at = edu_idx + 1 if edu_idx is not None else len(progress["lines"])
        progress["lines"].insert(insert_at, skill_line)
        progress["skills_position"] = "after_education"
        return
    if ptype == "改写":
        old = (proposal.get("original") or "").strip()
        idx = next(
            (i for i, line in enumerate(lines) if old and old in line), None
        )
        if idx is not None:
            lines[idx] = text.strip()
        else:
            lines.append(text.strip())
        return
    clean = (text or "").strip()
    if not clean:
        return
    if any(line.strip() == clean for line in lines):
        return
    edu_idx = next(
        (
            i
            for i, line in enumerate(lines)
            if ("大学" in line or "教育" in line or "学校" in line)
        ),
        None,
    )
    insert_at = edu_idx + 1 if edu_idx is not None else len(lines)
    lines.insert(insert_at, clean)
    progress["skills_position"] = "after_education"


def _invalidate_on_content_change(progress):
    approval = progress.get("approval")
    if approval and approval.get("status") == "valid":
        if approval.get("lines") != progress.get("lines"):
            _invalidate_approval(
                progress,
                "正文或顺序已变更，旧审批失效；请重新终审后才能导出当前版。",
            )


def _recheck_dependencies(state, job_id, progress):
    by_id = {p["id"]: p for p in progress.get("proposals", [])}
    for proposal in progress.get("proposals", []):
        if proposal["status"] != "accepted":
            continue
        dep_id = proposal.get("depends_on")
        if dep_id:
            dep = by_id.get(dep_id)
            if not dep or dep["status"] != "accepted":
                proposal["status"] = "needs_review"
                proposal["status_note"] = (
                    "依赖的新增提案已回退或被拒绝，需按当前正文重新核对后再决定。"
                )
                continue
        for fact_id in proposal.get("fact_refs") or []:
            fact = fact_by_id(state, fact_id)
            if (
                not fact
                or fact["status"] != "confirmed"
                or job_id not in fact.get("selected_for", [])
            ):
                proposal["status"] = "needs_review"
                proposal["status_note"] = (
                    "引用事实已变更或未为本岗选用，需按当前正文重新核对。"
                )
                break


def apply_proposal(state, job_id, proposal_id, action, edited_text=""):
    progress = ensure_progress(state, job_id)
    if not progress:
        return False, "岗位不存在。"
    proposal = _proposal_by_id(progress, proposal_id)
    if not proposal:
        return False, "提案不存在。"
    if action not in ("accept", "reject", "edit_accept"):
        return False, "未知提案操作。"
    if proposal["status"] in ("accepted", "rejected"):
        return (
            False,
            "该提案已经处理；如需更改，请先撤销上一步或返回最近保存状态。",
        )
    if action in ("accept", "edit_accept"):
        block = proposal_block_reason(state, job_id, proposal)
        if block:
            return False, block
        if action == "edit_accept":
            if proposal.get("type") not in ("新增", "改写"):
                return (
                    False,
                    "只有新增或改写提案支持编辑后接受；删除与排序请直接接受或拒绝。",
                )
            issue = edit_text_issue(state, proposal, edited_text)
            if issue:
                return False, issue
    progress["undo_stack"].append(
        {
            "proposal_id": proposal_id,
            "title": proposal["title"],
            "action": action,
            "at": DEMO_NOW,
            "before": _progress_snapshot(progress),
        }
    )
    if action == "reject":
        if proposal.get("type") == "排序" and proposal.get("depends_on"):
            pass
        proposal["status"] = "rejected"
        proposal["decision"] = "reject"
        proposal["decided_at"] = DEMO_NOW
        proposal["status_note"] = "已拒绝：保持本次操作前的正文与顺序。"
        message = f"已拒绝「{proposal['title']}」，正文与顺序保持本次操作前状态。"
    else:
        if action == "edit_accept":
            text = edited_text.strip()
            proposal["edited_text"] = text
            decision = "edit_accept"
        else:
            text = proposal.get("edited_text") or proposal.get("proposed", "")
            decision = "accept"
        _apply_proposal_effect(progress, proposal, text)
        proposal["status"] = "accepted"
        proposal["decision"] = decision
        proposal["decided_at"] = DEMO_NOW
        proposal["status_note"] = (
            "已按编辑后的内容接受，并已重新核对引用事实。"
            if decision == "edit_accept"
            else "已接受并写入当前正文（尚未保存）。"
        )
        message = (
            f"已按编辑后的内容接受「{proposal['title']}」并写入当前正文。"
            if decision == "edit_accept"
            else f"已接受「{proposal['title']}」并写入当前正文（尚未保存）。"
        )
    _recheck_dependencies(state, job_id, progress)
    _invalidate_on_content_change(progress)
    progress["dirty"] = progress.get("lines") != progress.get("saved_lines")
    return True, message


def undo_last(state, job_id):
    progress = ensure_progress(state, job_id)
    if not progress:
        return False, "岗位不存在。"
    if not progress.get("undo_stack"):
        return False, "没有可以撤销的操作。"
    entry = progress["undo_stack"].pop()
    before = entry["before"]
    progress["lines"] = deepcopy(before["lines"])
    progress["skills_position"] = before.get("skills_position", "end")
    for proposal in progress.get("proposals", []):
        state_before = before.get("proposals", {}).get(proposal["id"])
        if state_before:
            proposal.update(state_before)
    _recheck_dependencies(state, job_id, progress)
    _invalidate_on_content_change(progress)
    progress["dirty"] = progress.get("lines") != progress.get("saved_lines")
    return (
        True,
        f"已撤销上一步：{entry['title']}。仅恢复该操作前的正文、顺序与决定，不覆盖其他有效修改。",
    )


def save_workspace(state, job_id):
    progress = ensure_progress(state, job_id)
    if not progress:
        return False, "岗位不存在。"
    changed = progress.get("lines") != progress.get("saved_lines")
    if not changed:
        progress["dirty"] = False
        return False, "当前正文没有未保存的更改。"
    progress["saved_version"] = progress.get("saved_version", 1) + 1
    progress["saved_lines"] = deepcopy(progress["lines"])
    progress["saved_at"] = DEMO_NOW
    progress["saved_skills_position"] = progress.get("skills_position", "end")
    progress["saved_snapshot"] = {
        "lines": deepcopy(progress["lines"]),
        "proposal_statuses": {
            p["id"]: p["status"] for p in progress.get("proposals", [])
        },
        "proposal_edited": {
            p["id"]: p.get("edited_text", "") for p in progress.get("proposals", [])
        },
        "skills_position": progress.get("skills_position", "end"),
    }
    progress["dirty"] = False
    progress["undo_stack"] = []
    if progress.get("status") == "draft":
        progress["status"] = "pending_review"
    progress.setdefault("version_history", []).append(
        {
            "label": f"v{progress['saved_version']}",
            "status": progress["status"],
            "saved_at": DEMO_NOW,
            "note": "保存草稿；尚未终审",
        }
    )
    _touch_retention(state, "version", job_id, note="主动编辑保存后重算 90 天")
    job = job_by_id(state, job_id)
    if job and job_id in state.get("match", {}):
        state["match"][job_id]["binding"] = _binding_for(
            state, job_id, job["jd_versions"][0]["number"]
        )
    return (
        True,
        f"已保存为第 {progress['saved_version']} 版草稿（演示）。未终审前不能导出；"
        "90 天计时已按主动编辑重算。",
    )


def discard_workspace(state, job_id):
    progress = ensure_progress(state, job_id)
    if not progress:
        return False, "岗位不存在。"
    snapshot = progress.get("saved_snapshot") or {}
    progress["lines"] = deepcopy(snapshot.get("lines", progress.get("saved_lines", [])))
    for proposal in progress.get("proposals", []):
        status = snapshot.get("proposal_statuses", {}).get(proposal["id"])
        if status:
            proposal["status"] = status
        proposal["edited_text"] = snapshot.get("proposal_edited", {}).get(
            proposal["id"], ""
        )
        proposal["decision"] = ""
        proposal["decided_at"] = ""
        proposal["status_note"] = ""
    progress["skills_position"] = snapshot.get(
        "skills_position", progress.get("saved_skills_position", "end")
    )
    progress["lines"] = deepcopy(progress.get("saved_lines", []))
    progress["undo_stack"] = []
    progress["dirty"] = False
    return True, "已返回最近保存状态：未保存的正文、顺序与提案决定已撤销。"


def job_conflicts(state, job_id):
    job = job_by_id(state, job_id)
    if not job:
        return []
    result = evaluate_job(state, job)
    return [check for check in result["checks"] if check["state"] == "不符合"]


def _content_hash(lines, jd_version, fact_refs):
    payload = (
        "\n".join(lines)
        + f"|jd{jd_version}|"
        + ",".join(f"{ref['id']}v{ref['version']}" for ref in sorted(fact_refs, key=lambda r: r["id"]))
    )
    return hashlib.md5(payload.encode("utf-8")).hexdigest()[:8].upper()


def sync_approval(state, job_id):
    progress = progress_by_job(state, job_id)
    job = job_by_id(state, job_id)
    if not progress or not job:
        return
    approval = progress.get("approval")
    if not approval or approval.get("status") != "valid":
        if progress.get("status") == "approved":
            progress["status"] = "needs_review"
        return
    latest_jd = job["jd_versions"][0]["number"]
    fact_refs = current_fact_refs(state, job_id)
    reason = ""
    if progress.get("lines") != approval.get("lines"):
        reason = "正文或顺序已变更，旧审批不能继续用于当前版；请重新核对并终审。"
    elif approval.get("jd_version") != latest_jd:
        reason = (
            f"关联 JD 已更新至第 {latest_jd} 版；旧审批绑定第 {approval.get('jd_version')} 版，"
            "不能继续导出当前版。"
        )
    elif sorted(
        (ref["id"], ref["version"]) for ref in fact_refs
    ) != sorted(
        (ref["id"], ref["version"]) for ref in approval.get("fact_versions", [])
    ):
        reason = "引用事实的版本、确认状态或选用发生变化，旧审批不能继续导出当前版。"
    if reason:
        _invalidate_approval(progress, reason)


def review_blockers(state, job_id):
    if not job_by_id(state, job_id):
        return []
    progress = ensure_progress(state, job_id)
    blockers = []
    match = state.get("match", {}).get(job_id)
    if not match or match.get("status") != "complete":
        detail = ""
        if match:
            detail = (
                match.get("stale_reason")
                if match.get("status") == "stale"
                else match.get("last_error")
            )
        blockers.append(
            {
                "title": "匹配报告尚未完成或已失效",
                "detail": detail or "请先对当前 JD 版本运行匹配分析。",
                "url_kind": "match",
            }
        )
    if progress.get("dirty"):
        blockers.append(
            {
                "title": "工作台有未保存更改",
                "detail": "请先保存草稿或返回最近保存状态，再进入终审。",
                "url_kind": "workspace",
            }
        )
    pending = [
        p for p in progress.get("proposals", []) if p["status"] in ("pending", "needs_review")
    ]
    if pending:
        titles = "、".join(f"「{p['title']}」" for p in pending[:3])
        more = "" if len(pending) <= 3 else f" 等 {len(pending)} 条"
        detail = f"{titles}{more}。全部提案须接受、编辑后接受或拒绝。"
        review_notes = [p.get("status_note") for p in pending if p.get("status_note")]
        if review_notes:
            detail += " " + review_notes[0]
        blockers.append(
            {
                "title": f"仍有 {len(pending)} 条提案未处理",
                "detail": detail,
                "url_kind": "workspace",
            }
        )
    seen_facts = set()
    for proposal in progress.get("proposals", []):
        if proposal["status"] not in ("accepted", "pending", "needs_review"):
            continue
        for fact_id in proposal.get("fact_refs") or []:
            fact = fact_by_id(state, fact_id)
            if (
                not fact
                or fact["status"] != "confirmed"
                or job_id not in fact.get("selected_for", [])
            ):
                key = (proposal["id"], fact_id)
                if key in seen_facts:
                    continue
                seen_facts.add(key)
                code = fact["code"] if fact else fact_id.upper()
                blockers.append(
                    {
                        "title": f"提案「{proposal['title']}」的事实依据待核对",
                        "detail": f"引用事实 {code} 未确认或未为本岗显式选用，不能作为已确认依据。",
                        "url_kind": "fact",
                        "fact_id": fact_id,
                    }
                )
    return blockers


def approve_version(state, job_id, acknowledged):
    if not job_by_id(state, job_id):
        return False, "岗位不存在。"
    progress = ensure_progress(state, job_id)
    sync_approval(state, job_id)
    blockers = review_blockers(state, job_id)
    if blockers:
        return (
            False,
            "尚不能终审：" + "；".join(item["title"] for item in blockers) + "。",
        )
    conflicts = job_conflicts(state, job_id)
    if conflicts and not acknowledged:
        return (
            False,
            "请先勾选确认已知岗位硬条件冲突，再确认终审；岗位冲突不会被伪装成匹配。",
        )
    job = job_by_id(state, job_id)
    history = progress.setdefault("approval_history", [])
    sequence = len(history) + 1
    approval_id = f"AP-{job_id.upper()}-{sequence:03d}"
    fact_refs = current_fact_refs(state, job_id)
    jd_version = job["jd_versions"][0]["number"]
    approval = {
        "id": approval_id,
        "status": "valid",
        "approved_at": DEMO_NOW,
        "resume_version": progress["saved_version"],
        "jd_version": jd_version,
        "fact_versions": [
            {
                "id": ref["id"],
                "code": ref["code"],
                "version": ref["version"],
                "text": ref["text"],
            }
            for ref in fact_refs
        ],
        "lines": deepcopy(progress["saved_lines"]),
        "acknowledged_conflict": bool(conflicts) and bool(acknowledged),
        "conflicts": [c["label"] for c in conflicts],
        "content_hash": _content_hash(progress["saved_lines"], jd_version, fact_refs),
        "invalid_reason": "",
        "invalidated_at": "",
    }
    progress["approval"] = approval
    progress["status"] = "approved"
    history.append(deepcopy(approval))
    progress["version_history"].append(
        {
            "label": f"v{approval['resume_version']}",
            "status": "approved",
            "saved_at": DEMO_NOW,
            "note": f"终审通过 {approval_id}",
        }
    )
    return (
        True,
        f"已终审：审批 {approval_id} 绑定正文第 {approval['resume_version']} 版、"
        f"JD 第 {jd_version} 版与 {len(fact_refs)} 项引用事实。仅当前有效版本可导出同版 PDF。",
    )


def invalidate_demo(state, job_id):
    progress = ensure_progress(state, job_id)
    if not progress:
        return False, "岗位不存在。"
    sync_approval(state, job_id)
    approval = progress.get("approval")
    if not approval or approval.get("status") != "valid":
        return False, "当前没有有效审批可失效。"
    _invalidate_approval(
        progress,
        "演示：引用事实版本变化，旧审批已失效，不能继续导出当前版。",
    )
    return True, "已模拟依赖变更：旧审批失效，当前版进入需复核；重新终审前不能导出。"


def export_allowed(state, job_id):
    job = job_by_id(state, job_id)
    progress = progress_by_job(state, job_id)
    if not job or not progress:
        return False, "岗位或按岗版本不存在。"
    sync_approval(state, job_id)
    approval = progress.get("approval")
    if not approval or approval.get("status") != "valid":
        return False, "当前版本没有有效终审审批，不能导出；请先完成终审。"
    if progress.get("status") != "approved":
        return False, "当前版本尚未处于已确认状态，不能导出。"
    if progress.get("dirty"):
        return False, "存在未保存更改，不能导出。"
    if approval.get("lines") != progress.get("saved_lines"):
        return False, "正文与审批绑定版本不一致，不能导出。"
    return True, approval


def _parse_jd_lines(text):
    parsed = []
    for index, line in enumerate(text.splitlines(), 1):
        cleaned = re.sub(r"^\s*\d+[.、)]\s*", "", line).strip()
        if len(cleaned) < 8 or cleaned.endswith("：") or "：" in cleaned[:8]:
            continue
        kind = "加分项" if any(word in cleaned for word in ("优先", "加分")) else "明确要求"
        parsed.append(
            {
                "id": f"custom_{index}",
                "kind": kind,
                "original_kind": kind,
                "label": cleaned[:34],
                "quote": cleaned,
            }
        )
    if not parsed:
        first_line = text.splitlines()[0]
        parsed = [
            {
                "id": "custom_1",
                "kind": "明确要求",
                "original_kind": "明确要求",
                "label": first_line[:34],
                "quote": first_line,
            }
        ]
    return parsed


def update_job_version(state, job_id, text):
    job = job_by_id(state, job_id)
    if not job:
        return False, "岗位不存在。"
    text = (text or "").strip()
    if not text:
        return False, "JD 原文不能为空。"
    latest = job["jd_versions"][0]["number"]
    if text == job["jd_versions"][0]["text"]:
        return False, "新原文与当前版本相同，不会产生新版本。"
    number = latest + 1
    parsed = _parse_jd_lines(text)
    job["jd_versions"].insert(
        0, {"number": number, "created_at": DEMO_NOW, "text": text}
    )
    job["parsed"] = parsed
    job["parsed_by_version"][str(number)] = deepcopy(parsed)
    job["fetched_at"] = DEMO_NOW
    if job.get("source_type") != "用户手贴 JD":
        job["verified_at"] = DEMO_NOW
    _invalidate_job(
        state,
        job_id,
        f"关联 JD 已更新至第 {number} 版；旧报告绑定第 {latest} 版，旧审批失效，需重新分析并终审。",
    )
    progress = progress_by_job(state, job_id)
    if progress:
        for proposal in progress.get("proposals", []):
            if proposal["status"] in ("pending", "accepted"):
                proposal["status"] = "needs_review"
                proposal["status_note"] = (
                    f"关联 JD 已更新至第 {number} 版，需按新 JD 重新核对；先前正文保留。"
                )
    return (
        True,
        f"已保存 JD 第 {number} 版；旧报告与旧审批失效，相关提案已标为需复核。",
    )


def answer_invalidation(state, fact_id):
    """Return a compact list of labels for facts used by questions."""
    labels = []
    for job_id, questions in state.get("questions", {}).items():
        for question in questions:
            if question.get("draft_fact_id") == fact_id:
                job = job_by_id(state, job_id)
                labels.append(job["name"] if job else job_id)
    return labels


def todo_items(state):
    from django.urls import reverse

    items = []
    for item in state.get("retention", []):
        if item.get("status") == "due" and item.get("days_left") is not None and item["days_left"] <= 7:
            if item["days_left"] <= 1:
                title = f"到期前 1 天：{item['name']} 即将删除"
                description = "今天仍需续留；不续留将到期删除在线副本，原审批失效。"
            else:
                title = f"到期前 7 天：{item['name']} 即将到期"
                description = "仅主动编辑、明确复用或续留才重算 90 天；查看不重置。"
            items.append(
                {
                    "kind": "retention",
                    "title": title,
                    "description": description,
                    "action": "查看并续留",
                    "url": reverse("demo_retention"),
                    "status": "提醒",
                    "status_tone": "warning",
                }
            )
    for job_id, progress in state.get("progress", {}).items():
        job = job_by_id(state, job_id)
        if not job:
            continue
        pending = [
            p
            for p in progress.get("proposals", [])
            if p["status"] in ("pending", "needs_review")
        ]
        if pending:
            items.append(
                {
                    "kind": "proposal",
                    "title": f"{job['name']} 有 {len(pending)} 条提案待处理",
                    "description": "逐条接受、编辑后接受或拒绝；建议不会自动写入正文。",
                    "action": "去改写审核",
                    "url": reverse("demo_workspace", kwargs={"job_id": job_id}),
                    "status": "待处理",
                    "status_tone": "warning",
                }
            )
    for job_id, match in state.get("match", {}).items():
        job = job_by_id(state, job_id)
        if not job:
            continue
        if match.get("status") == "stale":
            items.append(
                {
                    "kind": "match",
                    "title": f"{job['name']} 的匹配报告已失效",
                    "description": match.get("stale_reason") or "依赖已变化，请重新分析。",
                    "action": "重新分析",
                    "url": reverse("demo_match", kwargs={"job_id": job_id}),
                    "status": "需重跑",
                    "status_tone": "warning",
                }
            )
    for fact in state.get("facts", []):
        if fact["status"] == "pending":
            items.append(
                {
                    "kind": "fact",
                    "title": f"核对待确认事实 {fact['code']}",
                    "description": fact["text"][:60],
                    "action": "去核对",
                    "url": reverse("demo_fact", kwargs={"fact_id": fact["id"]}),
                    "status": "待确认",
                    "status_tone": "warning",
                }
            )
    for job_id, progress in state.get("progress", {}).items():
        job = job_by_id(state, job_id)
        if not job:
            continue
        if progress.get("status") == "needs_review":
            items.append(
                {
                    "kind": "review",
                    "title": f"{progress.get('resume_title', job['name'])} 需复核",
                    "description": "处理未完成提案或重新核对依赖后，再次终审。",
                    "action": "去终审",
                    "url": reverse("demo_review", kwargs={"job_id": job_id}),
                    "status": "需复核",
                    "status_tone": "danger",
                }
            )
    order = {"retention": 0, "proposal": 1, "match": 2, "review": 3, "fact": 4}
    items.sort(key=lambda item: (order.get(item["kind"], 9), item["title"]))
    return items


def renew_retention(state, retention_id):
    item = retention_by_id(state, retention_id)
    if not item:
        return False, "留存记录不存在。"
    if item.get("status") == "deleted":
        return False, "该记录已删除，不能续留。"
    item["last_active"] = DEMO_NOW
    item["expires"] = _date_plus(90)
    item["days_left"] = 90
    item["status"] = "active"
    item["timer_note"] = "用户主动续留后重算 90 天；查看不重置"
    item["reminders"] = [
        {"day": 7, "status": "pending", "label": "到期前 7 天提醒"},
        {"day": 1, "status": "pending", "label": "到期前 1 天再次提醒"},
    ]
    return True, f"已续留「{item['name']}」：留存计时重算 90 天，到期前 7 天与 1 天提醒重新安排。"
