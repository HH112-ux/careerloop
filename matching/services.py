"""Account-scoped M4 services: bind, authorize, run, invalidate and follow up."""
import re
from dataclasses import dataclass
from datetime import timedelta

from django.db import DatabaseError, transaction
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone

from retention.lifecycle import lock_owner, touch
from facts.models import Category, Fact, FactVersion, Selection as FactSelection
from facts.services import (
    StaleVersion,
    append_version,
    change_fact,
    get_selected_facts,
)
from workspace.discovery.jobs import freshness
from workspace.discovery.source import allowed
from workspace.models import JobVersion, ResumeVersion

from .analysis import (
    AnalysisInputError,
    InvalidAnalysis,
    build_messages,
    build_model_payload,
    save_analysis,
    validate_analysis,
)
from .consent import (
    AuthorizationChanged,
    ConsentRequired,
    ModelUnavailable,
    active_config,
    active_consent,
    assert_authorized,
    authorize,
    consent_scope,
    recipient_label,
    revoke_consents,
    selection_hash,
)
from .inputs import Binding, InputUnavailable, Selection, read_inputs
from .models import (
    FollowUpAnswer,
    FollowUpQuestion,
    MatchConsent,
    MatchItem,
    MatchRun,
)
from .providers import ProviderError, get_provider

PROCESSING_TIMEOUT = timedelta(minutes=10)
TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9_-]*$")


class MatchUnavailable(Exception):
    def __init__(self, message="所选岗位、简历或事实已变化或不可用，请重新核对。"):
        super().__init__(message)
        self.message = message


class QuestionError(Exception):
    def __init__(self, message):
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class RunState:
    run: MatchRun
    status: str
    inputs: object | None = None
    reason: str = ""

    @property
    def valid(self):
        return self.status == MatchRun.Status.SUCCEEDED and self.inputs is not None


def selection_for_run(run):
    return Selection(
        run.job_id,
        run.jd_version_id,
        run.resume_version_id,
        frozenset(run.fact_version_ids),
    )


def open_selection(user, job_id, jd_version_id, resume_version_id, fact_version_ids=None):
    """Resolve the server's exact current fact selection and validate all inputs."""
    try:
        selected = get_selected_facts(user, resume_version_id, jd_version_id)
    except Http404:
        raise MatchUnavailable from None
    current_ids = frozenset(fact["fact_version_id"] for fact in selected)
    if fact_version_ids is not None and frozenset(fact_version_ids) != current_ids:
        raise MatchUnavailable("事实选用与当前档案不一致，请刷新后重新核对。")
    selection = Selection(job_id, jd_version_id, resume_version_id, current_ids)
    try:
        inputs = read_inputs(user, selection)
    except InputUnavailable:
        raise MatchUnavailable from None
    return selection, inputs


def _finish_without_result(run, status, code, message):
    MatchRun.objects.filter(pk=run.pk, status=MatchRun.Status.PROCESSING).update(
        status=status,
        error_code=str(code)[:48],
        error_message=str(message)[:240],
        finished_at=timezone.now(),
    )
    return get_object_or_404(MatchRun, pk=run.pk)


def _existing_request(user, token, selection, scope):
    if not token:
        return None
    existing = MatchRun.objects.filter(user=user, request_token=token).first()
    if not existing:
        return None
    same = (
        existing.job_id == selection.job_id
        and existing.jd_version_id == selection.jd_version_id
        and existing.resume_version_id == selection.resume_version_id
        and sorted(existing.fact_version_ids) == sorted(selection.fact_version_ids)
        and existing.consent_scope == scope
    )
    if not same:
        raise MatchUnavailable("重复提交标识与当前选择不符，请刷新页面后重新运行。")
    return existing


