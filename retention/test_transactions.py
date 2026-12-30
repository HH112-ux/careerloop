from concurrent.futures import ThreadPoolExecutor
from threading import Event

from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.test import TransactionTestCase

from facts.models import Fact, Selection
from facts.services import append_version, change_fact
from workspace.models import Job, Resume

from .deletion import Plan, StaleImpact, erase
from .lifecycle import lock_owner
from .models import Deletion


class ConcurrentConfirmationTests(TransactionTestCase):
    def test_recheck_after_reference_on_a_second_connection(self):
        user = get_user_model().objects.create_user("synthetic")
        source = Resume.objects.create(user=user, title="合成").versions.create(number=1, text="测试")
        fact = Fact.objects.create(source=source, origin="manual")
        version = append_version(fact, "skill", "合成经历", action="confirm")
        jd = Job.objects.create(user=user).versions.create(number=1, text="合成岗位")
        preview = Plan(user, "fact", fact.pk)
        started = Event()

        def submit():
            try:
                started.set()
                erase(user.pk, "fact", fact.pk, token=preview.token)
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                lock_owner(user.pk)
                if connection.features.has_select_for_update:
                    result = pool.submit(submit)
                    self.assertTrue(started.wait(timeout=5))
                change_fact(user, fact.pk, version.pk, "select", {"jd": jd.pk, "resume": source.pk})
            if not connection.features.has_select_for_update:
                # SQLite serializes writers; commit the reference before the second writer.
                result = pool.submit(submit)
            with self.assertRaises(StaleImpact):
                result.result(timeout=10)
        self.assertTrue(Selection.objects.filter(version=version).exists())
        self.assertFalse(Deletion.objects.exists())

    def test_nested_confirmation_detects_another_branch_before_commit(self):
        from .test_lineage import MARK, split

        user = get_user_model().objects.create_user("split-concurrent")
        rev = Resume.objects.create(user=user, title="测试").versions.create(number=1, text="independent")
        a = Fact.objects.create(source=rev, origin="manual")
        append_version(a, "skill", f"A B {MARK}")
        b = split(user, a, "A", f"B {MARK}")
        leaf = split(user, b, "B", MARK)
        old = Plan(user, "fact", leaf.pk)
        started = Event()

        def remove():
            try:
                started.set()
                erase(user.pk, "fact", leaf.pk, token=old.token)
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                lock_owner(user.pk)
                if connection.features.has_select_for_update:
                    result = pool.submit(remove)
                    self.assertTrue(started.wait(timeout=5))
                new = split(user, a, "A", f"Keep {MARK}")
            if not connection.features.has_select_for_update:
                result = pool.submit(remove)
            with self.assertRaises(StaleImpact):
                result.result(timeout=10)
        self.assertFalse(Deletion.objects.exists())
        fresh = Plan(user, "fact", leaf.pk)
        self.assertIn(new.pk, fresh.impact["revised_fact_ids"])
        for _ in range(2):
            erase(user.pk, "fact", leaf.pk, token=fresh.token)
        self.assertEqual(new.versions.first().text, "Keep")
        self.assertEqual(new.versions.count(), 2)
        self.assertEqual(Deletion.objects.count(), 1)
