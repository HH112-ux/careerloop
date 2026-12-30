"""Contract examples that run with the Python standard library alone."""
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from .inputs import InputUnavailable, _collect
from .samples import J1, J2, JD, RESUME, example, fact_sample, job_sample


class ContractTests(TestCase):
    def setUp(self):
        self.owner = SimpleNamespace(pk=1, is_authenticated=True)
        self.job = Mock(return_value=job_sample(J1))
        self.resume = Mock(return_value=SimpleNamespace(pk=21, text=RESUME))
        self.facts = Mock(return_value=[fact_sample(J1)])

    def collect(self, selection=J1, expected=None):
        return _collect(self.owner, selection, expected=expected, read_job=self.job,
                        read_resume=self.resume, read_facts=self.facts)

    def test_manual_and_feed(self):
        manual, feed = example(J2), example(J1)
        self.assertEqual(manual.job["status"], "外部未核验")
        self.assertIsNone(manual.job["link"])
        self.assertIsNone(feed.job["source_time"])
        self.assertEqual(manual.job["text"], feed.job["text"])
        self.assertEqual(manual.resume_text, feed.resume_text)
        self.assertEqual(manual.facts[0]["fact_version_id"], feed.facts[0]["fact_version_id"])
        self.assertNotIn(JD, repr(feed))
        self.assertNotIn(RESUME, repr(feed))
        self.assertEqual(self.collect(), feed)
        self.job.assert_called_once_with(self.owner, J1.job_id, J1.jd_version_id)
        self.resume.assert_called_once_with(self.owner, J1.resume_version_id)
        self.facts.assert_called_once_with(self.owner, J1.resume_version_id, J1.jd_version_id)

    def test_revocation_precedes_private_reads(self):
        self.job.side_effect = InputUnavailable
        with self.assertRaises(InputUnavailable):
            self.collect(expected=example(J1).binding)
        self.resume.assert_not_called()
        self.facts.assert_not_called()

    def test_late_result_for_other_target_or_account(self):
        binding = example(J1).binding
        with self.assertRaises(InputUnavailable):
            self.collect(J2, binding)
        self.owner.pk = 2
        with self.assertRaises(InputUnavailable):
            self.collect(J1, binding)
        self.job.assert_not_called()

    def test_bad_ids_and_signed_out(self):
        for pk in (None, True, 0, -1, 2**63, "11"):
            with self.subTest(pk=pk), self.assertRaises(InputUnavailable):
                self.collect(replace(J1, jd_version_id=pk))
        self.owner.is_authenticated = False
        with self.assertRaises(InputUnavailable):
            self.collect()
        self.job.assert_not_called()

    def test_wrong_or_unavailable_version(self):
        for change in ({"job_id": 10}, {"jd_version_id": 11}, {"status": "已过期"},
                       {"status": "核验已失效"}, {"source_type": "unknown"}):
            self.job.return_value = job_sample(J1) | change
            with self.subTest(change=change), self.assertRaises(InputUnavailable):
                self.collect()
        self.job.return_value = job_sample(J1)
        self.resume.return_value.pk = 22
        with self.assertRaises(InputUnavailable):
            self.collect()
        self.facts.assert_not_called()

    def test_only_exact_confirmed_selection(self):
        fact = fact_sample(J1)
        for change in ({"confirmed": False}, {"confirmed_at": None}, {"fact_version_id": 32},
                       {"jd_version_id": 11}, {"target_resume_version_id": 20},
                       {"quote": "review only"}):
            self.facts.return_value = [fact | change]
            with self.subTest(change=change), self.assertRaises(InputUnavailable):
                self.collect()
        self.facts.return_value = [fact, fact]
        with self.assertRaises(InputUnavailable):
            self.collect()
        self.facts.return_value = []
        with self.assertRaises(InputUnavailable):
            self.collect()
        self.assertFalse(self.collect(replace(J1, fact_version_ids=frozenset())).facts)
