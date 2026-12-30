"""Local recovery provider. The live control ledger is never part of a restore."""
import base64
import json
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
import sqlite3
import tempfile

from cryptography.fernet import Fernet
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac

from .deletion import Plan, reconcile
from .lifecycle import KINDS, LIFETIME, active, due, lock_owner
from .models import Archive, Deletion


def path_for(snapshot):
    return settings.RETENTION_ARCHIVE_DIR / f"{snapshot.pk.hex}.archive"


def _cipher():
    key = salted_hmac("retention.archive", "v1", algorithm="sha256").digest()
    return Fernet(base64.urlsafe_b64encode(key))


def blocked_resources(user, now):
    blocked = set()
    for kind, pk in due(user.pk, now):
        blocked.update(Plan(user, kind, pk).resources)
    return blocked


def _serialize(kind, item):
    row = {"expiry": (item.last_used_at + LIFETIME).isoformat()}
    if kind == "resume":
        row["title"] = item.title
        row["versions"] = list(item.versions.values("id", "number", "text"))
        if item.original:
            with item.original.open("rb") as original:
                row["pdf"] = base64.b64encode(original.read()).decode()
    elif kind == "fact":
        row["versions"] = list(item.versions.values("id", "number", "category", "text"))
    else:
        row.update(body=item.body_text, version=item.body_version, state="needs_review")
    return row


def capture(owner_id):
    with transaction.atomic():
        user = lock_owner(owner_id)
        reconcile(user)
        now = timezone.now()
        blocked = blocked_resources(user, now)
        rows = {}
        for kind in KINDS:
            for item in active(owner_id, kind, now):
                key = f"{kind}:{item.pk}"
                if key not in blocked:
                    rows[key] = _serialize(kind, item)
        watermark = Deletion.objects.filter(owner_id=owner_id).order_by("-pk").values_list(
            "pk", flat=True).first() or 0
        snapshot = Archive.objects.create(owner_id=owner_id, resources=sorted(rows), watermark=watermark)
        path = path_for(snapshot)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        payload = json.dumps([snapshot.pk.hex, owner_id, watermark, rows]).encode()
        with tempfile.NamedTemporaryFile(dir=path.parent) as tmp:
            tmp.write(_cipher().encrypt(payload))
            tmp.flush()
            # Link into place without overwriting an unrelated file.
            path.hardlink_to(tmp.name)
    return snapshot


def _revoked(snapshot, receipt):
    if snapshot.pk.hex in (receipt.lineage or {}).get("snapshots", []):
        return True
    return (receipt.pk > snapshot.watermark and
            (receipt.kind == "account" or bool(set(snapshot.resources).intersection(receipt.affected))))


@transaction.atomic
def purge(receipt_id, now):
    receipt = Deletion.objects.select_for_update().get(pk=receipt_id)
    if receipt.purged_at:
        return 0
    count = 0
    for snapshot in Archive.objects.select_for_update().filter(owner_id=receipt.owner_id).order_by("pk"):
        if _revoked(snapshot, receipt):
            path_for(snapshot).unlink(missing_ok=True)
            snapshot.delete()
            count += 1
    receipt.purged_at = now
    receipt.save(update_fields=["purged_at"])
    return count


@contextmanager
def restored(snapshot_id):
    """Restore only to an isolated temporary SQLite staging area, never a live DB."""
    with transaction.atomic(), tempfile.TemporaryDirectory() as root:
        snapshot = Archive.objects.get(pk=snapshot_id)
        ledger = Deletion.objects.filter(owner_id=snapshot.owner_id)
        closed = ledger.filter(kind="account").exists()
        user = None if closed else lock_owner(snapshot.owner_id)
        if user:
            reconcile(user)
        snapshot = Archive.objects.select_for_update().get(pk=snapshot_id)
        key, owner, watermark, rows = json.loads(_cipher().decrypt(path_for(snapshot).read_bytes()))
        if (key, owner, watermark, sorted(rows)) != (
            snapshot.pk.hex, snapshot.owner_id, snapshot.watermark, snapshot.resources
        ):
            raise ValueError("归档与当前控制记录不符")
        now = timezone.now()
        blocked = set(rows) if closed else blocked_resources(user, now)
        for receipt in ledger:
            if _revoked(snapshot, receipt):
                blocked.update(receipt.affected)
        root = Path(root)
        db = sqlite3.connect(root / "recovered.sqlite3")
        try:
            db.execute("CREATE TABLE resources (key TEXT PRIMARY KEY, payload TEXT NOT NULL)")
            for name, row in rows.items():
                if name in blocked or datetime.fromisoformat(row["expiry"]) <= now:
                    continue
                kind, pk = name.split(":")
                live = active(owner, kind, now).filter(pk=int(pk)).first()
                if not live:
                    continue
                if kind == "fact":
                    # Immutable IDs alone cannot vouch for an old snapshot:
                    # earlier tombstones may omit a scrubbed ancestor.
                    current = dict(live.versions.values_list("pk", "text"))
                    if any(current.get(v["id"]) != v["text"] for v in row["versions"]):
                        continue
                if pdf := row.pop("pdf", None):
                    (root / f"{int(pk)}.pdf").write_bytes(base64.b64decode(pdf, validate=True))
                db.execute("INSERT INTO resources VALUES (?,?)", (name, json.dumps(row)))
            db.commit()
        finally:
            db.close()
        yield root
