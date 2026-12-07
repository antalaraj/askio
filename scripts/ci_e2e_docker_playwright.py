"""
End-to-end runtime verification against live Docker Compose stack (Nginx + Flask/Gunicorn + PostgreSQL 16)
using Playwright Chromium across Desktop (1280x800), Tablet (768x1024), and Mobile (375x812).
"""

import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
from playwright.sync_api import sync_playwright


class MockGroqHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002
        return

    def _send_json(self, status: int, payload: dict):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if self.path.endswith("/models"):
            self._send_json(
                200,
                {
                    "object": "list",
                    "data": [
                        {"id": "qwen/qwen3.8-27b", "active": True, "context_window": 131072},
                        {"id": "openai/gpt-oss-120b", "active": True, "context_window": 131072},
                        {"id": "openai/gpt-oss-20b", "active": True, "context_window": 131072},
                    ],
                },
            )
            return
        self._send_json(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        raw_body = self.rfile.read(length).decode("utf-8") if length else "{}"
        data = json.loads(raw_body)
        msgs = data.get("messages") or []
        last_user = next((m.get("content", "") for m in reversed(msgs) if m.get("role") == "user"), "")
        has_tool_result = any(m.get("role") == "tool" for m in msgs)

        if "TRIGGER_QUOTA_ERROR" in last_user:
            self._send_json(
                429,
                {"error": {"message": "Rate limit reached: tokens per day (TPD) quota exceeded", "type": "tokens"}},
            )
            return

        if data.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()

            def emit(obj: dict):
                line = f"data: {json.dumps(obj)}\n\n".encode()
                self.wfile.write(line)
                self.wfile.flush()

            if "80,000" in last_user and not has_tool_result:
                emit(
                    {
                        "choices": [
                            {
                                "index": 0,
                                "delta": {
                                    "tool_calls": [
                                        {
                                            "index": 0,
                                            "id": "call_calc_e2e",
                                            "type": "function",
                                            "function": {"name": "calculate", "arguments": '{"expression": "25% of 80,000"}'},
                                        }
                                    ]
                                },
                            }
                        ]
                    }
                )
            else:
                tokens = ["25% of ", "80,000 is ", "20,000 ", "verified by Askio."]
                for tok in tokens:
                    emit({"choices": [{"index": 0, "delta": {"content": tok}}]})
                emit({"choices": [], "usage": {"prompt_tokens": 30, "completion_tokens": 12, "total_tokens": 42}})

            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
            return

        self._send_json(
            200,
            {
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "25% of 80,000 is 20,000."}}],
                "usage": {"prompt_tokens": 30, "completion_tokens": 10, "total_tokens": 40},
            },
        )


def wait_for_services():
    deadline = time.time() + 60
    while time.time() < deadline:
        try:
            r1 = httpx.get("http://localhost:5000/api/health", timeout=3)
            r2 = httpx.get("http://localhost:3000", timeout=3)
            if r1.status_code == 200 and r2.status_code == 200:
                print("Backend health:", r1.json())
                return
        except Exception:
            pass
        time.sleep(1.5)
    raise RuntimeError("Docker Compose services did not become ready within 60s.")


