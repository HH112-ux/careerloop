"""Build and execute the same owner-scoped dependency plan under a user lock."""
import json
from collections import defaultdict

from django.contrib.sessions.models import Session
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from facts.models import Fact, FactVersion, ParseConsent, Selection
from matching.models import FollowUpAnswer, MatchConsent, MatchRun
from rewriting.blocks import content_hash, render_blocks
from rewriting.models import RewriteApproval, RewriteConsent, RewriteDraft
from workspace.models import Job, ModelConfig, Resume, SearchIntent, SourceRun

from .files import remove_files
from .lifecycle import LIFETIME, WINDOW, lock_owner, owned
from .lineage import Fragments, legacy_impact, trace
from .models import Archive, Deletion, Reminder


class StaleImpact(Exception):
    pass


def ids(rows):
    return sorted(set(rows.values_list("pk", flat=True)))


def _redact(draft, versions, phrases, lines, erase_source):
    """Track accepted paraphrases by evidence, operation ID and moved wording."""
    refs = defaultdict(set)
    moved = defaultdict(set)
    for proposal in draft.proposals.filter(status__in=["accepted", "needs_review"]).prefetch_related(
        "evidence", "decisions"
    ):
        if proposal.kind not in ("modify", "add"):
            continue
        key = proposal.target_block_id or f"ins-{proposal.pk}"
        refs[key].update(e.fact_version_pk for e in proposal.evidence.all())
        for decision in proposal.decisions.all():
            effect = decision.effect
            text = effect.get("after_text") or effect.get("applied_text")
            if text:
                moved[text.strip()].add(key)
    # A combined rewrite can be removed while preserving an independently
    # supported, verbatim baseline sentence at that position.
    safe = {text.strip(): pk for pk, text in FactVersion.objects.filter(
        pk__in=set(draft.fact_version_ids) - versions, fact__source__record__user_id=draft.user_id,
        confirmed_at__isnull=False,
    ).values_list("pk", "text") if text.strip()}
    baseline = {f"b{n}": line for n, line in enumerate(draft.baseline_text.splitlines(), 1)}
    removed, kept, restored = [], [], []
    for position, block in enumerate(draft.blocks, 1):
        text = block["text"].strip()
        keys = moved[text] | {block["id"]}
        dependencies = set(block.get("retained_refs", []))
        for key in keys:
            dependencies.update(refs[key])
        if (dependencies & versions or keys & lines or phrases.matches(text)
                or (erase_source and not any(k.startswith("ins-") for k in keys))):
            removed.append(position)
            original = baseline.get(block["id"], "").strip()
            if (not erase_source and dependencies & versions and not keys & lines
                    and original in safe and not phrases.matches(original)):
                kept.append({"id": block["id"], "revision": block["revision"] + 1,
                             "text": original, "retained_refs": [safe[original]]})
                restored.append(position)
        else:
            # Never keep _ops: even unchanged blocks may carry old wording.
            kept.append({"id": block["id"], "revision": block["revision"], "text": block["text"],
                         "retained_refs": sorted(dependencies)})
    return kept, removed, restored


