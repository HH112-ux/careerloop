import secrets
from collections import Counter

from django.contrib import messages
from django.db import DatabaseError, transaction
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.utils.crypto import constant_time_compare
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from retention.files import work_for
from .approvals import ApprovalError, grant_approval
from .blocks import normalize_newlines
from .final_review import inspect_review, locked_draft
from .models import RewriteDraft
from .pdf import ExportError, render_pdf
from .services import RewriteConflict, RewriteValidationError, edit_draft_text


@never_cache
@require_GET
def versions(request):
    groups = {}
    for draft in RewriteDraft.objects.filter(user=request.user, source_run__isnull=False):
        with transaction.atomic():
            row = inspect_review(request.user, locked_draft(request.user, draft.pk))
        group = groups.setdefault(draft.job_id, {"id": draft.job_id, "rows": []})
        if row.state.job:
            group["job"] = row.state.job
        group["rows"].append(row)
    return render(request, "rewriting/versions.html", {"kind": "rewriting", "groups": groups.values()})


def _submit(user, review, data):
    draft = review.draft
    if not review.visible or not constant_time_compare(data.get("snapshot", ""), review.token):
        raise ApprovalError("页面版本已变化，请刷新后核对最新内容。")
    stored_body = normalize_newlines(draft.body_text)
    body = normalize_newlines(data.get("body", ""))
    if data.get("action") == "save" and review.editable:
        expected = str(review.approval.pk) if review.approval else ""
        if data.get("approval", "") != expected:
            raise ApprovalError("审批状态已变化，请刷新后重新编辑。")
        if not body.strip() or body == stored_body or len(body) > 100000 or "\x00" in body:
            raise ApprovalError("请输入有变化的非空正文，最多 10 万字。")
        # Permit reordering, deletion and verbatim additions from selected facts.
        # New paraphrases go through M5's proposal review.
        remaining = Counter(stored_body.split("\n"))
        confirmed = {
            normalize_newlines(f["text"]).strip()
            for f in review.state.selected_facts
        }
        for line in body.split("\n"):
            if remaining[line]:
                remaining[line] -= 1
            elif line.strip() and line.strip() not in confirmed:
                raise ApprovalError("新段落需使用已选确认事实原文。要调整表达，请返回逐项审核。")
        edit_draft_text(user, draft.pk, body, expected_body_version=draft.body_version,
                        request_token=secrets.token_hex(16))
        return "正文与顺序已保存，请重新核对并终审。"
    if (data.get("action") != "confirm" or data.get("confirm") != "yes"
            or (review.warnings and data.get("acknowledge") != "yes")):
        raise ApprovalError("请明确确认当前版本及列出的岗位冲突。")
    if review.blockers or body != stored_body:
        raise ApprovalError("请处理阻断项并保存正文后重新终审。")
    if not review.approval:
        grant_approval(user, draft.pk, expected_body_version=draft.body_version,
                       expected_content_hash=draft.content_hash, review=review)
    return "已确认本版正文与顺序，可以下载 PDF。"


@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def final(request, pk):
    error = ""
    try:
        with transaction.atomic():
            review = inspect_review(request.user, locked_draft(request.user, pk))
            if request.method == "POST":
                try:
                    result = _submit(request.user, review, request.POST)
                except (ApprovalError, RewriteConflict, RewriteValidationError) as exc:
                    error = exc.message
                else:
                    messages.success(request, result)
                    return redirect("rewriting:final", pk)
    except DatabaseError:
        return HttpResponse("版本正在更新，请刷新后重试。", status=409)
    saved_body = normalize_newlines(review.draft.body_text)
    submitted_body = normalize_newlines(request.POST.get("body", saved_body))
    return render(request, "rewriting/final.html", {
        "kind": "rewriting", "review": review, "draft": review.draft, "error": error,
        "saved_body": saved_body,
        "body": submitted_body
        if error and review.editable and request.POST.get("snapshot") == review.token
        else saved_body,
    }, status=409 if error else 200)


@never_cache
@sensitive_post_parameters()
@require_POST
def download(request, pk, approval_id):
    def checked_review():
        review = inspect_review(request.user, locked_draft(request.user, pk))
        if (review.approval and review.approval.pk == approval_id
                and constant_time_compare(request.POST.get("snapshot", ""), review.token)
                and normalize_newlines(request.POST.get("body", ""))
                == normalize_newlines(review.draft.body_text)):
            return review

    try:
        with transaction.atomic():
            before = checked_review()
        if before:
            # No database locks during Chromium work. Only hand off the bytes
            # after re-reading all dependencies under fresh locks.
            with work_for(request.user.pk, "draft", pk):
                data = render_pdf(normalize_newlines(before.draft.body_text))
            with transaction.atomic():
                after = checked_review()
                if after and before.digest == after.digest:
                    response = HttpResponse(data, content_type="application/pdf")
                    response["Content-Disposition"] = (
                        f'attachment; filename="resume-{pk}-v{after.draft.body_version}-{approval_id}.pdf"'
                    )
                    return response
    except ExportError:
        messages.error(request, "PDF 渲染或文字校验失败。请检查字体与字符支持后重试，原审批不会因导出失败而撤销。")
        return redirect("rewriting:final", pk)
    except DatabaseError:
        pass
    messages.error(request, "版本已变化或有未保存编辑，未交付文件。请核对最新正文与审批。")
    return redirect("rewriting:final", pk)
