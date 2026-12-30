import json
import secrets

from django.contrib import messages
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST

from facts.models import Category
from facts.services import current_documents
from workspace.discovery.jobs import available_job_versions
from workspace.formstyles import style_form_fields
from workspace.models import ResumeVersion

from .analysis import AnalysisInputError, build_model_payload
from .consent import (
    AuthorizationChanged,
    ConsentRequired,
    ModelUnavailable,
    active_config,
    active_consent,
    consent_scope,
    revoke_consents,
)
from .forms import AnswerForm, CorrectItemForm
from .models import MatchConsent, MatchItem, MatchRun
from .services import (
    MatchUnavailable,
    QuestionError,
    answer_question,
    answer_state,
    confirm_answer,
    correct_item,
    get_run,
    open_selection,
    previous_valid_run,
    retry_run,
    select_answer,
    skip_all_questions,
    skip_question,
    start_run,
)


def _positive_id(value):
    if not isinstance(value, str) or not value.isdecimal() or len(value) > 19:
        raise ValueError
    value = int(value)
    if not 0 < value < 2**63:
        raise ValueError
    return value


def _posted_ids(request):
    job_id = _positive_id(request.POST.get("job_id"))
    jd_version_id = _positive_id(request.POST.get("jd_version_id"))
    resume_version_id = _positive_id(request.POST.get("resume_version_id"))
    posted_facts = request.POST.getlist("fact_version_ids")
    if "fact_count" in request.POST:
        count = _positive_id(request.POST.get("fact_count") or "0") if request.POST.get("fact_count") != "0" else 0
        if len(posted_facts) != count:
            raise ValueError
        fact_ids = [_positive_id(value) for value in posted_facts]
    elif posted_facts:
        fact_ids = [_positive_id(value) for value in posted_facts]
    else:
        fact_ids = None
    return job_id, jd_version_id, resume_version_id, fact_ids


def _get_query(request):
    job_id = request.GET.get("job_id")
    jd_version_id = request.GET.get("jd_version_id")
    resume_version_id = request.GET.get("resume_version_id")
    target = request.GET.get("target", "")
    if target and (not job_id or not jd_version_id):
        parts = target.split(":")
        if len(parts) != 2:
            raise ValueError
        job_id, jd_version_id = parts
    job_ids = None
    if job_id or jd_version_id:
        if not job_id or not jd_version_id:
            raise ValueError
        job_ids = (_positive_id(job_id), _positive_id(jd_version_id))
    resume_id = _positive_id(resume_version_id) if resume_version_id else None
    return job_ids, resume_id