class Plan:
    def __init__(self, user, kind, pk, *, repair=None):
        self.user, self.kind, self.pk = user, kind, pk
        owner = user.pk
        account = kind == "account"
        self.graph = None
        self.repair = repair
        self.target = None if repair else user if account else get_object_or_404(owned(owner, kind), pk=pk)
        self.resources = {f"{kind}:{pk}"}
        self.files = []
        self.redactions = {}
        self.split_history = []
        self.remaining = {}
        versions, phrases = set(), Fragments([])
        resumes = owned(owner, "resume")
        facts = owned(owner, "fact")
        drafts = owned(owner, "draft")
        runs = MatchRun.objects.filter(user=user)
        consents = MatchConsent.objects.filter(user=user)
        refs = Selection.objects.filter(version__fact__source__record__user=user)
        revisions = set()
        lines = defaultdict(set)
        if account:
            self.files.append("account")
            self.resources.update(f"{k}:{i}" for k in ("resume", "fact", "draft")
                                  for i in ids(owned(owner, k)))
        elif kind == "resume":
            resumes = resumes.filter(pk=pk)
            revisions.update(ids(self.target.versions))
            refs = refs.filter(resume_id__in=revisions)
            facts = facts.filter(source_id__in=revisions)
        elif kind == "fact":
            graph = legacy_impact(repair) if repair else trace(self.target)
            self.graph = graph
            facts = facts.filter(pk__in=graph.deleted)
            self.split_history = sorted(graph.history)
            self.resources.update(f"fact:{i}" for i in graph.related | graph.deleted)
            versions, phrases = graph.versions, graph.fragments
            refs = refs.filter(version_id__in=versions)
            lines, self.redactions = graph.lines, graph.redactions
            revisions.update(self.redactions)
            resumes = resumes.none()
            if self.redactions:
                record_id = self.target.source.record_id
                resumes = owned(owner, "resume").filter(pk=record_id)
                self.resources.add(f"resume:{record_id}")
        else:
            resumes, facts, refs = resumes.none(), facts.none(), refs.none()

        for row in resumes.exclude(original=""):
            self.files.append("pdf/" + row.original.name)
        if not account:
            def linked(row):
                if kind == "draft":
                    return row.selection_hash == self.target.selection_hash
                return row.resume_version_id in revisions or bool(versions.intersection(row.fact_version_ids))

            run_ids = {r.pk for r in runs if linked(r)}
            consent_ids = {c.pk for c in consents if linked(c)}
            if kind == "fact":
                run_ids.update(runs.filter(items__evidence__fact_version_pk__in=versions)
                               .values_list("pk", flat=True))
            if versions:
                run_ids.update(c.match_run_id for c in RewriteConsent.objects.filter(user=user)
                               if versions.intersection(c.fact_version_ids))
            runs = runs.filter(pk__in=run_ids)
            consents = consents.filter(pk__in=consent_ids)
            if kind == "draft":
                drafts = drafts.filter(pk=pk)
            else:
                draft_ids = {d.pk for d in drafts if linked(d) or d.source_run_id in run_ids}
                draft_ids.update(drafts.filter(
                    Q(proposals__evidence__fact_version_pk__in=versions)
                    | Q(generations__match_run_id__in=run_ids)
                ).values_list("pk", flat=True))
                if versions:
                    draft_ids.update(a.draft_id for a in RewriteApproval.objects.filter(user=user)
                                     if versions.intersection(a.fact_version_ids))
                drafts = drafts.filter(pk__in=draft_ids)
        self.runs, self.consents, self.drafts = runs, consents, drafts
        self.revisions = revisions
        self.versions = versions
        rows = []
        for draft in drafts.order_by("pk"):
            self.resources.add(f"draft:{draft.pk}")
            if not account:
                self.files.append(f"draft-{draft.pk}")
            restored = []
            removed = list(range(1, len(draft.blocks) + 1))
            if kind in ("resume", "fact"):
                kept, removed, restored = _redact(
                    draft, versions, phrases, lines[draft.resume_version_id], kind == "resume",
                )
                self.remaining[draft.pk] = kept
            rows.append({
                "id": draft.pk, "job_id": draft.job_id, "jd_version_id": draft.jd_version_id,
                "body_version": draft.body_version, "removed_positions": removed,
                "restored_positions": restored,
                "action": "review" if draft.pk in self.remaining else "delete",
                "approval_ids": ids(draft.approvals.filter(status="valid")),
                "proposal_ids": ids(draft.proposals), "generation_ids": ids(draft.generations),
            })
        self.impact = {
            "kind": kind, "id": pk, "drafts": rows, "resume_ids": ids(resumes),
            "resume_version_ids": sorted(revisions) if not account else sorted(
                resumes.values_list("versions__id", flat=True).exclude(versions__isnull=True)),
            "source_blocks": {str(k): sorted(v) for k, v in lines.items() if v},
            "fact_ids": ids(facts), "retain_facts": kind == "resume",
            "split_history_ids": self.split_history,
            "related_fact_ids": sorted(self.graph.related) if self.graph else [],
            "revised_fact_ids": sorted(self.graph.replacements) if self.graph else [],
            "selection_ids": ids(refs), "report_ids": ids(runs),
            "job_ids": ids(Job.objects.filter(user=user)) if account else sorted(
                {row["job_id"] for row in rows} | set(runs.values_list("job_id", flat=True))
                | set(refs.values_list("jd__record_id", flat=True))),
            "pdf_count": sum(f.startswith("pdf/") for f in self.files),
            "task_ids": ids(SourceRun.objects.filter(intent__user=user)) if account else [],
            "parse_consent_ids": ids(ParseConsent.objects.filter(source__record__user=user)
                                     if account else ParseConsent.objects.filter(source_id__in=revisions)),
            "match_consent_ids": ids(consents),
            "rewrite_consent_ids": ids(RewriteConsent.objects.filter(user=user, match_run__in=runs)),
            "intent_ids": ids(SearchIntent.objects.filter(user=user)) if account else [],
            "remove_model_config": account and ModelConfig.objects.filter(user=user).exists(),
            "account_access_revoked": account,
        }
        payload = [owner, self.impact, sorted(self.versions),
                   self.graph.lineage if self.graph else {},
                   str(getattr(self.target, "last_used_at", ""))]
        self.token = salted_hmac("retention.confirm", json.dumps(payload, sort_keys=True),
                                 algorithm="sha256").hexdigest()

    def _detach(self, draft):
        draft.approvals.update(status=RewriteApproval.Status.INVALIDATED, invalidated_at=timezone.now(),
                               invalidation_reason="deleted_input", fact_fingerprints={}, fact_version_ids=[],
                               final_hash="")
        draft.proposals.all().delete()
        draft.hints.all().delete()
        draft.generations.all().delete()
        draft.events.all().delete()
        draft.source_run = None
        draft.state = RewriteDraft.State.NEEDS_REVIEW
        draft.blocks = self.remaining[draft.pk]
        draft.body_text = render_blocks(draft.blocks)
        draft.baseline_text = ""
        draft.fact_version_ids = sorted(set(draft.fact_version_ids) - self.versions)
        draft.body_version += 1
        draft.content_hash, draft.body_hash, draft.order_hash = content_hash(draft.body_text, draft.blocks)
        # A stale M5 form must never rebind to this redacted draft.
        draft.selection_hash = f"detached-{draft.pk}"
        draft.save()

    def apply(self, now, reason):
        user, kind = self.user, self.kind
        owner = user.pk
        if self.repair:
            receipt = self.repair
            receipt.affected = sorted(set(receipt.affected) | self.resources)
            receipt.pending_files = sorted(set(receipt.pending_files) | set(self.files))
            # Some contaminated archives may have been taken *after* the
            # incomplete deletion, even after its original purge completed.
            snapshots = Archive.objects.filter(owner_id=owner)
            receipt.lineage = {
                "links": self.graph.links,
                "snapshots": [s.pk.hex for s in snapshots if self.resources.intersection(s.resources)],
            }
            if receipt.lineage["snapshots"]:
                receipt.purged_at = None
            receipt.save(update_fields=["lineage", "affected", "pending_files", "purged_at"])
        else:
            receipt = Deletion.objects.create(
                owner_id=owner, kind=kind, resource_id=self.pk, deleted_at=now, reason=reason,
                purge_by=now + WINDOW, affected=sorted(self.resources), pending_files=self.files,
                lineage=self.graph.lineage if self.graph else {},
            )
        reminders = Reminder.objects.filter(owner_id=owner)
        if kind == "account":
            reminders.delete()
            for session in Session.objects.all().iterator():
                if session.get_decoded().get("_auth_user_id") == str(owner):
                    session.delete()
            self.drafts.delete()  # Release PROTECT edges before collecting the account.
            user.delete()
            return receipt
        reminders.filter(kind=kind, resource_id=self.pk).delete()
        if kind == "draft":
            self.drafts.delete()
        else:
            for draft in self.drafts.select_for_update():
                self._detach(draft)
        RewriteConsent.objects.filter(user=user, match_run__in=self.runs).delete()
        self.runs.delete()
        self.consents.delete()
        ParseConsent.objects.filter(source_id__in=self.revisions).delete()
        if kind == "resume":
            Selection.objects.filter(resume_id__in=self.revisions).delete()
            if not self.impact["fact_ids"]:
                self.target.delete()
            else:
                # Facts keep independent clocks and an opaque provenance ID only.
                self.target.versions.update(text="")
                Resume.objects.filter(pk=self.pk).update(erased=True, original="", title="来源已清除")
                Fact.objects.filter(source_id__in=self.revisions).update(line=None)
        elif kind == "fact":
            FollowUpAnswer.objects.filter(
                Q(fact_pk__in=self.graph.deleted) | Q(draft_version_pk__in=self.split_history)
                | Q(fact_version_id__in=self.versions), question__run__user=user,
            ).delete()
            source = self.target.source.record if self.target else None
            if self.redactions:
                for version_id, text in self.redactions.items():
                    source.versions.filter(pk=version_id).update(text=text)
                Resume.objects.filter(pk=source.pk).update(original="", title="已清理原稿")
                latest = source.versions.first()
                # Old editor forms carry the last number and cannot restore the removed line.
                if latest.pk in self.redactions:
                    clone = source.versions.create(number=latest.number + 1, text=latest.text)
                    receipt.lineage["clone"] = clone.pk
                    receipt.save(update_fields=["lineage"])
            reminders.filter(kind="fact", resource_id__in=self.graph.deleted).delete()
            self.graph.apply()
            if source and source.erased and not Fact.objects.filter(source__record=source).exists():
                source.delete()
        return receipt


