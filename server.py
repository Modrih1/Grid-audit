#!/usr/bin/env python3
"""
VR Grid Studio — Local Server & Same-Origin Site Proxy.

Serves the workspace static files (including Vertical-rhytm/) and provides
`/proxy?url=...` so ANY external website can be loaded inside the VR Grid
Studio iframe as same-origin (bypassing X-Frame-Options / CSP frame-ancestors
and enabling live DOM audit, Inspector, scroll sync, and VR auto-adaptation).

Usage:
  python3 Vertical-rhytm/server.py
  # or from inside Vertical-rhytm/:
  python3 server.py --port 8090
"""

from __future__ import annotations

import argparse
import gzip
import html
import http.server
import json
import mimetypes
import os
import re
import socketserver
import ssl
import subprocess
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path
from typing import Dict, Optional, Tuple


STUDIO_DIR = Path(__file__).resolve().parent
WORKSPACE_ROOT = STUDIO_DIR.parent

STRIP_RESPONSE_HEADERS = {
    "x-frame-options",
    "content-security-policy",
    "content-security-policy-report-only",
    "cross-origin-opener-policy",
    "cross-origin-embedder-policy",
    "cross-origin-resource-policy",
    "content-encoding",
    "content-length",
    "transfer-encoding",
    "connection",
    "keep-alive",
    "strict-transport-security",
}

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

META_CSP_RE = re.compile(
    r'<meta\b[^>]*http-equiv\s*=\s*["\']?(?:content-security-policy|x-frame-options)["\']?[^>]*>',
    re.IGNORECASE | re.DOTALL,
)
HEAD_OPEN_RE = re.compile(r"<head\b[^>]*>", re.IGNORECASE)
BASE_TAG_RE = re.compile(r"<base\b[^>]*>", re.IGNORECASE)
CHARSET_META_RE = re.compile(
    r'<meta\b[^>]*charset\s*=\s*["\']?([a-zA-Z0-9._-]+)', re.IGNORECASE
)


def normalize_target_url(raw: str) -> Optional[str]:
    url = (raw or "").strip()
    if not url:
        return None
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", url):
        if url.startswith("//"):
            url = "https:" + url
        else:
            url = "https://" + url
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    return url


def decompress_body(raw_bytes: bytes, content_encoding: str) -> bytes:
    enc = (content_encoding or "").lower().strip()
    if "gzip" in enc:
        try:
            return gzip.decompress(raw_bytes)
        except Exception:
            return raw_bytes
    if "deflate" in enc:
        try:
            return zlib.decompress(raw_bytes)
        except Exception:
            try:
                return zlib.decompress(raw_bytes, -zlib.MAX_WBITS)
            except Exception:
                return raw_bytes
    return raw_bytes


def extract_charset(content_type: str, body_sample: bytes) -> str:
    m = re.search(r"charset=([a-zA-Z0-9._-]+)", content_type or "", re.IGNORECASE)
    if m:
        return m.group(1).strip("\"' ")
    sample_text = body_sample[:4096].decode("ascii", errors="ignore")
    m2 = CHARSET_META_RE.search(sample_text)
    if m2:
        return m2.group(1).strip("\"' ")
    return "utf-8"


def build_proxy_shim(final_url: str) -> str:
    safe_url_json = json.dumps(final_url)
    return (
        f'<base href="{html.escape(final_url, quote=True)}">\n'
        f"<script data-vr-proxy-shim>\n"
        f"(function () {{\n"
        f"  var TARGET_URL = {safe_url_json};\n"
        f"  function wrapHistory(fnName) {{\n"
        f"    var orig = window.history && window.history[fnName];\n"
        f"    if (!orig) return;\n"
        f"    window.history[fnName] = function (state, title, url) {{\n"
        f"      try {{\n"
        f"        return orig.apply(window.history, arguments);\n"
        f"      }} catch (_) {{\n"
        f"        try {{\n"
        f"          if (url) {{\n"
        f"            var resolved = new URL(String(url), TARGET_URL).href;\n"
        f"            return orig.call(window.history, state, title, '/proxy?url=' + encodeURIComponent(resolved));\n"
        f"          }}\n"
        f"        }} catch (__) {{}}\n"
        f"      }}\n"
        f"    }};\n"
        f"  }}\n"
        f"  wrapHistory('pushState');\n"
        f"  wrapHistory('replaceState');\n"
        f"  document.addEventListener('click', function (e) {{\n"
        f"    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;\n"
        f"    var a = e.target && e.target.closest ? e.target.closest('a[href]') : null;\n"
        f"    if (!a) return;\n"
        f"    var rawHref = a.getAttribute('href') || '';\n"
        f"    if (!rawHref || rawHref.charAt(0) === '#') return;\n"
        f"    if (/^(mailto:|tel:|javascript:|data:|blob:)/i.test(rawHref)) return;\n"
        f"    if (a.getAttribute('target') === '_blank') return;\n"
        f"    try {{\n"
        f"      var abs = new URL(rawHref, TARGET_URL).href;\n"
        f"      if (!/^https?:\\/\\//i.test(abs)) return;\n"
        f"      e.preventDefault();\n"
        f"      if (window.parent && window.parent !== window) {{\n"
        f"        window.parent.postMessage({{ type: 'vr-proxy-nav', url: abs }}, '*');\n"
        f"      }}\n"
        f"      window.location.href = '/proxy?url=' + encodeURIComponent(abs);\n"
        f"    }} catch (_) {{}}\n"
        f"  }}, true);\n"
        f"  try {{\n"
        f"    if (window.parent && window.parent !== window) {{\n"
        f"      window.parent.postMessage({{ type: 'vr-proxy-loaded', url: TARGET_URL }}, '*');\n"
        f"    }}\n"
        f"  }} catch (_) {{}}\n"
        f"}})();\n"
        f"</script>"
    )


