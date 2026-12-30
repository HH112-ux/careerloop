import json
from io import BytesIO
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import Http404
from django.test import TestCase
from django.urls import reverse
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from workspace.forms import ImportForm
from workspace.models import Job, ModelConfig, Resume
from workspace.pdf import MAX_BYTES

from .extraction import scope_for
from .models import Fact, ParseConsent, Selection
from .services import get_fact_snapshot, get_selected_facts


def synthetic_pdf(pages=1, size=0, encrypted=False, blank=False, *, text="SQL"):
    writer = PdfWriter()
    font = DictionaryObject({NameObject(key): NameObject(value) for key, value in
                             [("/Type", "/Font"), ("/Subtype", "/Type1"), ("/BaseFont", "/Helvetica")]})
    for _ in range(pages):
        page = writer.add_blank_page(width=300, height=300)
        if not blank:
            page["/Resources"][NameObject("/Font")] = DictionaryObject({NameObject("/F1"): font})
            stream = DecodedStreamObject()
            stream.set_data(f"BT /F1 12 Tf 10 200 Td ({text}) Tj ET".encode("ascii"))
            page[NameObject("/Contents")] = writer._add_object(stream)
    if encrypted:
        writer.encrypt("synthetic")
    output = BytesIO()
    writer.write(output)
    data = output.getvalue()
    data = data.replace(b"%%EOF", b" " * max(0, size - len(data)) + b"%%EOF")
    return SimpleUploadedFile("example.pdf", data, content_type="application/pdf")


class ProfileTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user("owner")
        cls.other = User.objects.create_user("other")
        cls.resume = Resume.objects.create(user=cls.user, title="合成简历")
        cls.source = cls.resume.versions.create(
            number=1, text="示例大学\r\n技能：SQL\n项目：报名表\n实习经历\n示例公司\n负责核对名单\nphone@example.test"
        )
        cls.a, cls.b = [
            Job.objects.create(user=cls.user).versions.create(number=1, title=name, company="合成", text="JD")
            for name in ("岗位甲", "岗位乙")
        ]
        cls.url = reverse("facts:source", args=[cls.source.pk])

    def setUp(self):
        self.client.force_login(self.user)

    def manual(self):
        response = self.client.post(self.url, {"action": "manual", "text": "核对报名记录", "category": "project"})
        fact = Fact.objects.get(origin="manual")
        self.assertRedirects(response, reverse("facts:detail", args=[fact.pk]))
        return fact

    def change(self, fact, action, **kwargs):
        payload = {"action": action, "version": fact.versions.first().pk, **kwargs}
        return self.client.post(reverse("facts:detail", args=[fact.pk]), payload, follow=True)

    def selected(self, jd):
        return get_selected_facts(self.user, self.source.pk, jd.pk)

    def test_pdf_and_paste_boundaries(self):
        pdf = synthetic_pdf(5, MAX_BYTES)
        self.assertEqual(pdf.size, MAX_BYTES)
        response = self.client.post(reverse("new_resume"), {"pdf": pdf})
        self.assertEqual(response.status_code, 302)
        resume = Resume.objects.get(title="example.pdf")
        self.addCleanup(resume.original.delete, save=False)
        version = resume.versions.get()
        url = reverse("facts:source", args=[version.pk])
        self.assertContains(self.client.post(url, {"action": "local"}, follow=True), "双栏")
        fact = Fact.objects.get(source=version, line=1)
        self.assertEqual(fact.quote, "SQL")
        self.assertIsNone(fact.versions.first().confirmed_at)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(reverse("original", args=[resume.pk])).status_code, 404)
        for upload, error in [(synthetic_pdf(6), "最多 5 页"), (synthetic_pdf(size=MAX_BYTES + 1), "5 MiB"),
                              (synthetic_pdf(blank=True), "扫描件"), (synthetic_pdf(encrypted=True), "加密")]:
            form = ImportForm({}, {"pdf": upload})
            self.assertIn(error, str(form.errors))
        self.assertFalse(ImportForm({"text": " "}).is_valid())
        self.assertTrue(ImportForm({"text": "a" * (MAX_BYTES + 1)}).is_valid())

    @patch("facts.extraction.model_connection")
    def test_revoke_while_connecting(self, connect):
        config = ModelConfig.objects.create(user=self.user, base_url="https://example.test/v1", model="fake")
        conn = connect.return_value.__enter__.return_value
        def revoke():
            ParseConsent.objects.filter(source=self.source).delete()
            return conn
        connect.return_value.__enter__.side_effect = revoke
        response = self.client.post(self.url, {
            "action": "authorize", "agree": "on", "scope": scope_for(self.source, config), "lines": ["2"],
        })
        self.assertContains(response, "授权已撤回")
        conn.request.assert_not_called()

    def test_import_to_draft_and_split(self):
        self.assertContains(self.client.get(reverse("resume", args=[self.resume.pk])), self.url)
        self.assertContains(self.client.get(reverse("facts:index")), self.url)
        for _ in range(2):
            self.assertRedirects(self.client.post(self.url, {"action": "local"}), self.url)
        self.assertEqual([f.versions.first().category for f in Fact.objects.order_by("line")],
                         ["education", "skill", "project", "internship", "contribution"])
        fact = Fact.objects.get(line=2)
        draft = get_fact_snapshot(self.user, self.source.pk, fact.pk, fact.versions.first().pk)
        self.assertEqual((draft["quote"], draft["line"], draft["confirmed_at"]), ("技能：SQL", 2, None))
        response = self.change(fact, "split", category="skill", text="SQL", second_category="project",
                               second_text="报名表核对")
        self.assertContains(response, "已拆为两项")
        child = Fact.objects.get(origin="split")
        self.assertEqual(child.quote, fact.quote)
        self.assertFalse(child.versions.first().confirmed_at)
        self.assertEqual(child.split_from.number, 1)
        self.assertContains(self.client.get(reverse("facts:detail", args=[child.pk])), "拆自事实")
        self.assertEqual(fact.source.text, self.source.text)
        self.change(fact, "confirm")
        self.change(fact, "select", resume=self.source.pk, jd=self.a.pk)
        self.assertEqual(self.selected(self.a)[0]["text"], "SQL")
        self.assertNotIn("quote", self.selected(self.a)[0])

    def test_confirmation_explicit_selection_and_invalidation(self):
        fact = self.manual()
        self.change(fact, "select", resume=self.source.pk, jd=self.a.pk)
        self.assertFalse(Selection.objects.exists())
        self.change(fact, "confirm")
        confirmed = fact.versions.first()
        self.assertTrue(confirmed.confirmed_at)
        self.assertEqual(self.selected(self.a), [])
        self.change(fact, "select", resume=self.source.pk, jd=self.a.pk)
        self.assertEqual(self.selected(self.a)[0]["text"], "核对报名记录")
        self.assertEqual(self.selected(self.b), [])
        self.change(fact, "remove", reference=Selection.objects.get().pk)
        self.assertEqual(self.selected(self.a), [])
        for jd in (self.a, self.b, self.a):
            self.change(fact, "select", resume=self.source.pk, jd=jd.pk)
            self.assertEqual(self.selected(jd)[0]["fact_version_id"], confirmed.pk)
        self.assertEqual(Selection.objects.count(), 2)
        response = self.change(fact, "edit", category="contribution", text="整理名单")
        self.assertContains(response, "事实已换版，需复核", count=2)
        self.assertEqual(self.selected(self.a), [])
        self.assertEqual(self.selected(self.b), [])
        with self.assertRaises(Http404):
            get_fact_snapshot(self.user, self.source.pk, fact.pk, confirmed.pk)
        self.change(fact, "confirm", version=confirmed.pk)
        self.assertIsNone(fact.versions.first().confirmed_at)
        self.change(fact, "confirm")
        self.assertEqual(self.selected(self.a), [])
        self.change(fact, "select", resume=self.source.pk, jd=self.b.pk)
        self.change(fact, "withdraw")
        self.assertEqual(self.selected(self.b), [])
        self.assertEqual(fact.versions.get(pk=confirmed.pk).text, "核对报名记录")

    def test_target_versions_and_provenance(self):
        fact = self.manual()
        self.change(fact, "confirm")
        self.change(fact, "select", resume=self.source.pk, jd=self.a.pk)
        newer = self.resume.versions.create(number=2, text="修订稿")
        self.assertContains(self.client.get(reverse("facts:detail", args=[fact.pk])), "简历或 JD 已换版")
        with self.assertRaises(Http404):
            self.selected(self.a)
        with self.assertRaises(Http404):
            get_fact_snapshot(self.user, newer.pk, fact.pk, fact.versions.first().pk)
        self.assertEqual(get_selected_facts(self.user, newer.pk, self.a.pk), [])
        self.change(fact, "select", resume=newer.pk, jd=self.a.pk)
        self.assertEqual(get_selected_facts(self.user, newer.pk, self.a.pk)[0]["resume_version_id"],
                         self.source.pk)
        jd = self.a.record.versions.create(number=2, title="新岗", company="示例", text="新 JD")
        with self.assertRaises(Http404):
            get_selected_facts(self.user, newer.pk, self.a.pk)
        self.assertEqual(get_selected_facts(self.user, newer.pk, jd.pk), [])

    def test_account_isolation(self):
        fact = self.manual()
        self.change(fact, "confirm")
        foreign = Job.objects.create(user=self.other).versions.create(number=1, title="私有", text="JD")
        self.change(fact, "select", resume=self.source.pk, jd=foreign.pk)
        self.assertFalse(Selection.objects.exists())
        self.client.force_login(self.other)
        for url in (self.url, reverse("facts:detail", args=[fact.pk])):
            for response in (self.client.get(url), self.client.post(url, {"action": "local"})):
                self.assertNotContains(response, "核对报名记录", status_code=404)
        self.assertNotContains(self.client.get(reverse("facts:index")), "合成简历")
        with self.assertRaises(Http404):
            get_fact_snapshot(self.other, self.source.pk, fact.pk, fact.versions.first().pk)
        with self.assertRaises(Http404):
            get_selected_facts(self.other, self.source.pk, self.a.pk)
        with self.assertRaises(Http404):
            get_fact_snapshot(self.user, self.source.pk, fact.pk, 999999)

    @patch("facts.extraction.model_connection")
    def test_model_validation_retry_and_consent(self, connect):
        config = ModelConfig.objects.create(user=self.user, base_url="https://example.test/v1", model="fake")
        conn = connect.return_value.__enter__.return_value
        response = conn.getresponse.return_value
        response.status = 200
        self.client.post(self.url, {"action": "retry"})
        connect.assert_not_called()
        response.read.return_value = b'{}'
        self.assertContains(self.client.post(self.url, {
            "action": "authorize", "agree": "on", "scope": scope_for(self.source, config), "lines": ["2", "7"],
        }), "本次解析未完成")
        consent = ParseConsent.objects.get()
        retry = {"action": "retry", "consent": consent.pk}
        entry = {"line": 2, "category": "skill"}
        for invalid in (entry | {"text": "SQL 提升 90%"}, entry | {"line": 3}, entry | {"category": "fake"}):
            response.read.return_value = json.dumps({"choices": [{"message": {"content": json.dumps([invalid])}}]})
            self.client.post(self.url, retry)
            self.assertFalse(Fact.objects.exists())
        response.read.return_value = json.dumps({"choices": [{"message": {"content": json.dumps([entry])}}]})
        self.assertRedirects(self.client.post(self.url, retry), self.url)
        self.assertEqual(Fact.objects.get().versions.first().text, "技能：SQL")
        payload = json.loads(conn.request.call_args.args[2])
        self.assertEqual(json.loads(payload["messages"][1]["content"]), {"2": "技能：SQL"})
        conn.request.reset_mock()
        ModelConfig.objects.filter(user=self.user).update(model="changed")
        self.client.post(self.url, retry)
        config.save()
        self.client.post(self.url, {"action": "revoke"})
        self.client.post(self.url, retry)
        conn.request.assert_not_called()
        self.assertTrue(Fact.objects.exists())
