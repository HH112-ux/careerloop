"""Operator-only local archive capture and isolated recovery drill."""
import json
import sqlite3
from uuid import UUID

from cryptography.fernet import InvalidToken
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError
from django.http import Http404

from retention.archive import capture, restored
from retention.models import Archive


class Command(BaseCommand):
    help = "隔离归档指定账户，或在临时目录内验证一次恢复。仅用于本地演练。"

    def add_arguments(self, parser):
        actions = parser.add_subparsers(dest="action", required=True)
        actions.add_parser("capture").add_argument("owner_id", type=int)
        actions.add_parser("verify").add_argument("snapshot_id", type=UUID)

    def handle(self, action, **options):
        try:
            if action == "capture":
                archive = capture(options["owner_id"])
                result = {"snapshot": str(archive.pk), "resources": len(archive.resources)}
            else:
                with restored(options["snapshot_id"]) as root:
                    db = sqlite3.connect(root / "recovered.sqlite3")
                    try:
                        count, = db.execute("select count(*) from resources").fetchone()
                        result = {"resources": count, "files": len(list(root.glob("*.pdf")))}
                    finally:
                        db.close()
        except (Archive.DoesNotExist, Http404, DatabaseError, OSError, InvalidToken,
                ValueError, sqlite3.Error):
            raise CommandError("无法完成隔离归档或恢复，请检查控制记录、密钥与存储。") from None
        self.stdout.write(json.dumps(result, sort_keys=True))
