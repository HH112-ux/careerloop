import json

from django.core.management.base import BaseCommand, CommandError

from retention.tasks import run_tasks


class Command(BaseCommand):
    help = "清理到期资料、生成站内提醒、重试文件清除及清除隔离归档"

    def add_arguments(self, parser):
        parser.add_argument("action", choices=["all", "expire", "notify", "purge"], nargs="?", default="all")

    def handle(self, action, **options):
        result = run_tasks(action)
        self.stdout.write(json.dumps(result, sort_keys=True))
        if result["failures"]:
            raise CommandError("部分操作未完成，请重试并检查私有存储与数据库。")
