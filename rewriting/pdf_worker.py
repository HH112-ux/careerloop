"""Offline child process. Only the saved body and a fixed font enter Chromium."""
import base64
import io
import sys
from pathlib import Path

import pdfplumber
from fontTools.ttLib import TTFont
from playwright.sync_api import sync_playwright
from pypdf import PdfReader

CHROMIUM = "141.0.7390.37"
HTML = """<!doctype html><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; font-src data:">
<style>
@font-face { font-family: Review; src: url(data:font/ttf;base64,FONT_DATA) }
@page { size: A4; margin: 18mm 19mm }
body { margin:0; color:#172932; font:11pt/1.65 Review; font-variant-ligatures:none;
       white-space:pre-wrap; overflow-wrap:anywhere; tab-size:4; orphans:2; widows:2 }
</style><body></body>"""


def render(text, font):
    with TTFont(font) as face:
        cmap = face.getBestCmap()
        if any(ord(c) not in cmap and c not in "\t\n" for c in text):
            raise ValueError
    html = HTML.replace("FONT_DATA", base64.b64encode(font.read_bytes()).decode("ascii"))
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(chromium_sandbox=True)
        try:
            if browser.version != CHROMIUM:
                raise ValueError
            page = browser.new_page(offline=True, service_workers="block")
            page.route("**/*", lambda route: route.abort())
            page.set_content(html)
            page.evaluate("(text) => { document.body.textContent = text }", text)
            if not page.evaluate("async () => (await document.fonts.load('11pt Review')).length"):
                raise ValueError
            return page.pdf(prefer_css_page_size=True, display_header_footer=False)
        finally:
            browser.close()


def compact(text):
    return "".join(text.split())


def verify(data, text):
    expected = compact(text)
    reader = PdfReader(io.BytesIO(data), strict=True)
    if not expected or compact("".join(p.extract_text() for p in reader.pages)) != expected:
        raise ValueError
    cursor = 0
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for page in pdf.pages:
            # Inspect content-stream order and printed ink bounds independently.
            for char in page.chars:
                value = compact(char["text"])
                if not value:
                    continue
                if (not expected.startswith(value, cursor)
                        or not 45 <= char["x0"] < char["x1"] <= page.width - 45
                        or not 40 <= char["top"] < char["bottom"] <= page.height - 40):
                    raise ValueError
                cursor += len(value)
            page.close()
    if cursor != len(expected):
        raise ValueError


if __name__ == "__main__":
    body = sys.stdin.buffer.read().decode("utf-8")
    pdf_bytes = render(body, Path(sys.argv[1]))
    verify(pdf_bytes, body)
    sys.stdout.buffer.write(pdf_bytes)
