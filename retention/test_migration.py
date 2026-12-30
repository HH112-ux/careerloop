"""M6 -> M7 with deliberately old and inconsistent background timestamps."""
from datetime import timedelta

from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone


class UpgradeTests(TransactionTestCase):
    def test_m6_backfill_uses_edit_events_not_background_updates(self):
        executor = MigrationExecutor(connection)
        current = executor.loader.graph.leaf_nodes()
        before = [("retention", None), ("workspace", "0002_job_discovery"),
                  ("rewriting", "0003_final_review")]
        executor.migrate(before)
        try:
            state = executor.loader.project_state([("rewriting", "0003_final_review"),
                                                   ("auth", "0012_alter_user_first_name_max_length")])
            model = state.apps.get_model
            user = model("auth", "User").objects.create(username="synthetic")
            resume = model("workspace", "Resume").objects.create(user=user, title="sample")
            rev = resume.versions.create(number=1, text="test")
            old = timezone.now() - timedelta(days=87)
            type(resume).objects.filter(pk=resume.pk).update(updated_at=old)
            fact = model("facts", "Fact").objects.create(source=rev, origin="manual")
            initial = fact.versions.create(number=1, text="test", category="skill", action="create")
            fact.versions.filter(pk=initial.pk).update(created_at=old)
            fact.versions.create(number=2, text="test", category="skill", action="withdraw")
            run = model("matching", "MatchRun").objects.create(
                user=user, job_id=1, jd_version_id=1, resume_version_id=rev.pk,
            )
            draft = model("rewriting", "RewriteDraft").objects.create(
                user=user, source_run=run, job_id=1, jd_version_id=1, resume_version_id=rev.pk,
            )
            draft.events.create(user=user, kind="manual_edit")
            draft.events.update(created_at=old)
            draft.events.create(user=user, kind="dependency_changed")
        finally:
            MigrationExecutor(connection).migrate(current)
        from facts.models import Fact
        from rewriting.models import RewriteDraft
        from workspace.models import Resume
        for table, pk in [(Fact, fact.pk), (Resume, resume.pk), (RewriteDraft, draft.pk)]:
            self.assertEqual(table.objects.get(pk=pk).last_used_at, old)
