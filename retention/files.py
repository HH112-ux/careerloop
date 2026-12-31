"""Private temporary workspaces, scoped even when two accounts render at once."""
from contextlib import contextmanager
from contextvars import ContextVar
import shutil
import tempfile

from django.conf import settings
from django.db import transaction
from django.shortcuts import get_object_or_404

from workspace.models import Resume, SourceRun
from .lifecycle import active, check_draft, lock_owner

_work = ContextVar("private_work", default=None)


@contextmanager
def work_for(owner, kind, pk):
    token = _work.set((owner, kind, pk))
    try:
        yield
    finally:
        _work.reset(token)


@contextmanager
def temporary_work():
    scope = _work.get()
    parent = settings.PRIVATE_DIR / "work"
    with transaction.atomic():
        if scope:
            owner, kind, pk = scope
            user = lock_owner(owner)
            if kind == "draft":
                check_draft(user, get_object_or_404(active(owner, kind), pk=pk))
            else:
                get_object_or_404(SourceRun, pk=pk, intent__user=user)
            parent = parent / str(owner) / f"{kind}-{pk}"
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        workspace = tempfile.TemporaryDirectory(dir=parent)
    with workspace as directory:
        yield directory


def remove_files(receipt):
    pending = []
    storage = Resume._meta.get_field("original").storage
    for item in receipt.pending_files:
        try:
            if item.startswith("pdf/"):
                name = item[4:]
                if not Resume.objects.filter(original=name).exists():
                    storage.delete(name)
            else:
                path = settings.PRIVATE_DIR / "work" / str(receipt.owner_id)
                if item != "account":
                    path = path / item
                if path.exists():
                    shutil.rmtree(path)
        except OSError:
            pending.append(item)
    receipt.pending_files = pending
    receipt.save(update_fields=["pending_files"])
    return not pending