def rewrite_html_for_proxy(html_text: str, final_url: str) -> str:
    cleaned = META_CSP_RE.sub("", html_text)
    cleaned = BASE_TAG_RE.sub("", cleaned, count=1)
    shim = build_proxy_shim(final_url)
    m = HEAD_OPEN_RE.search(cleaned)
    if m:
        pos = m.end()
        return cleaned[:pos] + "\n" + shim + "\n" + cleaned[pos:]
    return shim + "\n" + cleaned


def fetch_via_urllib(
    target_url: str, timeout: int = 20
) -> Tuple[int, str, Dict[str, str], bytes]:
    req = urllib.request.Request(
        target_url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "uk,en-US;q=0.9,en;q=0.8",
            "Accept-Encoding": "gzip, deflate",
            "Upgrade-Insecure-Requests": "1",
        },
    )
    ctx = ssl.create_default_context()
    try:
        resp_ctx = urllib.request.urlopen(req, timeout=timeout, context=ctx)
    except urllib.error.URLError as exc:
        if "CERTIFICATE_VERIFY_FAILED" in str(exc):
            unverified = ssl._create_unverified_context()
            resp_ctx = urllib.request.urlopen(req, timeout=timeout, context=unverified)
        else:
            raise

    with resp_ctx as resp:
        status = getattr(resp, "status", 200) or 200
        final_url = resp.geturl() or target_url
        headers = {k.lower(): v for k, v in resp.headers.items()}
        raw = resp.read()
        body = decompress_body(raw, headers.get("content-encoding", ""))
        return status, final_url, headers, body


def fetch_via_curl(
    target_url: str, timeout: int = 20
) -> Optional[Tuple[int, str, Dict[str, str], bytes]]:
    marker = "__VR_PROXY_META__"
    cmd = [
        "curl",
        "-sSL",
        "--compressed",
        "--max-time",
        str(timeout),
        "-A",
        USER_AGENT,
        "-H",
        "Accept: text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "-H",
        "Accept-Language: uk,en-US;q=0.9,en;q=0.8",
        "-w",
        f"\n{marker}%{{http_code}}|%{{url_effective}}|%{{content_type}}",
        target_url,
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, check=False)
    except FileNotFoundError:
        return None
    out = proc.stdout
    idx = out.rfind(f"\n{marker}".encode("utf-8"))
    if idx == -1:
        return None
    body = out[:idx]
    meta = out[idx + len(marker) + 1 :].decode("utf-8", errors="replace").strip()
    parts = meta.split("|", 2)
    if len(parts) < 3:
        return None
    try:
        status = int(parts[0])
    except ValueError:
        status = 200
    final_url = parts[1] or target_url
    ctype = parts[2] or "text/html; charset=utf-8"
    return status, final_url, {"content-type": ctype}, body


def fetch_target(target_url: str) -> Tuple[int, str, Dict[str, str], bytes]:
    try:
        status, final_url, headers, body = fetch_via_urllib(target_url)
        if status in (403, 406, 429, 503):
            curl_res = fetch_via_curl(target_url)
            if curl_res and curl_res[0] < 400:
                return curl_res
        return status, final_url, headers, body
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 406, 429, 503):
            curl_res = fetch_via_curl(target_url)
            if curl_res and curl_res[0] < 400:
                return curl_res
        raw = exc.read() if hasattr(exc, "read") else b""
        hdrs = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        body = decompress_body(raw, hdrs.get("content-encoding", ""))
        return exc.code, getattr(exc, "url", target_url) or target_url, hdrs, body
    except Exception:
        curl_res = fetch_via_curl(target_url)
        if curl_res:
            return curl_res
        raise


class VRStudioHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(WORKSPACE_ROOT), **kwargs)

    def end_headers(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        super().end_headers()

    def do_GET(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/":
            self.send_response(302)
            self.send_header("Location", "/Vertical-rhytm/")
            self.end_headers()
            return

        if parsed.path == "/health":
            payload = json.dumps({"ok": True, "service": "vr-grid-studio"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(payload)
            return

        if parsed.path == "/proxy":
            self._handle_proxy(parsed.query)
            return

        super().do_GET()

    def do_POST(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/api/transcribe-audio":
            self._handle_transcribe_forward()
            return
        self.send_error(404, "Not Found")

    def _handle_transcribe_forward(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length > 0 else b"{}"
        try:
            req = urllib.request.Request(
                "http://127.0.0.1:8000/api/transcribe-audio",
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                out = resp.read()
                self.send_response(resp.status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)
        except Exception as exc:
            err = json.dumps({"ok": False, "error": f"Transcribe service unavailable: {exc}"}).encode("utf-8")
            self.send_response(503)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(err)))
            self.end_headers()
            self.wfile.write(err)

    def _send_error_html(self, status: int, title: str, detail: str, target_url: str = "") -> None:
        doc = (
            "<!doctype html><html lang='uk'><head><meta charset='utf-8'>"
            "<title>VR Proxy Error</title>"
            "<style>"
            "body{margin:0;padding:48px 24px;font:14px/1.6 -apple-system,BlinkMacSystemFont,Inter,sans-serif;"
            "background:#f8fafc;color:#0f172a;display:flex;justify-content:center;}"
            ".card{max-width:560px;background:#fff;border:1px solid #e2e8f0;border-radius:12px;padding:24px 28px;"
            "box-shadow:0 10px 30px rgba(15,23,42,.08);}"
            "h1{margin:0 0 8px;font-size:18px;color:#b91c1c;}"
            "p{margin:0 0 12px;color:#334155;}"
            "code{background:#f1f5f9;padding:2px 6px;border-radius:4px;font-size:12px;word-break:break-all;}"
            "</style></head><body><div class='card'>"
            f"<h1>{html.escape(title)}</h1>"
            f"<p>{html.escape(detail)}</p>"
            + (f"<p>URL: <code>{html.escape(target_url)}</code></p>" if target_url else "")
            + "</div></body></html>"
        ).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(doc)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(doc)

    def _handle_proxy(self, query_string: str) -> None:
        qs = urllib.parse.parse_qs(query_string)
        raw_url = (qs.get("url") or [""])[0]
        target_url = normalize_target_url(raw_url)
        if not target_url:
            self._send_error_html(
                400,
                "Некоректне посилання",
                "Вставте повний URL сайту, наприклад https://scarlat.site",
                raw_url,
            )
            return

        try:
            status, final_url, headers, body = fetch_target(target_url)
        except Exception as exc:
            self._send_error_html(
                502,
                "Не вдалося завантажити сайт",
                f"Помилка з'єднання з цільовим сервером: {exc}",
                target_url,
            )
            return

        ctype = headers.get("content-type", "text/html; charset=utf-8")
        is_html = "text/html" in ctype.lower() or "application/xhtml+xml" in ctype.lower()

        if is_html:
            charset = extract_charset(ctype, body)
            try:
                text = body.decode(charset, errors="replace")
            except LookupError:
                text = body.decode("utf-8", errors="replace")
            rewritten = rewrite_html_for_proxy(text, final_url)
            out_bytes = rewritten.encode("utf-8")
            out_ctype = "text/html; charset=utf-8"
        else:
            out_bytes = body
            out_ctype = ctype or (mimetypes.guess_type(final_url)[0] or "application/octet-stream")

        self.send_response(status)
        self.send_header("Content-Type", out_ctype)
        self.send_header("Content-Length", str(len(out_bytes)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-VR-Final-Url", final_url)
        self.end_headers()
        self.wfile.write(out_bytes)

    def log_message(self, format: str, *args) -> None:
        # Keep console output concise
        pass


class ReusableThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def main() -> None:
    parser = argparse.ArgumentParser(description="VR Grid Studio Local Server & Site Proxy")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8090, help="Bind port (default: 8090)")
    args = parser.parse_args()

    server = ReusableThreadingHTTPServer((args.host, args.port), VRStudioHandler)
    print(f"VR Grid Studio running at http://{args.host}:{args.port}/Vertical-rhytm/")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping server.")
        server.shutdown()


if __name__ == "__main__":
    main()