@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def index(request):
    user = request.user
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "revoke":
            revoke_consents(user)
            messages.success(
                request,
                "已撤回岗位匹配授权，旧结果已失效。重新授权后可重跑，已发送内容无法追回。",
            )
            return redirect("matching:index")
        if action != "run":
            raise Http404
        try:
            job_id, jd_version_id, resume_version_id, fact_ids = _posted_ids(request)
        except ValueError:
            messages.error(request, "请选择有效的岗位版本和简历版本。")
            return redirect("matching:index")
        try:
            selection, _ = open_selection(
                user,
                job_id,
                jd_version_id,
                resume_version_id,
                fact_ids,
            )
            run = start_run(
                user,
                selection,
                explicit_reuse=True,
                consent=bool(request.POST.get("consent")),
                expected_scope=request.POST.get("scope") or None,
                request_token=request.POST.get("request_token", ""),
            )
        except MatchUnavailable as exc:
            messages.error(request, exc.message)
            return redirect("matching:index")
        except (AuthorizationChanged, ConsentRequired, ModelUnavailable) as exc:
            messages.error(request, exc.message)
            return redirect(
                f"{reverse('matching:index')}?job_id={job_id}&jd_version_id={jd_version_id}"
                f"&resume_version_id={resume_version_id}"
            )
        return redirect("matching:report", pk=run.pk)

    jobs = (
        available_job_versions(user)
        .select_related("record")
        .defer("text")
        .order_by("-record__updated_at", "-pk")
    )
    resumes = (
        current_documents(ResumeVersion, user)
        .select_related("record")
        .defer("text")
        .order_by("-record__updated_at", "-pk")
    )
    selection_error = ""
    selected = None
    inputs = None
    resume_version = None
    facts = []
    config = None
    scope = ""
    granted = False
    payload_preview = ""
    payload_error = ""
    try:
        job_ids, resume_version_id = _get_query(request)
    except ValueError:
        job_ids, resume_version_id = None, None
        selection_error = "请选择有效的岗位、JD 版本和简历版本。"
    if job_ids:
        job_id, jd_version_id = job_ids
        selected = {
            "job_id": job_id,
            "jd_version_id": jd_version_id,
            "resume_version_id": resume_version_id,
        }
        if resume_version_id:
            try:
                _, inputs = open_selection(user, job_id, jd_version_id, resume_version_id)
            except MatchUnavailable as exc:
                selection_error = exc.message
            else:
                resume_version = (
                    ResumeVersion.objects.filter(pk=resume_version_id, record__user=user)
                    .select_related("record")
                    .first()
                )
                category_labels = dict(Category.choices)
                facts = [
                    fact | {
                        "category_label": category_labels.get(fact["category"], fact["category"]),
                    }
                    for fact in sorted(inputs.facts, key=lambda item: item["fact_version_id"])
                ]
                config = active_config(user)
                if config:
                    scope = consent_scope(inputs, config)
                    granted = active_consent(user, scope) is not None
                    try:
                        payload_preview = json.dumps(
                            build_model_payload(inputs),
                            ensure_ascii=False,
                            indent=2,
                        )
                    except AnalysisInputError as exc:
                        payload_error = exc.message
        else:
            matched_job = jobs.filter(record_id=job_id, pk=jd_version_id).first()
            if not matched_job:
                selected = None
            else:
                selected["job_id"] = matched_job.record_id
                selected["jd_version_id"] = matched_job.pk

    request_token = secrets.token_hex(16)
    context = {
        "kind": "match",
        "jobs": jobs,
        "resumes": resumes,
        "selected": selected,
        "selection_error": selection_error,
        "inputs": inputs,
        "resume_version": resume_version,
        "facts": facts,
        "config": config,
        "scope": scope,
        "granted": granted,
        "payload_preview": payload_preview,
        "payload_error": payload_error,
        "request_token": request_token,
        "has_active_consent": MatchConsent.objects.filter(
            user=user,
            revoked_at__isnull=True,
        ).exists(),
    }
    return render(request, "matching/index.html", context)


