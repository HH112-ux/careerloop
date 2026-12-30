from copy import deepcopy


DEMO_NOW = "2026-12-30 09:30"
DEMO_TODAY = "2026-12-30"

RESUME_V1 = """林舟
东澜大学 · 信息管理与信息系统（本科在读）
校园经历
使用 SQL 完成校园社团活动数据统计。
参与社团活动，表现积极。
可实习时间：每周最多三天"""

RESUME_V2 = RESUME_V1

A_JD_TEXT = """数据分析实习生｜星河科技（虚构）

岗位要求
1. 每周至少到岗四天。
2. 熟练使用 SQL，能够完成数据统计与基础分析。
3. 能独立核对数据记录，并向负责人解释统计口径。

加分项
4. 了解 Python 者优先。

你将参与
5. 校园活动数据整理与分析。"""

B_JD_TEXT = """运营分析（全职）｜远帆公司（虚构）

岗位职责
1. 熟练使用 SQL 整理运营数据。
2. 协助输出每周运营复盘。
3. 与业务负责人核对指标口径并解释变化原因。

任职要求
4. 本科在读或以上，信息管理、统计、商科相关专业优先。
5. 每周到岗五天。"""

C_JD_V1 = """数据助理实习生｜云杉实验室（虚构）

1. 每周可到岗三天。
2. 使用 SQL 完成数据整理。
3. 细致核对数据记录。
4. 优先远程办公。"""

C_JD_V2 = """数据助理实习生｜云杉实验室（虚构）

1. 每周可到岗三天。
2. 使用 SQL 完成数据整理。
3. 独立核对重复记录，并向负责人解释统计口径。
4. 优先远程办公。"""

D_JD_TEXT = """商业数据实习生｜青禾数据（虚构）

1. 负责整理业务数据，熟练使用 Excel。
2. 能配合团队完成周报分析。
3. 工作地点：上海，现场办公。

每周到岗时间未在原文中披露。"""


def _base_parsed_a():
    return [
        {
            "id": "req_sql",
            "kind": "明确要求",
            "original_kind": "明确要求",
            "label": "SQL 数据统计与基础分析",
            "quote": "熟练使用 SQL，能够完成数据统计与基础分析。",
        },
        {
            "id": "req_days",
            "kind": "明确要求",
            "original_kind": "明确要求",
            "label": "每周至少到岗四天",
            "quote": "每周至少到岗四天。",
        },
        {
            "id": "req_verify",
            "kind": "明确要求",
            "original_kind": "明确要求",
            "label": "独立核对数据并向负责人解释口径",
            "quote": "能独立核对数据记录，并向负责人解释统计口径。",
        },
        {
            "id": "bonus_python",
            "kind": "加分项",
            "original_kind": "加分项",
            "label": "Python（加分项）",
            "quote": "了解 Python 者优先。",
        },
        {
            "id": "infer_report",
            "kind": "系统推断",
            "original_kind": "系统推断",
            "label": "校园活动数据整理与分析",
            "quote": "校园活动数据整理与分析。",
        },
    ]


def _base_parsed_b():
    return [
        {
            "id": "b_sql",
            "kind": "明确要求",
            "original_kind": "明确要求",
            "label": "熟练使用 SQL 整理运营数据",
            "quote": "熟练使用 SQL 整理运营数据。",
        },
        {
            "id": "b_review",
            "kind": "明确要求",
            "original_kind": "明确要求",
            "label": "输出每周运营复盘",
            "quote": "协助输出每周运营复盘。",
        },
        {
            "id": "b_comm",
            "kind": "明确要求",
            "original_kind": "明确要求",
            "label": "与负责人核对指标口径并解释变化",
            "quote": "与业务负责人核对指标口径并解释变化原因。",
        },
        {
            "id": "b_major",
            "kind": "加分项",
            "original_kind": "加分项",
            "label": "信息管理、统计或商科相关专业",
            "quote": "本科在读或以上，信息管理、统计、商科相关专业优先。",
        },
        {
            "id": "b_days",
            "kind": "明确要求",
            "original_kind": "明确要求",
            "label": "每周到岗五天",
            "quote": "每周到岗五天。",
        },
        {
            "id": "b_infer",
            "kind": "系统推断",
            "original_kind": "系统推断",
            "label": "运营周报需要数据核对与说明能力",
            "quote": "协助输出每周运营复盘。",
        },
    ]


