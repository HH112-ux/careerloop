from django.urls import reverse


DEMO_JOB = "a"

# Route -> step key for the six-step task header. The stepper's selected
# state follows the module the visitor is actually viewing; utility pages
# (versions, todos, scenarios, account) fall back to the workflow's current
# actionable step. Kept separate from DemoAdapter's "is_current" workflow
# status so the dashboard can keep pointing at the next action.
_DEMO_STEP_BY_ROUTE = {
    "demo_resumes": "resume",
    "demo_resume": "resume",
    "demo_resume_import": "resume",
    "demo_resume_edit": "resume",
    "demo_resume_original": "resume",
    "demo_load_sample_resume": "resume",
    "demo_facts": "facts",
    "demo_fact": "facts",
    "demo_fact_add": "facts",
    "demo_fact_action": "facts",
    "demo_discover": "job",
    "demo_discover_parse": "job",
    "demo_discover_confirm": "job",
    "demo_source_action": "job",
    "demo_job_new": "job",
    "demo_job": "job",
    "demo_job_parse_edit": "job",
    "demo_job_select": "job",
    "demo_job_new_version": "job",
    "demo_load_sample_jobs": "job",
    "demo_match": "match",
    "demo_match_analyze": "match",
    "demo_question_action": "match",
    "demo_workspace": "workspace",
    "demo_workspace_action": "workspace",
    "demo_preview": "workspace",
    "demo_review": "review",
    "demo_review_approve": "review",
    "demo_review_invalidate": "review",
    "demo_export": "review",
}


def _nav_item(label, url, key, current, badge="", tone=""):
    return {
        "label": label,
        "url": url,
        "key": key,
        "active": current == key,
        "badge": badge,
        "tone": tone,
    }


def _real_nav(current):
    return [
        {
            "label": "求职任务",
            "items": [
                _nav_item("工作台", reverse("dashboard"), "dashboard", current),
                _nav_item("简历初稿", reverse("resumes"), "resume_facts", current),
                _nav_item("经历档案", reverse("facts:index"), "facts", current),
                _nav_item("自动找岗", reverse("discover"), "discover", current),
                _nav_item("目标岗位 JD", reverse("jobs"), "jobs", current),
                _nav_item("岗位匹配", reverse("matching:index"), "matching", current),
                _nav_item("按岗改写", reverse("rewriting:index"), "rewriting", current),
                _nav_item("版本与终审", reverse("rewriting:versions"), "versions", current),
            ],
        },
        {
            "label": "辅助",
            "items": [
                _nav_item("模型与授权", reverse("settings"), "settings", current),
                _nav_item("账户设置", reverse("account_settings"), "account_settings", current),
                _nav_item("数据与隐私", reverse("privacy"), "privacy", current),
                _nav_item("全流程演示", reverse("demo_dashboard"), "demo_dashboard", current),
            ],
        },
    ]


def _demo_nav(current, job_id, todo_count):
    badge = f"{todo_count}" if todo_count else ""
    return [
        {
            "label": "求职任务",
            "items": [
                _nav_item("工作台", reverse("demo_dashboard"), "demo_dashboard", current),
                _nav_item("简历与经历", reverse("demo_resumes"), "resume_facts", current),
                _nav_item("找岗位", reverse("demo_discover"), "discover", current),
                _nav_item(
                    "版本与提醒",
                    reverse("demo_versions"),
                    "versions",
                    current,
                    badge=badge,
                    tone="warning",
                ),
            ],
        },
        {
            "label": "辅助",
            "items": [
                _nav_item("异常演练", reverse("demo_scenarios"), "scenarios", current),
                _nav_item("账户与设置", reverse("demo_account"), "account", current),
            ],
        },
    ]


