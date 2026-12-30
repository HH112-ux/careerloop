from django.contrib import messages
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import F
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from workspace.formstyles import style_form_fields
from workspace.models import JobVersion, ModelConfig, SearchIntent, SourceRun
from .intent import Conditions, Description, RULES, parse, scope, ticket
from .jobs import evaluate, freshness, results, visible_jobs
from .refresh import current, refresh
from .source import SOURCES, allowed


@transaction.atomic
def confirm(user, base, description, conditions):
    get_user_model().objects.select_for_update().get(pk=user.pk)
    previous = current(user.pk)
    if base != str(previous.pk if previous else 0):
        return None
    intent = SearchIntent.objects.create(user=user, description=description, conditions=conditions,
                                         selected_id=previous.selected_id if previous else None)
    runs = []
    for name, policy in SOURCES.items():
        if not policy.supports(conditions):
            continue
        run = SourceRun.objects.create(intent=intent, source=name)
        same_query = (previous and previous.conditions["topic"] == conditions["topic"]
                      and (not policy.contextual
                           or previous.conditions.get("city") == conditions.get("city")))
        if same_query and allowed(name, "display", "store"):
            prior = previous.runs.filter(source=name).first()
            if prior:
                run.matches.set(prior.matches.filter(user=user, source=name))
        runs.append(run)
    return runs


@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def discover(request):
    user = request.user
    intent = current(user.pk)
    base = str(intent.pk if intent else 0)
    action = request.POST.get("action")
    initial = {"description": intent.description} if intent else {}
    editing = action in ("parse", "confirm", "revoke")
    description = Description(request.POST if editing else None, initial=initial)
    conditions = Conditions(initial=intent.conditions if intent else {})
    if action == "confirm" or (editing and "topic" in request.POST):
        conditions = Conditions(request.POST)
    if action == "revoke":
        ModelConfig.objects.filter(user=user).update(intent_scope="", consent_revision=F("consent_revision") + 1)
        messages.success(request, "已撤回后续意向解析授权，保留本地资料。此前已发内容无法追回。")
    elif action in ("select", "refresh") and intent and request.POST.get("base") == base:
        if action == "refresh":
            for run in intent.runs.all():
                refresh(run.pk)
            messages.info(request, "已检查刷新时间。限速和退避期间保留上次结果。")
        else:
            job_id = request.POST.get("job", "")
            if not job_id.isdecimal() or len(job_id) > 19 or int(job_id) >= 2**63:
                raise Http404
            job = get_object_or_404(visible_jobs(user), pk=job_id,
                                    sourcerun__intent=intent)
            version = job.versions.first()
            if job.source and not allowed(job.source, "analysis"):
                messages.error(request, "该来源的分析许可未获准，不能选用此岗位。")
            elif freshness(job) != "已核验" or str(version.pk) != request.POST.get("version"):
                messages.error(request, "岗位已变化或不可用，请重新查看。")
            else:
                intent.selected = version
                intent.save(update_fields=["selected"])
        return redirect("discover")
    elif action == "parse" and description.is_valid():
        draft = parse(user, description, request.POST.get("ticket", ""))
        if draft is not None:
            conditions = Conditions(initial=draft)
            messages.info(request, "这是未保存的模型草稿。请核对主题、硬条件与偏好，补充遗漏的条件。")
    elif action == "confirm":
        if description.is_valid() and conditions.is_valid():
            pending = confirm(user, request.POST.get("base"), description.cleaned_data["description"],
                              conditions.cleaned_data)
            if pending is None:
                messages.error(request, "已存在更新的条件，请重新核对。")
            else:
                for run in pending:
                    refresh(run.pk)
                return redirect("discover")
    config = ModelConfig.objects.filter(user=user, enabled=True).first()
    granted = config and config.intent_scope == scope(config)
    if not granted and description.is_bound:
        # A stale page's check mark cannot authorize a different recipient on retry.
        description.data = description.data.copy()
        description.data.pop("consent", None)
    runs = list(intent.runs.all()) if intent else []
    groups = results(intent, runs) if intent else {}
    selected = selected_state = selected_result = None
    if intent and intent.selected_id:
        selected = JobVersion.objects.select_related("record").filter(
            pk=intent.selected_id, record__in=visible_jobs(user)).defer("text").first()
        if selected:
            job = selected.record
            if job.source and not allowed(job.source, "analysis"):
                selected_state = "分析未获准，暂不可用"
            else:
                selected_state = freshness(job)
                if selected.pk != job.versions.values_list("pk", flat=True).first():
                    selected_state = "已有新版，需重新选择"
                selected_result = evaluate(intent.conditions, selected.metadata)
    return render(request, "discover.html", {
        "kind": "discover", "base": base, "description": style_form_fields(description),
        "conditions": style_form_fields(conditions),
        "config": config, "ticket": ticket(config) if config else "",
        "granted": granted,
        "has_grant": ModelConfig.objects.filter(user=user).exclude(intent_scope="").exists(),
        "intent": intent, "runs": runs, "selected": selected,
        "selected_state": selected_state, "selected_result": selected_result,
        "hard": intent and any(intent.conditions.get(k + "_level") == "hard" for k in RULES),
        "groups": groups, "editing": not intent or editing,
    })