def _base_parsed_c(check_quote="细致核对数据记录。", check_label="细致核对数据记录"):
    return [
        {
            "id": "c_days",
            "kind": "明确要求",
            "original_kind": "明确要求",
            "label": "每周可到岗三天",
            "quote": "每周可到岗三天。",
        },
        {
            "id": "c_sql",
            "kind": "明确要求",
            "original_kind": "明确要求",
            "label": "使用 SQL 完成数据整理",
            "quote": "使用 SQL 完成数据整理。",
        },
        {
            "id": "c_check",
            "kind": "明确要求",
            "original_kind": "明确要求",
            "label": check_label,
            "quote": check_quote,
        },
        {
            "id": "c_remote",
            "kind": "加分项",
            "original_kind": "加分项",
            "label": "优先远程办公",
            "quote": "优先远程办公。",
        },
        {
            "id": "c_infer",
            "kind": "系统推断",
            "original_kind": "系统推断",
            "label": "重复数据核对需要耐心与稳定沟通",
            "quote": "独立核对重复记录，并向负责人解释统计口径。",
        },
    ]


def _base_parsed_d():
    return [
        {
            "id": "d_excel",
            "kind": "明确要求",
            "original_kind": "明确要求",
            "label": "熟练使用 Excel",
            "quote": "负责整理业务数据，熟练使用 Excel。",
        },
        {
            "id": "d_report",
            "kind": "明确要求",
            "original_kind": "明确要求",
            "label": "配合团队完成周报分析",
            "quote": "能配合团队完成周报分析。",
        },
        {
            "id": "d_city",
            "kind": "明确要求",
            "original_kind": "明确要求",
            "label": "上海现场办公",
            "quote": "工作地点：上海，现场办公。",
        },
        {
            "id": "d_infer",
            "kind": "系统推断",
            "original_kind": "系统推断",
            "label": "基础数据整理与协作沟通",
            "quote": "负责整理业务数据，熟练使用 Excel。",
        },
    ]


