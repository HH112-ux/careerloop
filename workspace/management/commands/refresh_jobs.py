from apscheduler.schedulers.blocking import BlockingScheduler
from django.core.management.base import BaseCommand
from django.db import close_old_connections
from django.utils import timezone

from workspace.discovery.refresh import refresh_due


def tick():
    close_old_connections()
    try:
        refresh_due()
    finally:
        close_old_connections()


class Command(BaseCommand):
    help = "每分钟检查已确认找岗条件，执行到期的来源刷新"

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")

    def handle(self, *args, **options):
        if options["once"]:
            tick()
            return
        scheduler = BlockingScheduler(timezone="UTC")
        scheduler.add_job(tick, "interval", minutes=1, next_run_time=timezone.now(),
                          max_instances=1, coalesce=True)
        try:
            scheduler.start()
        except KeyboardInterrupt:
            scheduler.shutdown()