def start_run(
    user,
    selection,
    *,
    consent=False,
    expected_scope=None,
    request_token="",
    provider_factory=None,
    explicit_reuse=False,
):
    """Create and execute a new run. Provider failures are recorded without overwriting other runs."""
    if not isinstance(selection, Selection):
        raise MatchUnavailable
    if not isinstance(request_token, str) or len(request_token) > 64 or not TOKEN_PATTERN.fullmatch(
        request_token
    ):
        raise MatchUnavailable("请求标识无效，请刷新页面后重试。")
    try:
        inputs = read_inputs(user, selection)
    except InputUnavailable:
        raise MatchUnavailable from None
    config = active_config(user)
    if not config:
        raise ModelUnavailable
    scope = consent_scope(inputs, config)
    if expected_scope is not None and expected_scope != scope:
        raise AuthorizationChanged
    try:
        payload = build_model_payload(inputs)
    except AnalysisInputError as exc:
        raise MatchUnavailable(exc.message) from None
    messages = build_messages(payload)

    existing = None

    with transaction.atomic():
        lock_owner(user.pk)
        try:
            if inputs != read_inputs(user, selection, expected=inputs.binding):
                raise AuthorizationChanged
        except InputUnavailable:
            raise AuthorizationChanged from None
        existing = _existing_request(user, request_token, selection, scope)
        if not existing:
            if consent:
                consent_record = authorize(user, inputs, config, expected_scope=scope)
            else:
                consent_record = active_consent(user, scope)
                if not consent_record:
                    raise ConsentRequired
            if explicit_reuse:
                resume = ResumeVersion.objects.get(pk=selection.resume_version_id).record
                touch(user.pk, "resume", resume)
                for fact in Fact.objects.filter(versions__pk__in=selection.fact_version_ids):
                    touch(user.pk, "fact", fact)
            provider = provider_factory(config) if provider_factory else get_provider(config, for_matching=True)
            provider_name = getattr(provider, "name", "openai-compatible")
            run = MatchRun.objects.create(
                user=user,
                job_id=selection.job_id,
                jd_version_id=selection.jd_version_id,
                resume_version_id=selection.resume_version_id,
                fact_version_ids=sorted(selection.fact_version_ids),
                selection_hash=selection_hash(user.pk, selection),
                job_version_id=selection.jd_version_id,
                resume_revision_id=selection.resume_version_id,
                consent=consent_record,
                consent_scope=scope,
                recipient=recipient_label(config),
                provider=provider_name,
                status=MatchRun.Status.PROCESSING,
                request_token=request_token,
            )

    if existing:
        if existing.status == MatchRun.Status.SUCCEEDED:
            return revalidate_run(user, existing).run
        return existing

    def verify_authorization():
        try:
            current_inputs = read_inputs(user, selection, expected=inputs.binding)
        except InputUnavailable:
            raise AuthorizationChanged from None
        assert_authorized(user, current_inputs, scope)
        try:
            current_payload = build_model_payload(current_inputs)
        except AnalysisInputError:
            raise AuthorizationChanged from None
        if current_payload != payload:
            raise AuthorizationChanged
        return current_inputs

    try:
        verify_authorization()
        raw = provider.complete(messages, before_request=verify_authorization)
    except AuthorizationChanged:
        return _finish_without_result(
            run,
            MatchRun.Status.NEEDS_RERUN,
            "authorization_changed",
            "授权或输入版本在分析期间发生变化，本次结果未保存。请重新核对并运行。",
        )
    except ProviderError as exc:
        return _finish_without_result(run, MatchRun.Status.FAILED, exc.code, exc.message)
    except Exception:
        return _finish_without_result(
            run,
            MatchRun.Status.FAILED,
            "provider_error",
            "模型分析失败，未保存本次结果。请重试。",
        )

    try:
        fresh_inputs = verify_authorization()
        validated = validate_analysis(raw, fresh_inputs, payload)
    except AuthorizationChanged:
        return _finish_without_result(
            run,
            MatchRun.Status.NEEDS_RERUN,
            "authorization_changed",
            "授权或输入版本在分析期间发生变化，本次结果未保存。请重新核对并运行。",
        )
    except InvalidAnalysis as exc:
        return _finish_without_result(run, MatchRun.Status.FAILED, exc.code, exc.message)
    except Exception:
        return _finish_without_result(
            run,
            MatchRun.Status.FAILED,
            "invalid_output",
            "模型结果无效，未保存本次结果。请重试。",
        )

    try:
        save_analysis(run, validated, fresh_inputs, verify=verify_authorization)
    except AuthorizationChanged:
        return _finish_without_result(
            run,
            MatchRun.Status.NEEDS_RERUN,
            "authorization_changed",
            "授权或输入版本在分析期间发生变化，本次结果未保存。请重新核对并运行。",
        )
    except DatabaseError:
        return _finish_without_result(
            run,
            MatchRun.Status.FAILED,
            "save_failed",
            "结果保存失败，未覆盖已有结果。请重试。",
        )
    return get_object_or_404(MatchRun, pk=run.pk)


def _invalidate(run, status, code, message):
    MatchRun.objects.filter(pk=run.pk, status=MatchRun.Status.SUCCEEDED).update(
        status=status,
        error_code=code,
        error_message=message[:240],
    )
    run.refresh_from_db()
    return RunState(run, run.status, None, run.error_code)