def default_state():
    resume_lines = RESUME_V1.splitlines()
    b_lines = [
        "林舟",
        "东澜大学 · 信息管理与信息系统（本科在读）",
        "技能：SQL",
        "校园经历",
        "使用 SQL 完成校园社团活动数据统计。",
    ]
    c_lines = [
        "林舟",
        "东澜大学 · 信息管理与信息系统（本科在读）",
        "技能：SQL",
        "校园经历",
        "使用 SQL 完成校园社团活动数据统计。",
        "可实习时间：每周最多三天",
    ]
    state = {
        "version": 1,
        "account_deleted": False,
        "account": {
            "name": "林舟",
            "username": "linzhou_demo",
            "email": "linzhou@example.invalid",
            "headline": "信息管理与信息系统 · 本科在读，寻找数据分析 / 运营分析实习",
            "model": {
                "base_url": "http://127.0.0.1:11434/v1",
                "model": "careerloop-demo-local",
                "enabled": True,
                "test_status": "success",
                "tested_at": "2026-12-30 09:03",
                "test_message": "演示连接成功：接收方与模型字段校验通过。",
            },
        },
        "resumes": [
            {
                "id": "r1",
                "title": "林舟 · 数据分析实习简历",
                "original_name": "林舟_简历初稿_演示.pdf",
                "source_type": "PDF 示例原稿（虚构）",
                "uploaded": "2026-12-27 14:20",
                "updated": "2026-12-30 09:10",
                "current_version": 2,
                "status": "解析完成",
                "deleted": False,
                "versions": [
                    {
                        "number": 1,
                        "created_at": "2026-12-27 14:20",
                        "action": "导入原稿",
                        "text": RESUME_V1,
                    },
                    {
                        "number": 2,
                        "created_at": "2026-12-30 09:10",
                        "action": "用户修正",
                        "text": RESUME_V2,
                    },
                ],
            }
        ],
        "facts": [
            {
                "id": "f0",
                "code": "F0",
                "category": "教育",
                "text": "东澜大学信息管理与信息系统专业，本科在读。",
                "status": "pending",
                "version": 1,
                "origin": "本地提取",
                "source_resume": "r1",
                "source_version": 1,
                "line": 2,
                "quote": "东澜大学 · 信息管理与信息系统（本科在读）",
                "confirmed_at": None,
                "selected_for": [],
                "phrases": ["东澜大学 · 信息管理与信息系统（本科在读）"],
                "history": [
                    {
                        "number": 1,
                        "action": "初稿",
                        "text": "东澜大学信息管理与信息系统专业，本科在读。",
                        "created_at": "2026-12-27 14:22",
                        "status": "待确认",
                    }
                ],
            },
            {
                "id": "f1",
                "code": "F1",
                "category": "技能",
                "text": "会使用 SQL，能完成基础数据统计。",
                "status": "confirmed",
                "version": 2,
                "origin": "用户修正",
                "source_resume": "r1",
                "source_version": 1,
                "line": 4,
                "quote": "使用 SQL 完成校园社团活动数据统计。",
                "confirmed_at": "2026-12-27 14:35",
                "selected_for": ["a", "b", "c"],
                "phrases": [
                    "使用 SQL 完成校园社团活动数据统计。",
                    "使用 SQL 完成校园社团活动数据统计",
                    "技能：SQL",
                ],
                "history": [
                    {
                        "number": 2,
                        "action": "逐项确认",
                        "text": "会使用 SQL，能完成基础数据统计。",
                        "created_at": "2026-12-27 14:35",
                        "status": "已确认",
                    },
                    {
                        "number": 1,
                        "action": "用户修正",
                        "text": "会使用 SQL，能完成基础数据统计。",
                        "created_at": "2026-12-27 14:31",
                        "status": "待确认",
                    },
                ],
            },
            {
                "id": "f2",
                "code": "F2",
                "category": "个人贡献",
                "text": "独立核对重复报名记录，并向负责人解释口径。",
                "status": "pending",
                "version": 1,
                "origin": "贡献追问回答",
                "source_resume": "r1",
                "source_version": 2,
                "line": None,
                "quote": "来自 A 岗贡献追问回答 · 尚未确认",
                "confirmed_at": None,
                "selected_for": [],
                "phrases": [
                    "独立核对重复报名记录，并向负责人解释口径。",
                    "独立核对重复报名记录，并向负责人解释口径",
                ],
                "history": [
                    {
                        "number": 1,
                        "action": "追问回答草稿",
                        "text": "独立核对重复报名记录，并向负责人解释口径。",
                        "created_at": "2026-12-29 15:20",
                        "status": "待确认",
                    }
                ],
            },
            {
                "id": "f3",
                "code": "F3",
                "category": "其他经历",
                "text": "每周最多可实习三天。",
                "status": "confirmed",
                "version": 1,
                "origin": "用户补充",
                "source_resume": "r1",
                "source_version": 1,
                "line": 6,
                "quote": "可实习时间：每周最多三天",
                "confirmed_at": "2026-12-28 09:20",
                "selected_for": ["a", "c"],
                "phrases": [
                    "可实习时间：每周最多三天",
                    "可实习时间：每周最多三天。",
                ],
                "history": [
                    {
                        "number": 1,
                        "action": "逐项确认",
                        "text": "每周最多可实习三天。",
                        "created_at": "2026-12-28 09:20",
                        "status": "已确认",
                    }
                ],
            },
            {
                "id": "f4",
                "code": "F4",
                "category": "其他经历",
                "text": "参与社团活动，表现积极。",
                "status": "pending",
                "version": 1,
                "origin": "本地提取",
                "source_resume": "r1",
                "source_version": 1,
                "line": 5,
                "quote": "参与社团活动，表现积极。",
                "confirmed_at": None,
                "selected_for": [],
                "phrases": ["参与社团活动，表现积极。"],
                "history": [
                    {
                        "number": 1,
                        "action": "初稿",
                        "text": "参与社团活动，表现积极。",
                        "created_at": "2026-12-27 14:22",
                        "status": "待确认",
                    }
                ],
            },
            {
                "id": "f5",
                "code": "F5",
                "category": "其他经历",
                "text": "每周可实习四天。",
                "status": "pending",
                "version": 1,
                "origin": "用户补充（旧粘贴片段）",
                "source_resume": None,
                "source_version": None,
                "line": None,
                "quote": "手动补充草稿 · 无原文位置",
                "confirmed_at": None,
                "selected_for": [],
                "phrases": ["每周可实习四天。"],
                "conflict_with": "f3",
                "conflict_note": "与已确认 F3「每周最多三天」矛盾，澄清前不采信为肯定或否定依据。",
                "history": [
                    {
                        "number": 1,
                        "action": "用户补充草稿",
                        "text": "每周可实习四天。",
                        "created_at": "2026-12-28 09:18",
                        "status": "待核对",
                    }
                ],
            },
        ],
        "jobs": [
            {
                "id": "a",
                "name": "A 岗",
                "title": "数据分析实习生",
                "company": "星河科技（虚构）",
                "source_type": "用户手贴 JD",
                "source_id": "manual-a",
                "status": "用户提供／外部未核验",
                "link": "",
                "salary": "未披露",
                "mode": "现场到岗（原文未说明远程）",
                "city": "上海",
                "published": "未披露",
                "fetched_at": "2026-12-29 10:15",
                "verified_at": "未执行外部核验",
                "permission": "用户自备原文；链接为空，不宣传为真实可投岗位",
                "permission_uses": [
                    {"label": "展示", "state": "用户自备"},
                    {"label": "快照", "state": "用户原文"},
                    {"label": "AI 分析", "state": "需模型授权"},
                ],
                "schedule_days": 4,
                "remote": None,
                "role_tags": ["data"],
                "cached": False,
                "cached_at": None,
                "duplicate_of": None,
                "jd_versions": [
                    {"number": 1, "created_at": "2026-12-29 10:15", "text": A_JD_TEXT}
                ],
                "parsed": _base_parsed_a(),
                "parsed_by_version": {"1": _base_parsed_a()},
            },
            {
                "id": "b",
                "name": "B 岗",
                "title": "运营分析（全职）",
                "company": "远帆公司（虚构）",
                "source_type": "企业招聘官网（演示来源）",
                "source_id": "YF-OPS-014",
                "status": "已核验",
                "link": "https://jobs.example.invalid/yf/ops-014",
                "salary": "8–10K · 原文披露（虚构）",
                "mode": "上海 · 混合办公",
                "city": "上海",
                "published": "2026-12-29 18:00",
                "fetched_at": "2026-12-30 08:40",
                "verified_at": "2026-12-30 08:40",
                "permission": "检索、展示、快照、AI 分析均获准（演示授权至 2027-01-29）",
                "permission_uses": [
                    {"label": "检索", "state": "获准"},
                    {"label": "展示", "state": "获准"},
                    {"label": "快照", "state": "获准"},
                    {"label": "AI 分析", "state": "获准"},
                ],
                "schedule_days": 5,
                "remote": False,
                "role_tags": ["ops"],
                "cached": False,
                "cached_at": None,
                "duplicate_of": None,
                "jd_versions": [
                    {"number": 1, "created_at": "2026-12-30 08:40", "text": B_JD_TEXT}
                ],
                "parsed": _base_parsed_b(),
                "parsed_by_version": {"1": _base_parsed_b()},
            },
            {
                "id": "c",
                "name": "C 岗",
                "title": "数据助理实习生",
                "company": "云杉实验室（虚构）",
                "source_type": "获准 ATS（演示来源）",
                "source_id": "YS-DATA-031",
                "status": "已核验",
                "link": "https://ats.example.invalid/ys/data-031",
                "salary": "未披露",
                "mode": "远程 · 每周 3 天",
                "city": "远程",
                "published": "2026-12-30 08:10",
                "fetched_at": "2026-12-30 08:55",
                "verified_at": "2026-12-30 08:55",
                "permission": "检索、展示、快照、AI 分析均获准（演示授权至 2027-01-29）",
                "permission_uses": [
                    {"label": "检索", "state": "获准"},
                    {"label": "展示", "state": "获准"},
                    {"label": "快照", "state": "获准"},
                    {"label": "AI 分析", "state": "获准"},
                ],
                "schedule_days": 3,
                "remote": True,
                "role_tags": ["data"],
                "cached": False,
                "cached_at": None,
                "duplicate_of": "c2",
                "jd_versions": [
                    {"number": 2, "created_at": "2026-12-30 08:55", "text": C_JD_V2},
                    {"number": 1, "created_at": "2026-12-28 16:10", "text": C_JD_V1},
                ],
                "parsed": _base_parsed_c(
                    "独立核对重复记录，并向负责人解释统计口径。",
                    "独立核对重复记录并向负责人解释统计口径",
                ),
                "parsed_by_version": {
                    "2": _base_parsed_c(
                        "独立核对重复记录，并向负责人解释统计口径。",
                        "独立核对重复记录并向负责人解释统计口径",
                    ),
                    "1": _base_parsed_c(),
                },
            },
            {
                "id": "c2",
                "name": "C2 岗",
                "title": "数据助理实习生",
                "company": "云杉实验室（虚构）",
                "source_type": "高校就业网（演示来源）",
                "source_id": "GX-2026-884",
                "status": "已核验 · 缓存可用",
                "link": "https://campus.example.invalid/jobs/884",
                "salary": "150 元/天 · 原文披露（虚构）",
                "mode": "远程 · 每周 3 天",
                "city": "远程",
                "published": "2026-12-29 20:40",
                "fetched_at": "2026-12-29 21:05",
                "verified_at": "2026-12-29 21:05",
                "permission": "展示与缓存读取获准；检索暂停；AI 分析待复核（演示）",
                "permission_uses": [
                    {"label": "检索", "state": "已暂停"},
                    {"label": "展示", "state": "已获准"},
                    {"label": "快照", "state": "已获准"},
                    {"label": "AI 分析", "state": "待复核"},
                ],
                "schedule_days": 3,
                "remote": True,
                "role_tags": ["data"],
                "cached": True,
                "cached_at": "2026-12-29 21:05",
                "duplicate_of": "c",
                "jd_versions": [
                    {"number": 1, "created_at": "2026-12-29 21:05", "text": C_JD_V1}
                ],
                "parsed": _base_parsed_c(),
                "parsed_by_version": {"1": _base_parsed_c()},
            },
            {
                "id": "d",
                "name": "D 岗",
                "title": "商业数据实习生",
                "company": "青禾数据（虚构）",
                "source_type": "获准 ATS（演示来源）",
                "source_id": "QH-BI-207",
                "status": "已核验",
                "link": "https://ats.example.invalid/qh/bi-207",
                "salary": "未披露",
                "mode": "上海 · 现场办公",
                "city": "上海",
                "published": "2026-12-29 11:20",
                "fetched_at": "2026-12-30 08:56",
                "verified_at": "2026-12-30 08:56",
                "permission": "展示、快照、AI 分析均获准（演示授权至 2027-01-29）",
                "permission_uses": [
                    {"label": "检索", "state": "获准"},
                    {"label": "展示", "state": "获准"},
                    {"label": "快照", "state": "获准"},
                    {"label": "AI 分析", "state": "获准"},
                ],
                "schedule_days": None,
                "remote": False,
                "role_tags": ["data"],
                "cached": False,
                "cached_at": None,
                "duplicate_of": None,
                "jd_versions": [
                    {"number": 1, "created_at": "2026-12-30 08:56", "text": D_JD_TEXT}
                ],
                "parsed": _base_parsed_d(),
                "parsed_by_version": {"1": _base_parsed_d()},
            },
        ],
        "intent": {
            "description": "想找数据分析相关实习，每周最多到岗三天，优先远程。",
            "parsed": True,
            "parsed_at": "2026-12-30 09:05",
            "confirmed": True,
            "confirmed_at": "2026-12-30 09:07",
            "version": 1,
            "conditions": [
                {
                    "id": "days",
                    "label": "每周到岗天数",
                    "value": "≤ 3 天",
                    "threshold": 3,
                    "kind": "days",
                    "level": "hard",
                    "evidence": "每周最多到岗三天",
                },
                {
                    "id": "role",
                    "label": "岗位方向",
                    "value": "数据分析 / 运营分析",
                    "role_values": ["data", "ops"],
                    "kind": "role",
                    "level": "hard",
                    "evidence": "数据分析相关实习",
                },
                {
                    "id": "remote",
                    "label": "办公方式",
                    "value": "优先远程",
                    "kind": "remote",
                    "level": "preference",
                    "evidence": "优先远程",
                },
            ],
        },
        "selected_job": "a",
        "sources": [
            {
                "id": "shixiseng",
                "name": "实习僧（演示适配器）",
                "state": "已核验",
                "tone": "success",
                "cached": False,
                "last_run": "2026-12-30 09:10",
                "progress": "成功 2 批 · 新增 2 · 更新 0",
                "permission": "检索、展示、快照、AI 分析有效至 2027-01-29（演示）",
                "note": "只发送主题、城市与条数，不发送简历、经历或联系方式。",
                "action": "refresh",
                "action_label": "检查增量刷新（演示）",
            },
            {
                "id": "campus",
                "name": "高校就业网（演示来源）",
                "state": "已暂停",
                "tone": "warning",
                "cached": True,
                "last_run": "2026-12-29 21:05",
                "progress": "遇到验证码与访问限制，已暂停该来源",
                "permission": "展示、缓存读取获准；检索暂停；AI 分析待复核（演示）",
                "note": "其他获准来源继续运行；本来源未换线路或身份重试。",
                "action": "resume",
                "action_label": "已由本人完成验证，恢复来源（演示）",
            },
            {
                "id": "boss",
                "name": "BOSS 直聘（演示来源）",
                "state": "暂时失败",
                "tone": "danger",
                "cached": True,
                "last_run": "2026-12-30 08:20",
                "progress": "网络超时 · 按 2 分钟退避等待重试",
                "permission": "仅展示与读取 24 小时内获准缓存（演示）",
                "note": "失败按来源隔离，不清空其他来源结果。",
                "action": "retry",
                "action_label": "立即重试（演示）",
            },
            {
                "id": "jobsearch",
                "name": "瑞典 JobSearch（演示来源）",
                "state": "无结果",
                "tone": "neutral",
                "cached": False,
                "last_run": "2026-12-30 09:12",
                "progress": "本次检索范围无有效岗位",
                "permission": "公开检索、展示、快照与分析获准（CC0 演示）",
                "note": "无结果不同于失败；可调整主题、转手贴 JD 或查看其他来源。",
                "action": "none",
                "action_label": "",
            },
        ],
        "match": {},
        "questions": {
            "a": [
                {
                    "id": "q1",
                    "text": "你曾独立核对重复报名记录，并向负责人解释过统计口径吗？请只描述真实做过的事。",
                    "why": "A 岗原句要求独立核对记录并解释统计口径。现有正文只体现 SQL 统计，无法判断你是否独立做过、职责边界到哪里。",
                    "status": "answered",
                    "answer": "独立核对重复报名记录，并向负责人解释口径。",
                    "draft_fact_id": "f2",
                },
                {
                    "id": "q2",
                    "text": "这段校园活动统计最终交付给谁、用于什么决定？",
                    "why": "JD 提到基础分析；回答只能在你确认后引用，不能由系统推断收益、节省时间或转化数字。",
                    "status": "open",
                    "answer": "",
                    "draft_fact_id": None,
                },
            ],
            "b": [
                {
                    "id": "q1",
                    "text": "你曾协助输出每周运营复盘吗？请只说明你实际负责的部分与产出。",
                    "why": "B 岗原句要求协助输出每周运营复盘。现有已确认事实中没有可核实产出，不能从 SQL 技能推断周报经验。",
                    "status": "open",
                    "answer": "",
                    "draft_fact_id": None,
                },
            ],
            "c": [
                {
                    "id": "q1",
                    "text": "你曾独立核对重复记录，并向负责人解释统计口径吗？",
                    "why": "C 岗第 2 版原句要求独立核对重复记录并解释统计口径；现有正文与事实尚不能证明。",
                    "status": "open",
                    "answer": "",
                    "draft_fact_id": None,
                },
            ],
            "c2": [],
            "d": [
                {
                    "id": "q1",
                    "text": "你有使用 Excel 整理业务数据的真实经历吗？请只描述真实做过的事。",
                    "why": "D 岗原句要求熟练使用 Excel；当前未提供相关经历，也未明确否认。",
                    "status": "open",
                    "answer": "",
                    "draft_fact_id": None,
                },
            ],
        },
        "progress": {
            "a": {
                "resume_title": "林舟 · 星河科技 数据分析实习生",
                "status": "draft",
                "lines": deepcopy(resume_lines),
                "saved_lines": deepcopy(resume_lines),
                "saved_version": 1,
                "saved_at": "2026-12-29 16:40",
                "dirty": False,
                "undo_stack": [],
                "skills_position": "end",
                "saved_skills_position": "end",
                "approval": None,
                "approval_history": [],
                "proposals": [
                    {
                        "id": "p_add",
                        "type": "新增",
                        "title": "新增技能摘要",
                        "original": "（当前正文没有技能区）",
                        "proposed": "技能：SQL",
                        "reason": "A 岗明确要求 SQL；已确认 F1 支持该技能。原稿只在项目句里出现 SQL，增加一行技能摘要便于招聘方快速定位证据。",
                        "jd_quote": "熟练使用 SQL，能够完成数据统计与基础分析。",
                        "fact_refs": ["f1"],
                        "status": "pending",
                        "target": "add_skills",
                        "depends_on": None,
                        "edited_text": "",
                        "status_note": "",
                    },
                    {
                        "id": "p_delete",
                        "type": "删除",
                        "title": "删除空泛社团描述",
                        "original": "参与社团活动，表现积极。",
                        "proposed": "删除该行，不插入替代内容",
                        "reason": "“表现积极”缺少个人动作、职责或可核实结果，对岗位要求也没有直接证据。删除不会新增事实，也不影响 SQL 与可实习时间主张。",
                        "jd_quote": "（没有直接对应原句；属于表述清理，不伪造岗位要求）",
                        "fact_refs": [],
                        "status": "pending",
                        "target": "delete_vague",
                        "depends_on": None,
                        "edited_text": "",
                        "status_note": "",
                    },
                    {
                        "id": "p_reorder",
                        "type": "排序",
                        "title": "将技能摘要前置到教育背景之后",
                        "original": "教育背景 → 校园经历 → 可实习时间 →（新增）技能：SQL",
                        "proposed": "教育背景 → 技能：SQL → 校园经历 → 可实习时间",
                        "reason": "如果新增技能摘要被接受，将它放在教育背景之后、校园经历之前，让 SQL 证据更早出现。依赖新增提案；若先处理新增，需按当前正文复核后再决定。",
                        "jd_quote": "熟练使用 SQL，能够完成数据统计与基础分析。",
                        "fact_refs": ["f1"],
                        "status": "pending",
                        "target": "reorder_skills",
                        "depends_on": "p_add",
                        "edited_text": "",
                        "status_note": "",
                    },
                ],
            },
            "b": {
                "resume_title": "林舟 · 远帆公司 运营分析（全职）",
                "status": "approved",
                "lines": deepcopy(b_lines),
                "saved_lines": deepcopy(b_lines),
                "saved_version": 1,
                "saved_at": "2026-12-29 17:10",
                "dirty": False,
                "undo_stack": [],
                "skills_position": "after_education",
                "saved_skills_position": "after_education",
                "proposals": [],
                "approval_history": [],
                "approval": {
                    "id": "AP-B-001",
                    "status": "valid",
                    "approved_at": "2026-12-29 17:20",
                    "resume_version": 1,
                    "jd_version": 1,
                    "fact_versions": [
                        {"id": "f1", "code": "F1", "version": 2, "text": "会使用 SQL，能完成基础数据统计。"}
                    ],
                    "lines": deepcopy(b_lines),
                    "acknowledged_conflict": False,
                    "content_hash": "B71E92A4",
                    "invalid_reason": "",
                    "invalidated_at": "",
                },
            },
            "c": {
                "resume_title": "林舟 · 云杉实验室 数据助理实习生",
                "status": "needs_review",
                "lines": deepcopy(c_lines),
                "saved_lines": deepcopy(c_lines),
                "saved_version": 1,
                "saved_at": "2026-12-29 18:05",
                "dirty": False,
                "undo_stack": [],
                "skills_position": "after_education",
                "saved_skills_position": "after_education",
                "proposals": [],
                "approval_history": [],
                "approval": {
                    "id": "AP-C-001",
                    "status": "invalid",
                    "approved_at": "2026-12-29 18:10",
                    "resume_version": 1,
                    "jd_version": 1,
                    "fact_versions": [
                        {"id": "f1", "code": "F1", "version": 2, "text": "会使用 SQL，能完成基础数据统计。"}
                    ],
                    "lines": deepcopy(c_lines),
                    "acknowledged_conflict": False,
                    "content_hash": "C4D0F18B",
                    "invalid_reason": "关联 JD 已更新至第 2 版；旧审批绑定第 1 版，不能继续导出当前版。",
                    "invalidated_at": "2026-12-30 08:55",
                },
            },
        },
        "consents": [
            {
                "id": "intent",
                "receiver": "本地演示模型 · demo://careerloop-model",
                "purpose": "求职意向结构化解析",
                "fields": "仅自然语言意向文字；不发送简历、经历或联系方式",
                "status": "active",
                "granted_at": "2026-12-30 09:02",
                "status_label": "有效",
                "status_tone": "success",
                "action_label": "撤回授权",
            },
            {
                "id": "match",
                "receiver": "本地演示模型 · demo://careerloop-model",
                "purpose": "岗位匹配分析与贡献追问生成",
                "fields": "选定 JD 原文、目标简历正文、已确认且显式选用的事实；不含联系方式",
                "status": "active",
                "granted_at": "2026-12-30 09:08",
                "status_label": "有效",
                "status_tone": "success",
                "action_label": "撤回授权",
            },
            {
                "id": "rewrite",
                "receiver": "本地演示模型 · demo://careerloop-model",
                "purpose": "受事实约束的改写提案",
                "fields": "当前匹配报告、JD 原句、已确认事实版本与当前正文",
                "status": "active",
                "granted_at": "2026-12-30 09:08",
                "status_label": "有效",
                "status_tone": "success",
                "action_label": "撤回授权",
            },
        ],
        "consent_log": [
            {
                "time": "2026-12-30 09:08",
                "event": "授权创建",
                "scope": "匹配分析 / 改写提案",
                "result": "允许发送选定字段",
                "tone": "success",
            },
            {
                "time": "2026-12-30 09:07",
                "event": "授权创建",
                "scope": "意向解析",
                "result": "允许发送意向文字",
                "tone": "success",
            },
        ],
        "retention": [
            {
                "id": "ret_resume",
                "type": "原稿",
                "name": "林舟_简历初稿_演示.pdf",
                "target": {"kind": "resume", "id": "r1"},
                "last_active": "2026-12-30 09:10",
                "expires": "2027-03-30",
                "days_left": 90,
                "status": "active",
                "timer_note": "主动编辑后重算 90 天",
                "reminders": [
                    {"day": 7, "status": "pending", "label": "到期前 7 天提醒"},
                    {"day": 1, "status": "pending", "label": "到期前 1 天再次提醒"},
                ],
            },
            {
                "id": "ret_fact_f0",
                "type": "经历",
                "name": "F0 · 教育经历待确认草稿",
                "target": {"kind": "fact", "id": "f0"},
                "last_active": "2026-10-02 09:00",
                "expires": "2026-12-31",
                "days_left": 1,
                "status": "due",
                "timer_note": "查看不重算；仅主动编辑、明确复用或续留重算",
                "reminders": [
                    {"day": 7, "status": "sent", "label": "已于 12-24 发送到期前 7 天提醒"},
                    {"day": 1, "status": "due", "label": "今天到期前 1 天再次提醒"},
                ],
            },
            {
                "id": "ret_version_a",
                "type": "按岗简历",
                "name": "星河科技 · 数据分析实习生 v1",
                "target": {"kind": "version", "id": "a"},
                "last_active": "2026-10-08 10:00",
                "expires": "2027-01-06",
                "days_left": 7,
                "status": "due",
                "timer_note": "仅明确复用、主动编辑或主动续留重算",
                "reminders": [
                    {"day": 7, "status": "due", "label": "今天到期前 7 天提醒"},
                    {"day": 1, "status": "pending", "label": "若仍未续留，到期前 1 天再次提醒"},
                ],
            },
            {
                "id": "ret_fact_f3",
                "type": "经历",
                "name": "F3 · 每周最多可实习三天",
                "target": {"kind": "fact", "id": "f3"},
                "last_active": "2026-12-28 09:20",
                "expires": "2027-03-28",
                "days_left": 88,
                "status": "active",
                "timer_note": "查看和后台匹配不重算",
                "reminders": [
                    {"day": 7, "status": "pending", "label": "到期前 7 天提醒"},
                    {"day": 1, "status": "pending", "label": "到期前 1 天再次提醒"},
                ],
            },
            {
                "id": "ret_version_b",
                "type": "按岗简历",
                "name": "远帆公司 · 运营分析（全职）v1",
                "target": {"kind": "version", "id": "b"},
                "last_active": "2026-12-29 17:10",
                "expires": "2027-03-29",
                "days_left": 89,
                "status": "active",
                "timer_note": "明确复用后重算",
                "reminders": [
                    {"day": 7, "status": "pending", "label": "到期前 7 天提醒"},
                    {"day": 1, "status": "pending", "label": "到期前 1 天再次提醒"},
                ],
            },
        ],
        "deletions": [
            {
                "kind": "expired",
                "name": "旧版粘贴草稿（演示记录）",
                "time": "2026-12-20 00:05",
                "detail": "90 天未续留，到期自动删除在线副本；备份隔离第 10 天，旧下载地址已失效。",
                "tone": "warning",
            }
        ],
        "ui": {"edit_error": None},
    }
    return state