def reconcile_pending(owner_id):
    if Deletion.objects.filter(owner_id=owner_id, kind="fact", lineage__isnull=True).exists():
        with transaction.atomic():
            reconcile(lock_owner(owner_id))


def reconcile(user):
    """Called with the owner locked, before an old receipt can be trusted."""
    receipts = Deletion.objects.select_for_update().filter(
        owner_id=user.pk, kind="fact", lineage__isnull=True,
    ).order_by("pk")
    for receipt in receipts:
        plan = Plan(user, "fact", receipt.resource_id, repair=receipt)
        plan.apply(timezone.now(), "repair")


def erase(owner_id, kind, pk, *, token=None, expired=False, now=None):
    with transaction.atomic():
        user = lock_owner(owner_id)
        reconcile(user)
        receipt = Deletion.objects.filter(owner_id=owner_id, kind=kind, resource_id=pk).first()
        if not receipt:
            now = now or timezone.now()
            plan = Plan(user, kind, pk)
            if expired:
                if plan.target.last_used_at + LIFETIME > now:
                    return None
            elif not token or not constant_time_compare(token, plan.token):
                raise StaleImpact
            receipt = plan.apply(now, "expired" if expired else "confirmed")
    if receipt.pending_files:
        remove_files(receipt)
    return receipt