def run_browser_qa():
    os.makedirs("e2e-artifacts", exist_ok=True)
    console_errors = []
    page_errors = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1280, "height": 800})
        page = context.new_page()

        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        page.on("pageerror", lambda err: page_errors.append(str(err)))

        # 1. Desktop (1280x800)
        page.goto("http://localhost:3000", wait_until="networkidle")
        page.wait_for_selector("text=Live Local Weather")
        overflow_desktop = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
        assert overflow_desktop <= 0, f"Desktop horizontal overflow: {overflow_desktop}px"

        # Register & verify HttpOnly cookie over Docker Compose HTTP localhost:3000 -> localhost:5000
        page.get_by_title("Account & Cloud Sync").click()
        page.get_by_text("Don't have an account? Create one").click()
        page.get_by_placeholder("you@example.com").fill("docker_e2e@example.com")
        page.get_by_placeholder("Your name").fill("Docker E2E")
        page.get_by_placeholder("••••••••").fill("StrongPass123!")
        page.get_by_role("button", name="Create Account").click()
        page.wait_for_selector("text=Account created and signed in.")
        cookies = context.cookies()
        assert any(c["name"] == "askio_session" and c["httpOnly"] for c in cookies), f"Missing HttpOnly cookie: {cookies}"
        page.get_by_label("Close modal").click()
        page.wait_for_selector("text=Synced")

        # Upload TXT document and verify RAG attachment pill
        tmp_doc = os.path.abspath("e2e-artifacts/sample.txt")
        with open(tmp_doc, "w", encoding="utf-8") as f:
            f.write("Askio Q3 calculation check: 25% of 80,000 equals 20,000.")
        page.locator('input[type="file"]').set_input_files(tmp_doc)
        page.wait_for_selector("text=sample.txt")

        # Send chat prompt and verify live SSE streaming + tool badge + document citation
        composer = page.get_by_placeholder("Ask about sample.txt...")
        composer.fill("What is 25% of 80,000?")
        composer.press("Enter")
        page.wait_for_selector("text=25% of 80,000 is 20,000 verified by Askio.", timeout=15000)
        page.wait_for_selector("text=Used Calculator", timeout=10000)
        page.wait_for_selector("text=sample.txt (p.1)", timeout=10000)

        # Reload page and verify authenticated session + PostgreSQL history restoration!
        page.reload(wait_until="networkidle")
        page.wait_for_selector("text=25% of 80,000 is 20,000 verified by Askio.", timeout=10000)
        page.screenshot(path="e2e-artifacts/desktop.png")

        # Verify automatic IP location badge on desktop without GPS permission prompts
        page.get_by_label("Approximate location info").click()
        page.wait_for_selector("text=Automatic IP location is unavailable", timeout=8000)
        page.screenshot(path="e2e-artifacts/location-desktop.png")
        page.get_by_label("Close location details").click()

        # Verify quota exhaustion error renders cleanly without saving partial turn
        console_count_before_quota = len(console_errors)
        page.get_by_placeholder("Message Askio...").fill("TRIGGER_QUOTA_ERROR")
        page.get_by_placeholder("Message Askio...").press("Enter")
        page.wait_for_selector("text=Groq free-tier daily quota", timeout=10000)
        page.get_by_title("Dismiss").click()
        unexpected_console_errors = console_errors[:console_count_before_quota]

        # 2. Tablet (768x1024) with unauthenticated IP-resolved Ahmedabad context via /api/health
        tablet_page = context.new_page()
        tablet_page.set_viewport_size({"width": 768, "height": 1024})
        tablet_page.add_init_script(
            "window.__geoPromptCalled = false;"
            "if (navigator.geolocation) {"
            "  navigator.geolocation.getCurrentPosition = () => { window.__geoPromptCalled = true; };"
            "  navigator.geolocation.watchPosition = () => { window.__geoPromptCalled = true; return 0; };"
            "}"
        )
        tablet_page.route(
            "**/api/health",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({
                    "status": "healthy",
                    "groq_configured": True,
                    "location": {
                        "country": "India",
                        "country_code": "IN",
                        "state_or_region": "Gujarat",
                        "district": None,
                        "city": "Ahmedabad",
                        "latitude": 23.0258,
                        "longitude": 72.5873,
                        "timezone": "Asia/Kolkata",
                        "accuracy_radius_km": 20.0,
                        "source": "ip_geolocation",
                        "confidence": "medium",
                        "detected_at": "2026-12-07T07:30:00Z",
                    },
                }),
            ),
        )
        tablet_page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        tablet_page.on("pageerror", lambda err: page_errors.append(str(err)))
        tablet_page.goto("http://localhost:3000", wait_until="networkidle")
        tablet_page.wait_for_selector("button[aria-label='Approximate location info']:has-text('Ahmedabad')", timeout=8000)
        assert tablet_page.evaluate("window.__geoPromptCalled") is False
        tablet_page.get_by_label("Approximate location info").click()
        tablet_page.wait_for_selector("text=Detected city: Ahmedabad")
        overflow_tablet = tablet_page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
        assert overflow_tablet <= 0, f"Tablet horizontal overflow: {overflow_tablet}px"
        tablet_page.screenshot(path="e2e-artifacts/location-tablet.png")
        tablet_page.get_by_label("Close location details").click()
        tablet_page.screenshot(path="e2e-artifacts/tablet.png")
        tablet_page.close()

        # 3. Mobile (375x812) - unauthenticated IP location, zero GPS prompts, zero overflow
        mobile_page = context.new_page()
        mobile_page.set_viewport_size({"width": 375, "height": 812})
        mobile_page.add_init_script(
            "window.__geoPromptCalled = false;"
            "if (navigator.geolocation) {"
            "  navigator.geolocation.getCurrentPosition = () => { window.__geoPromptCalled = true; };"
            "}"
        )
        mobile_page.route(
            "**/api/health",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({
                    "status": "healthy",
                    "groq_configured": True,
                    "location": {
                        "country": "India",
                        "country_code": "IN",
                        "state_or_region": "Gujarat",
                        "district": None,
                        "city": "Ahmedabad",
                        "latitude": 23.0258,
                        "longitude": 72.5873,
                        "timezone": "Asia/Kolkata",
                        "accuracy_radius_km": 20.0,
                        "source": "ip_geolocation",
                        "confidence": "medium",
                        "detected_at": "2026-12-07T07:30:00Z",
                    },
                }),
            ),
        )
        mobile_page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        mobile_page.on("pageerror", lambda err: page_errors.append(str(err)))
        mobile_page.goto("http://localhost:3000", wait_until="networkidle")
        assert mobile_page.evaluate("window.__geoPromptCalled") is False
        mobile_page.get_by_label("Approximate location info").click()
        mobile_page.wait_for_selector("text=Approximate location", timeout=8000)
        mobile_page.wait_for_selector("text=Detected city: Ahmedabad", timeout=8000)
        overflow_mobile = mobile_page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
        assert overflow_mobile <= 0, f"Mobile horizontal overflow: {overflow_mobile}px"
        mobile_page.screenshot(path="e2e-artifacts/location-mobile.png")
        mobile_page.get_by_label("Close location details").click()
        mobile_page.get_by_title("Open sidebar").click()
        mobile_page.wait_for_selector("text=New chat")
        mobile_page.get_by_title("Close sidebar").click()
        mobile_page.screenshot(path="e2e-artifacts/mobile.png")
        mobile_page.close()

        browser.close()

    assert not unexpected_console_errors, f"Unexpected browser console errors: {unexpected_console_errors}"
    assert not page_errors, f"Uncaught browser page errors: {page_errors}"
    print(
        f"PLAYWRIGHT_E2E_ALL_OK overflow(desktop={overflow_desktop}, tablet={overflow_tablet}, mobile={overflow_mobile}), page_errors=0"
    )


def main():
    server = ThreadingHTTPServer(("0.0.0.0", 18080), MockGroqHandler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        wait_for_services()
        run_browser_qa()
    finally:
        server.shutdown()


if __name__ == "__main__":
    main()