def _resolve_active(request, shell_mode):
    match = getattr(request, "resolver_match", None)
    name = match.url_name if match else ""
    namespace = match.namespace if match else ""
    if namespace in ("facts", "matching", "rewriting"):
        if namespace == "rewriting" and name in ("versions", "final", "download"):
            return "versions"
        return namespace
    if shell_mode == "demo":
        mapping = {
            "dashboard": "demo_dashboard",
            "demo_dashboard": "demo_dashboard",
            "demo_start_fresh": "demo_dashboard",
            "demo_reset": "demo_dashboard",
            "demo_deleted": "demo_dashboard",
            "demo_match": "demo_dashboard",
            "demo_match_analyze": "demo_dashboard",
            "demo_question_action": "demo_dashboard",
            "demo_workspace": "demo_dashboard",
            "demo_workspace_action": "demo_dashboard",
            "demo_review": "demo_dashboard",
            "demo_review_approve": "demo_dashboard",
            "demo_review_invalidate": "demo_dashboard",
            "demo_preview": "demo_dashboard",
            "demo_export": "demo_dashboard",
            "demo_resumes": "resume_facts",
            "demo_resume": "resume_facts",
            "demo_resume_import": "resume_facts",
            "demo_resume_edit": "resume_facts",
            "demo_resume_original": "resume_facts",
            "demo_load_sample_resume": "resume_facts",
            "demo_facts": "resume_facts",
            "demo_fact": "resume_facts",
            "demo_fact_add": "resume_facts",
            "demo_fact_action": "resume_facts",
            "demo_discover": "discover",
            "demo_discover_parse": "discover",
            "demo_discover_confirm": "discover",
            "demo_source_action": "discover",
            "demo_job_new": "discover",
            "demo_job": "discover",
            "demo_job_parse_edit": "discover",
            "demo_job_select": "discover",
            "demo_job_new_version": "discover",
            "demo_load_sample_jobs": "discover",
            "demo_versions": "versions",
            "demo_todos": "versions",
            "demo_retention": "versions",
            "demo_retention_renew": "versions",
            "demo_delete": "versions",
            "demo_delete_confirm": "versions",
            "demo_account": "account",
            "demo_account_model": "account",
            "demo_account_model_test": "account",
            "demo_consent_action": "account",
            "demo_scenarios": "scenarios",
        }
        return mapping.get(name, "")
    mapping = {
        "dashboard": "dashboard",
        "resumes": "resume_facts",
        "resume": "resume_facts",
        "new_resume": "resume_facts",
        "edit_resume": "resume_facts",
        "resume_version": "resume_facts",
        "original": "resume_facts",
        "discover": "discover",
        "jobs": "jobs",
        "job": "jobs",
        "new_job": "jobs",
        "edit_job": "jobs",
        "job_version": "jobs",
        "delete_job": "jobs",
        "settings": "settings",
        "account_settings": "account_settings",
        "password_change": "account_settings",
        "privacy": "privacy",
    }
    return mapping.get(name, "")


def shell(request):
    match = getattr(request, "resolver_match", None)
    name = match.url_name if match else ""
    user = getattr(request, "user", None)
    authenticated = bool(user and getattr(user, "is_authenticated", False))
    is_auth_page = name in ("login", "register") and not request.path.startswith("/demo/")
    is_root_public = name == "dashboard" and not authenticated

    if request.path.startswith("/demo/") or is_root_public:
        shell_mode = "demo"
    elif is_auth_page:
        shell_mode = "auth"
    elif authenticated:
        shell_mode = "real"
    else:
        shell_mode = "public"

    active = _resolve_active(request, shell_mode)
    nav_groups = []
    is_demo_mode = shell_mode == "demo"
    shell_account = {"name": "", "meta": "", "initial": ""}
    demo_job = DEMO_JOB
    flow = {
        "steps": [],
        "task": {},
        "primary": {},
        "outcome": "",
        "job_id": "",
    }

    if is_demo_mode:
        from . import demo_state
        from .adapters import DemoAdapter

        session_state = None
        try:
            session_state = request.session.get(demo_state.SESSION_KEY)
        except Exception:
            session_state = None
        job_id = match.kwargs.get("job_id") if match else None
        if not job_id:
            job_id = (session_state or {}).get("selected_job", DEMO_JOB)
        demo_job = job_id or DEMO_JOB
        todo_count = 0
        working_state = session_state if isinstance(session_state, dict) else demo_state.initial_state()
        if isinstance(session_state, dict):
            try:
                todo_count = len(demo_state.todo_items(session_state))
            except Exception:
                todo_count = 0
            account = session_state.get("account") or {}
            shell_account = {
                "name": account.get("name", "林舟"),
                "meta": "虚构演示账户",
                "initial": (account.get("name") or "林")[:1],
            }
        else:
            shell_account = {"name": "林舟", "meta": "虚构演示账户", "initial": "林"}
        nav_groups = _demo_nav(active, demo_job, todo_count)
        try:
            overview = DemoAdapter(working_state).task_overview(
                match.kwargs.get("job_id") if match else None
            )
            flow = {
                "steps": overview["steps"],
                "task": overview["task"],
                "primary": overview["primary"],
                "outcome": overview["outcome"],
                "job_id": overview["task"].get("job_id") or "",
            }
        except Exception:
            flow = {
                "steps": [],
                "task": {},
                "primary": {},
                "outcome": "",
                "job_id": "",
            }
        route_step = _DEMO_STEP_BY_ROUTE.get(name)
        for step in flow.get("steps", []):
            step["is_active"] = (
                step.get("key") == route_step
                if route_step
                else bool(step.get("is_current"))
            )
    elif authenticated:
        nav_groups = _real_nav(active)
        username = user.get_username()
        shell_account = {
            "name": username,
            "meta": "真实账户",
            "initial": username[:1].upper(),
        }

    return {
        "shell_mode": shell_mode,
        "is_demo_mode": is_demo_mode,
        "nav_groups": nav_groups,
        "current_nav": active,
        "shell_account": shell_account,
        "demo_job": demo_job,
        "flow": flow,
        "contract_version": "mvp-ui-1",
    }