def _classify_unavailable(user, run):
    job_version = (
        JobVersion.objects.filter(pk=run.jd_version_id, record_id=run.job_id, record__user=user)
        .select_related("record")
        .first()
    )
    if not job_version:
        return (
            MatchRun.Status.INVALID,
            "job_deleted",
            "原岗位或 JD 版本已删除，旧结果已失效。请重新选择岗位后运行。",
        )
    job = job_version.record
    if job.source:
        if not allowed(job.source, "display", "store", "analysis"):
            return (
                MatchRun.Status.INVALID,
                "permission_unavailable",
                "岗位来源许可已暂停或失效，旧结果不再可用。请在许可恢复后重跑。",
            )
        job_status = freshness(job)
        if job_status in ("已过期", "核验已失效"):
            return (
                MatchRun.Status.EXPIRED,
                "job_expired",
                "岗位快照已过期或核验失效，旧结果不可继续使用。请核对当前版本后重跑。",
            )
        if job_status != "已核验":
            return (
                MatchRun.Status.INVALID,
                "job_unavailable",
                "岗位当前不可用，旧结果已失效。请重新选择岗位后运行。",
            )
    latest_job = job.versions.order_by("-number").values_list("pk", flat=True).first()
    if latest_job != run.jd_version_id:
        return (
            MatchRun.Status.NEEDS_RERUN,
            "jd_changed",
            "岗位 JD 已更新到新版本，旧结果已失效。请重新选择并分析。",
        )
    resume = (
        ResumeVersion.objects.filter(pk=run.resume_version_id, record__user=user)
        .select_related("record")
        .first()
    )
    if not resume:
        return (
            MatchRun.Status.INVALID,
            "resume_deleted",
            "目标简历版本已删除，旧结果已失效。请重新选择简历后运行。",
        )
    latest_resume = resume.record.versions.order_by("-number").values_list("pk", flat=True).first()
    if latest_resume != run.resume_version_id:
        return (
            MatchRun.Status.NEEDS_RERUN,
            "resume_changed",
            "目标简历已更新到新版本，旧结果已失效。请重新选择并分析。",
        )
    try:
        selected = get_selected_facts(user, run.resume_version_id, run.jd_version_id)
    except Http404:
        return (
            MatchRun.Status.INVALID,
            "facts_unavailable",
            "相关岗位、简历或事实当前不可用，旧结果已失效。请重新核对后运行。",
        )
    selected_ids = {fact["fact_version_id"] for fact in selected}
    if selected_ids != set(run.fact_version_ids):
        return (
            MatchRun.Status.NEEDS_RERUN,
            "selection_changed",
            "已选用事实、确认状态或选择已变化，旧结果已失效。请重新核对后运行。",
        )
    return (
        MatchRun.Status.INVALID,
        "input_unavailable",
        "所选输入已不可用，旧结果已失效。请重新核对当前版本后运行。",
    )


def revalidate_run(user, run):
    """Never expose stored report content unless every binding and consent check still passes."""
    if run.user_id != user.pk:
        raise Http404
    if run.status == MatchRun.Status.PROCESSING:
        if run.started_at + PROCESSING_TIMEOUT <= timezone.now():
            MatchRun.objects.filter(pk=run.pk, status=MatchRun.Status.PROCESSING).update(
                status=MatchRun.Status.FAILED,
                error_code="interrupted",
                error_message="本次分析未正常完成，未保存结果。请重试。",
                finished_at=timezone.now(),
            )
            run.refresh_from_db()
        return RunState(run, run.status, None, run.error_code)
    if run.status != MatchRun.Status.SUCCEEDED:
        return RunState(run, run.status, None, run.error_code)

    selection = selection_for_run(run)
    try:
        inputs = read_inputs(
            user,
            selection,
            expected=Binding(user.pk, selection),
        )
    except InputUnavailable:
        status, code, message = _classify_unavailable(user, run)
        return _invalidate(run, status, code, message)

    config = active_config(user)
    if not config:
        return _invalidate(
            run,
            MatchRun.Status.INVALID,
            "model_unavailable",
            "模型已停用或配置已移除，旧结果已失效。请重新启用模型并运行。",
        )
    if consent_scope(inputs, config) != run.consent_scope:
        return _invalidate(
            run,
            MatchRun.Status.INVALID,
            "authorization_changed",
            "模型接收方或授权范围已变化，旧结果已失效。请重新授权后运行。",
        )
    if not active_consent(user, run.consent_scope):
        return _invalidate(
            run,
            MatchRun.Status.INVALID,
            "consent_revoked",
            "岗位匹配授权已撤回，旧结果不再展示。重新授权后可重跑。",
        )

    selected_fact_ids = {fact["fact_version_id"] for fact in inputs.facts}
    stored_items = list(run.items.prefetch_related("evidence"))
    if not stored_items:
        return _invalidate(
            run,
            MatchRun.Status.INVALID,
            "report_incomplete",
            "结果内容不完整，旧结果不再展示。请重新分析。",
        )
    for item in stored_items:
        if item.jd_quote not in inputs.job["text"]:
            return _invalidate(
                run,
                MatchRun.Status.NEEDS_RERUN,
                "jd_changed",
                "岗位原句已无法对应当前 JD 版本，请重新分析。",
            )
        for evidence in item.evidence.all():
            if evidence.fact_version_pk not in selected_fact_ids:
                return _invalidate(
                    run,
                    MatchRun.Status.NEEDS_RERUN,
                    "selection_changed",
                    "证据引用的事实版本已不在当前选用范围，请重新核对后分析。",
                )
            if evidence.resume_quote and evidence.resume_quote not in inputs.resume_text:
                return _invalidate(
                    run,
                    MatchRun.Status.INVALID,
                    "quote_unavailable",
                    "简历原文已无法对应，旧结果不再展示。请重新分析。",
                )
    return RunState(run, MatchRun.Status.SUCCEEDED, inputs, "")


