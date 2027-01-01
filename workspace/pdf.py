import re

import pdfplumber
from django.core.exceptions import ValidationError
from pypdf import PdfReader

from .pdf_probe import probe_pages

MAX_BYTES = 5_242_880
MAX_PAGES = 5


def extract_pdf(upload):
    if not upload.name.lower().endswith(".pdf") or upload.content_type != "application/pdf":
        raise ValidationError("文件未接收。请选择扩展名和文件类型均为 PDF 的文件。")
    if upload.size > MAX_BYTES:
        pages = probe_pages(upload)
        message = "文件未接收。文件大小超过 5 MiB（5,242,880 字节）"
        if pages is None:
            raise ValidationError(message + "，无法核实页数。请压缩后重试或粘贴文本。")
        if pages > MAX_PAGES:
            raise ValidationError(message + "，页数超过 5 页。请压缩并删减页数，或粘贴文本。")
        raise ValidationError(message + "。请压缩后重试或粘贴文本。")
    try:
        if upload.read(5) != b"%PDF-":
            raise ValidationError("文件未接收。内容不是有效 PDF，请重试或粘贴文本。")
        upload.seek(0)
        reader = PdfReader(upload)
        if reader.is_encrypted:
            raise ValidationError("文件未接收。PDF 已加密，请先解除加密或粘贴文本。")
        if len(reader.pages) > MAX_PAGES:
            raise ValidationError("文件未接收。最多 5 页，请删减页数或粘贴文本。")
        upload.seek(0)
        with pdfplumber.open(upload) as pdf:
            text = "\n\n".join(page.extract_text() or "" for page in pdf.pages)
    except ValidationError:
        raise
    except Exception as exc:
        raise ValidationError("文件未接收。无法解析 PDF，请重试或直接粘贴文本。") from exc
    finally:
        upload.seek(0)
    if not text.strip():
        raise ValidationError("文件未接收。未提取到文字，可能是扫描件，请直接粘贴文本。")
    if re.search(r"\(cid:\d+\)|[\x00\ufffd\ud800-\udfff]", text):
        raise ValidationError("文件未接收。提取结果疑似乱码，请直接粘贴文本。")
    return text
