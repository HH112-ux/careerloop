#!/usr/bin/env python
"""Minimal HTTP smoke check for the isolated CareerLoop internal beta."""
import argparse
import base64
import http.cookiejar
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--base-url",
        default=os.getenv("BETA_URL", "http://127.0.0.1:18901"),
    )
    parser.add_argument("--account", default=os.getenv("BETA_ACCOUNT", "beta.tester"))
    parser.add_argument("--password", default=os.getenv("BETA_PASSWORD", ""))
    parser.add_argument("--basic-user", default=os.getenv("BETA_BASIC_USER", ""))
    parser.add_argument("--basic-password", default=os.getenv("BETA_BASIC_PASSWORD", ""))
    args = parser.parse_args()
    if not args.password:
        raise SystemExit("Set BETA_PASSWORD or pass --password.")

    base = args.base_url.rstrip("/") + "/"
    origin = urllib.parse.urlsplit(base)
    origin_header = f"{origin.scheme}://{origin.netloc}"
    headers = {}
    if args.basic_user:
        token = base64.b64encode(
            f"{args.basic_user}:{args.basic_password}".encode()
        ).decode()
        headers["Authorization"] = f"Basic {token}"

    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    def fetch(path, data=None, *, expect=200, referer=None, max_bytes=2_000_000):
        request_headers = dict(headers)
        if referer:
            request_headers["Referer"] = referer
            request_headers["Origin"] = origin_header
        body = urllib.parse.urlencode(data).encode() if data is not None else None
        request = urllib.request.Request(
            urllib.parse.urljoin(base, path.lstrip("/")),
            data=body,
            headers=request_headers,
        )
        try:
            with opener.open(request, timeout=20) as response:
                status = response.status
                content = response.read(max_bytes)
                final_url = response.geturl()
        except urllib.error.HTTPError as exc:
            status = exc.code
            content = exc.read(max_bytes)
            final_url = exc.geturl()
        text = content.decode("utf-8", "replace")
        assert status == expect, f"{path}: expected {expect}, got {status}"
        return text, final_url

    login_page, _ = fetch("login/")
    assert "登录 CareerLoop" in login_page
    demo_preview, _ = fetch("demo/")
    for marker in ("演示数据", "林舟"):
        assert marker in demo_preview, f"anonymous demo missing marker: {marker}"
    token_match = re.search(
        r'name="csrfmiddlewaretoken" value="([^"]+)"', login_page
    )
    assert token_match, "CSRF token missing from login page"
    dashboard, final_url = fetch(
        "login/",
        {
            "username": args.account,
            "password": args.password,
            "csrfmiddlewaretoken": token_match.group(1),
            "next": "",
        },
        referer=urllib.parse.urljoin(base, "login/"),
    )
    assert final_url.rstrip("/") == base.rstrip("/"), f"login ended at {final_url}"
    for marker in (
        "真实工作区",
        "林舟 · 数据分析实习简历（合成）",
        "数据分析实习生（合成）",
        "使用 SQL 完成校园社团活动数据统计。",
    ):
        assert marker in dashboard, f"dashboard missing marker: {marker}"

    pages = {
        "resumes/": ("简历初稿", "林舟 · 数据分析实习简历（合成）"),
        "facts/": ("经历档案", "使用 SQL 完成校园社团活动数据统计。"),
        "jobs/": ("目标岗位", "数据分析实习生（合成）"),
        "match/": ("岗位匹配", "匹配"),
        "rewrite/": ("按岗改写", "改写"),
        "rewrite/versions/": ("版本", "终审"),
        "discover/": ("找岗", "岗位"),
        "settings/": ("模型", "OpenAI", "获取模型列表", "data-discover-models", "data-model-select"),
        "account/": ("账户", "beta.tester"),
        "privacy/": ("数据与隐私", "隐私"),
        "demo/": ("演示数据", "林舟"),
    }
    for path, markers in pages.items():
        page, _ = fetch(path)
        for marker in markers:
            assert marker in page, f"{path} missing marker: {marker}"

    detail_pages = 0
    for list_path, prefix in (
        ("resumes/", "resumes"),
        ("facts/", "facts"),
        ("jobs/", "jobs"),
    ):
        listing, _ = fetch(list_path)
        detail_match = re.search(rf'href="(/{prefix}/\d+/)"', listing)
        assert detail_match, f"{list_path} has no seeded detail link"
        fetch(detail_match.group(1))
        detail_pages += 1

    static_assets = {
        "static/app.css": ("--", 10_000),
        "static/vendor/basecoat/basecoat-vega.cdn.min.css": ("basecoat", 100_000),
        "static/app.js": ("", 1_000),
    }
    for path, (marker, minimum) in static_assets.items():
        content, _ = fetch(path, max_bytes=1_000_000)
        assert len(content) >= minimum, f"{path}: too small ({len(content)})"
        assert marker in content, f"{path} missing marker: {marker}"

    anon_jar = http.cookiejar.CookieJar()
    anon = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(anon_jar))
    request = urllib.request.Request(
        urllib.parse.urljoin(base, "resumes/"), headers=headers
    )
    response = anon.open(request, timeout=20)
    assert response.geturl().split("?")[0].endswith("/login/"), "anonymous access was not gated"

    print(
        f"SMOKE_OK base={base} account={args.account} login=ok "
        f"demo=ok pages={len(pages) + detail_pages} static=3"
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"SMOKE_FAILED: {exc}", file=sys.stderr)
        raise SystemExit(1)