def get_run(user, run_id):
    run = get_object_or_404(MatchRun, user=user, pk=run_id)
    return run, revalidate_run(user, run)


def retry_run(user, run_id, *, provider_factory=None):
    run = get_object_or_404(MatchRun, user=user, pk=run_id)
    if run.status == MatchRun.Status.PROCESSING:
        state = revalidate_run(user, run)
        if state.status == MatchRun.Status.PROCESSING:
            return state.run
        run = state.run
    selection = selection_for_run(run)
    return start_run(
        user,
        selection,
        consent=False,
        expected_scope=run.consent_scope,
        provider_factory=provider_factory,
    )


def previous_valid_run(user, run):
    selection = selection_for_run(run)
    candidates = MatchRun.objects.filter(
        user=user,
        pk__lt=run.pk,
        job_id=run.job_id,
        jd_version_id=run.jd_version_id,
        resume_version_id=run.resume_version_id,
        selection_hash=selection_hash(user.pk, selection),
        consent_scope=run.consent_scope,
        status=MatchRun.Status.SUCCEEDED,
    ).order_by("-pk")[:5]
    for candidate in candidates:
        state = revalidate_run(user, candidate)
        if state.valid:
            return state.run
    return None


def _valid_state_or_error(user, run_id):
    run, state = get_run(user, run_id)
    if not state.valid:
        raise QuestionError("当前结果已失效，不能继续基于旧结果操作。请重新分析。")
    return run, state


def answer_question(user, run_id, question_id, category, answer):
    run, state = _valid_state_or_error(user, run_id)
    if category not in Category.values:
        raise QuestionError("请选择有效的事实类别。")
    if not isinstance(answer, str) or "\x00" in answer:
        raise QuestionError("请填写有效回答。")
    answer = answer.strip()
    if not answer:
        raise QuestionError("请填写有效回答。")
    if len(answer) > 4000:
        raise QuestionError("单条回答最多 4000 字，请精简后重试。")
    resume = get_object_or_404(
        ResumeVersion,
        pk=run.resume_version_id,
        record__user=user,
    )
    with transaction.atomic():
        lock_owner(user.pk)
        _valid_state_or_error(user, run_id)
        question = get_object_or_404(
            FollowUpQuestion.objects.select_for_update(),
            pk=question_id,
            run=run,
        )
        if FollowUpAnswer.objects.filter(question=question).exists():
            raise QuestionError("该问题已保存回答，请核对草稿，避免重复创建。")
        fact = Fact.objects.create(source=resume, origin="manual")
        draft = append_version(fact, category, answer, action="create")
        saved = FollowUpAnswer.objects.create(
            question=question,
            answer=answer,
            fact=fact,
            fact_pk=fact.pk,
            fact_version=draft,
            draft_version_pk=draft.pk,
        )
        question.status = FollowUpQuestion.Status.ANSWERED
        question.save(update_fields=["status"])
    return saved


def skip_question(user, run_id, question_id):
    run, _ = _valid_state_or_error(user, run_id)
    question = get_object_or_404(FollowUpQuestion, pk=question_id, run=run)
    if FollowUpAnswer.objects.filter(question=question).exists():
        raise QuestionError("已回答的问题不会丢失，可继续确认或修改草稿。")
    if question.status != FollowUpQuestion.Status.SKIPPED:
        question.status = FollowUpQuestion.Status.SKIPPED
        question.save(update_fields=["status"])
    return question


