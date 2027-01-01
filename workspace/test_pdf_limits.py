from pathlib import Path
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.storage import FileSystemStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from facts.tests import synthetic_pdf

from .models import Resume, ResumeVersion
from .pdf import extract_pdf
from .pdf_probe import MAX_PROBE_BYTES


class UploadLimitsTests(TestCase):
    def test_upload_limits_and_original(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        storage = FileSystemStorage(location=root)
        self.enterContext(patch.object(Resume._meta.get_field("original"), "storage", storage))
        self.client.force_login(get_user_model().objects.create_user("upload-test"))
        url = reverse("new_resume")
        boundary = synthetic_pdf(5, 5_242_880)
        original = boundary.file.getvalue()
        self.assertEqual(self.client.post(url, {"pdf": boundary}).status_code, 302)
        record = Resume.objects.get()
        self.assertEqual(record.versions.get().text.split(), ["SQL"] * 5)
        for pages, size, too_large, too_many in [
            (1, 5_242_881, True, False),
            (5, 5_242_881, True, False),
            (6, 0, False, True),
            (6, 5_242_880, False, True),
            (6, 5_242_881, True, True),
            (6, MAX_PROBE_BYTES, True, True),
        ]:
            with self.subTest(pages=pages, size=size):
                response = self.client.post(url, {"pdf": synthetic_pdf(pages, size)})
                error = response.context["form"].non_field_errors()[0]
                self.assertContains(response, error)
                self.assertIn("未接收", error)
                self.assertEqual("5 MiB" in error, too_large)
                self.assertEqual("5 页" in error, too_many)
                if too_large and too_many:
                    self.assertIn("页数超过 5 页", error)
                self.assertNotIn("无法核实", error)
                self.assertEqual(Resume.objects.count(), 1)
                self.assertEqual(ResumeVersion.objects.count(), 1)
                self.assertEqual(list(root.iterdir()), [Path(record.original.path)])
                self.assertEqual(self.client.get(reverse("original", args=[record.pk])).content, original)
                self.assertEqual(record.versions.get().text.split(), ["SQL"] * 5)

    def assert_unknown_pages(self, upload):
        with self.assertRaises(ValidationError) as rejected:
            extract_pdf(upload)
        message = rejected.exception.messages[0]
        self.assertIn("5 MiB", message)
        self.assertIn("无法核实页数", message)
        self.assertNotIn("页数超过", message)
        self.assertEqual(upload.tell(), 0)

    def test_beyond_probe_budget_skips_read_and_parser(self):
        upload = synthetic_pdf(6, MAX_PROBE_BYTES + 1)
        with patch.object(upload.file, "read") as read, patch("workspace.pdf_probe.subprocess.run") as run:
            self.assert_unknown_pages(upload)
            read.assert_not_called()
            run.assert_not_called()

    def test_failed_probe_does_not_infer_pages_or_extract_text(self):
        with patch("workspace.pdf.pdfplumber.open") as extract:
            self.assert_unknown_pages(synthetic_pdf(6, 5_242_881, encrypted=True))
            self.assert_unknown_pages(SimpleUploadedFile(
                "broken.pdf", b"%PDF-1.7\n/Count 6".ljust(5_242_881), "application/pdf",
            ))
            with patch("workspace.pdf_probe.subprocess.run", side_effect=TimeoutExpired("probe", 2)):
                self.assert_unknown_pages(synthetic_pdf(6, 5_242_881))
            extract.assert_not_called()
