"""Capture admin UI screenshots from a running server using headless Chrome."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8787"
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "screens"
OUT.mkdir(parents=True, exist_ok=True)
STATIC = (ROOT / "app" / "web" / "static").as_uri()

CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
]


def csrf_from(html: str) -> str:
    match = re.search(r'name="csrf-token" content="([^"]+)"', html)
    return match.group(1) if match else ""


def rewrite_static(html: str) -> str:
    html = html.replace('href="/static/', 'href="' + STATIC + "/")
    html = html.replace('src="/static/', 'src="' + STATIC + "/")
    return html


def find_browser() -> str:
    for candidate in CHROME_CANDIDATES:
        if Path(candidate).exists():
            return candidate
    raise SystemExit("No Chrome/Edge found")


def main() -> int:
    client = httpx.Client(base_url=BASE, timeout=60.0, follow_redirects=True)
    login_page = client.get("/login")
    csrf = csrf_from(login_page.text)
    (OUT / "login.html").write_text(rewrite_static(login_page.text), encoding="utf-8")
    client.post(
        "/login",
        data={"username": "admin", "password": "e2e-test-password", "csrf_token": csrf, "next": "/"},
    )
    dashboard = client.get("/")
    csrf = csrf_from(dashboard.text)
    channels = client.get("/api/admin/channels").json().get("channels", [])
    channel_id = channels[0]["id"] if channels else 1
    pages = {
        "dashboard": "/",
        "channels": "/channels",
        "channel_detail": "/channels/" + str(channel_id),
        "content": "/content",
        "filters": "/filters",
        "search": "/search?q=Telegram",
        "settings": "/settings",
        "logs": "/logs",
        "backup": "/backup",
        "account": "/account",
    }
    browser = find_browser()
    print("browser:", browser)
    # Login page is public: screenshot it separately.
    login_html = OUT / "login.html"
    login_png = OUT / "login.png"
    subprocess.run(
        [
            browser,
            "--headless=new",
            "--disable-gpu",
            "--hide-scrollbars",
            "--no-first-run",
            "--disable-extensions",
            "--allow-file-access-from-files",
            "--window-size=1440,1100",
            "--screenshot=" + str(login_png),
            login_html.as_uri(),
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )
    print("login", login_png.stat().st_size if login_png.exists() else "no png")
    for name, path in pages.items():
        response = client.get(path)
        if response.status_code != 200:
            print("skip", name, response.status_code)
            continue
        html_path = OUT / (name + ".html")
        html_path.write_text(rewrite_static(response.text), encoding="utf-8")
        png_path = OUT / (name + ".png")
        cmd = [
            browser,
            "--headless=new",
            "--disable-gpu",
            "--hide-scrollbars",
            "--no-first-run",
            "--disable-extensions",
            "--allow-file-access-from-files",
            "--window-size=1440,1100",
            "--screenshot=" + str(png_path),
            html_path.as_uri(),
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        print(name, response.status_code, png_path.stat().st_size if png_path.exists() else "no png", result.returncode)
    client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