def skip_all_questions(user, run_id):
    run, _ = _valid_state_or_error(user, run_id)
    return FollowUpQuestion.objects.filter(
        run=run,
        status=FollowUpQuestion.Status.OPEN,
        answer__isnull=True,
    ).update(status=FollowUpQuestion.Status.SKIPPED)


def confirm_answer(user, run_id, question_id, version_id):
    run, _ = _valid_state_or_error(user, run_id)
    question = get_object_or_404(FollowUpQuestion, pk=question_id, run=run)
    answer = FollowUpAnswer.objects.filter(question=question).select_related("fact").first()
    if not answer or not answer.fact:
        raise QuestionError("找不到对应的待确认草稿，请到个人档案核对。")
    fact = answer.fact
    if fact.source.record.user_id != user.pk:
        raise Http404
    current = fact.versions.first()
    if not current:
        raise QuestionError("草稿版本不存在，请到个人档案核对。")
    if current.pk != version_id:
        raise QuestionError("草稿已有新版本，请刷新后核对。")
    if current.confirmed_at:
        return current
    try:
        change_fact(user, fact.pk, current.pk, "confirm", {})
    except (StaleVersion, Http404):
        raise QuestionError("草稿状态已变化，请刷新后核对。") from None
    return fact.versions.first()


def select_answer(user, run_id, question_id):
    run, _ = _valid_state_or_error(user, run_id)
    question = get_object_or_404(FollowUpQuestion, pk=question_id, run=run)
    answer = FollowUpAnswer.objects.filter(question=question).select_related("fact").first()
    if not answer or not answer.fact:
        raise QuestionError("找不到对应的新事实，请到个人档案核对。")
    fact = answer.fact
    current = fact.versions.first()
    if not current or not current.confirmed_at:
        raise QuestionError("请先确认草稿成为新事实，再选用到当前岗位。")
    try:
        change_fact(
            user,
            fact.pk,
            current.pk,
            "select",
            {"resume": run.resume_version_id, "jd": run.jd_version_id},
        )
    except (StaleVersion, Http404):
        raise QuestionError("岗位或简历版本已变化，请重新核对当前版本。") from None
    MatchRun.objects.filter(
        pk=run.pk,
        status=MatchRun.Status.SUCCEEDED,
    ).update(
        status=MatchRun.Status.NEEDS_RERUN,
        error_code="selection_changed",
        error_message="新事实已选用到当前岗位，旧结果已失效。请重新授权并分析。",
    )
    run.refresh_from_db()
    return run


def correct_item(user, run_id, item_id, kind):
    run, _ = _valid_state_or_error(user, run_id)
    if kind not in dict(MatchItem.KIND_CHOICES):
        raise QuestionError("请选择有效的要求类型。")
    item = get_object_or_404(MatchItem, pk=item_id, run=run)
    item.kind = kind
    item.corrected_at = None if kind == item.model_kind else timezone.now()
    item.save(update_fields=["kind", "corrected_at"])
    return item


def answer_state(user, answer):
    """Return a fresh, account-scoped view of the draft/confirmed fact linked to an answer."""
    if not answer.fact_id:
        return {
            "fact": None,
            "current": None,
            "confirmed": False,
            "selected": False,
        }
    fact = Fact.objects.filter(
        pk=answer.fact_id,
        source__record__user=user,
    ).prefetch_related("versions").first()
    if not fact:
        return {
            "fact": None,
            "current": None,
            "confirmed": False,
            "selected": False,
        }
    current = fact.versions.first()
    selected = bool(
        current
        and FactSelection.objects.filter(
            version=current,
            jd_id=answer.question.run.jd_version_id,
            resume_id=answer.question.run.resume_version_id,
            resume__record__user=user,
            jd__record__user=user,
        ).exists()
    )
    return {
        "fact": fact,
        "current": current,
        "confirmed": bool(current and current.confirmed_at),
        "selected": selected,
    }


__all__ = [
    "AuthorizationChanged",
    "ConsentRequired",
    "MatchConsent",
    "MatchRun",
    "MatchUnavailable",
    "ModelUnavailable",
    "QuestionError",
    "RunState",
    "answer_question",
    "answer_state",
    "confirm_answer",
    "correct_item",
    "get_run",
    "open_selection",
    "previous_valid_run",
    "retry_run",
    "revoke_consents",
    "revalidate_run",
    "select_answer",
    "selection_for_run",
    "skip_all_questions",
    "skip_question",
    "start_run",
]