@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def report(request, pk):
    user = request.user
    if request.method == "POST":
        run = get_object_or_404(MatchRun, user=user, pk=pk)
        action = request.POST.get("action")
        redirect_url = reverse("matching:report", args=[run.pk])
        try:
            if action == "answer":
                form = AnswerForm(request.POST)
                if not form.is_valid():
                    raise QuestionError("请填写有效回答并选择事实类别。")
                question_id = _positive_id(request.POST.get("question_id"))
                answer_question(
                    user,
                    run.pk,
                    question_id,
                    form.cleaned_data["category"],
                    form.cleaned_data["answer"],
                )
                messages.success(
                    request,
                    "回答已保存为待确认事实草稿；确认并选用后，下一次分析才会使用。",
                )
            elif action == "skip_question":
                question_id = _positive_id(request.POST.get("question_id"))
                skip_question(user, run.pk, question_id)
                messages.info(request, "已跳过此题，不代表否认；仍可稍后补充。")
            elif action == "skip_all":
                count = skip_all_questions(user, run.pk)
                messages.info(request, f"已跳过 {count} 道待回答追问，不代表否认。")
            elif action == "confirm_answer":
                question_id = _positive_id(request.POST.get("question_id"))
                version_id = _positive_id(request.POST.get("version"))
                confirm_answer(user, run.pk, question_id, version_id)
                messages.success(
                    request,
                    "草稿已确认成为新事实；选用到当前岗位后，再进行下一次分析。",
                )
            elif action == "select_answer":
                question_id = _positive_id(request.POST.get("question_id"))
                select_answer(user, run.pk, question_id)
                messages.success(
                    request,
                    "新事实已选用到当前岗位，旧结果已失效。请为新版本范围重新授权并分析。",
                )
                redirect_url = (
                    f"{reverse('matching:index')}?job_id={run.job_id}"
                    f"&jd_version_id={run.jd_version_id}&resume_version_id={run.resume_version_id}"
                )
            elif action == "correct_item":
                form = CorrectItemForm(request.POST)
                if not form.is_valid():
                    raise QuestionError("请选择有效的要求类型。")
                item_id = _positive_id(request.POST.get("item_id"))
                correct_item(user, run.pk, item_id, form.cleaned_data["kind"])
                messages.success(request, "已更正要求类型；系统不会自动把推断升格为硬条件。")
            else:
                raise Http404
        except (QuestionError, ValueError) as exc:
            messages.error(request, str(exc))
        return redirect(redirect_url)

    run, state = get_run(user, pk)
    if not state.valid:
        previous = previous_valid_run(user, run) if run.status == MatchRun.Status.FAILED else None
        return render(request, "matching/report.html", {
            "kind": "match",
            "run": run,
            "state": state,
            "previous": previous,
        })

    inputs = state.inputs
    category_labels = dict(Category.choices)
    facts_by_id = {fact["fact_version_id"]: fact for fact in inputs.facts}
    all_items = []
    for item in run.items.prefetch_related("evidence"):
        all_items.append({
            "item": item,
            "evidence": [
                {
                    "evidence": evidence,
                    "fact": facts_by_id[evidence.fact_version_pk] | {
                        "category_label": category_labels.get(
                            facts_by_id[evidence.fact_version_pk]["category"],
                            facts_by_id[evidence.fact_version_pk]["category"],
                        ),
                    },
                }
                for evidence in item.evidence.all()
            ],
        })
    hard_items = [row for row in all_items if row["item"].kind == MatchItem.KIND_HARD]
    bonus_items = [row for row in all_items if row["item"].kind == MatchItem.KIND_BONUS]
    inferred_items = [row for row in all_items if row["item"].kind == MatchItem.KIND_INFERRED]
    question_views = []
    for question in run.questions.select_related("item").all():
        answer = getattr(question, "answer", None)
        fact_state = answer_state(user, answer) if answer else None
        question_views.append({
            "question": question,
            "answer": answer,
            "fact_state": fact_state,
            "form": style_form_fields(AnswerForm(
                initial={"category": Category.CONTRIBUTION},
                auto_id=f"answer_{question.pk}_%s",
            )),
        })
    risks = list(run.risks)
    if inputs.job["source_type"] == "manual":
        manual_risk = "岗位为用户提供，外部未核验；请自行核对岗位真实性与来源。"
        if manual_risk not in risks:
            risks.insert(0, manual_risk)
    return render(request, "matching/report.html", {
        "kind": "match",
        "run": run,
        "state": state,
        "inputs": inputs,
        "hard_items": hard_items,
        "bonus_items": bonus_items,
        "inferred_items": inferred_items,
        "questions": question_views,
        "kind_choices": MatchItem.KIND_CHOICES,
        "risks": risks,
        "next_steps": run.next_steps,
        "selected_fact_ids": sorted(inputs.binding.selection.fact_version_ids),
        "has_active_consent": MatchConsent.objects.filter(
            user=user,
            revoked_at__isnull=True,
        ).exists(),
    })


@never_cache
@require_POST
def retry(request, pk):
    run = get_object_or_404(MatchRun, user=request.user, pk=pk)
    try:
        new_run = retry_run(request.user, run.pk)
    except (MatchUnavailable, ConsentRequired, AuthorizationChanged, ModelUnavailable) as exc:
        messages.error(request, exc.message)
        return redirect(
            f"{reverse('matching:index')}?job_id={run.job_id}&jd_version_id={run.jd_version_id}"
            f"&resume_version_id={run.resume_version_id}"
        )
    return redirect("matching:report", pk=new_run.pk)
