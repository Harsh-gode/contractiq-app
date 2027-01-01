"""Watches the progress page in Chrome while a stand-in for Groq refuses, fails and recovers.

Not collected by pytest. Same requirements as browser_check:

    python -m tests.e2e.progress_check [screenshot-folder]
"""

import logging
import re
import sys
import threading
import time
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from app.agents.agents import load_prompt
from app.api.routes import SAMPLE
from app.core.config import Settings
from app.main import create_app
from tests.e2e.browser_check import sign_up, start
from tests.scripted_model import AGENTS, Failure, default_reply, serve

MINUTE = "Rate limit reached on tokens per minute (TPM): Limit 8000, Used 7000, Requested 3000."


def main(shots: Path) -> None:
    logging.getLogger("httpx").setLevel(logging.WARNING)
    seen: dict[str, int] = {}
    broken = threading.Event()

    def reply(body):
        if broken.is_set():
            return Failure(401)
        agent = next(a for a in AGENTS if load_prompt(a)[0] == body["messages"][0]["content"])
        seen[agent] = seen.get(agent, 0) + 1
        if agent == "assessor" and seen[agent] == 1:
            return Failure(429, text=MINUTE, headers={"retry-after": "12"})
        if agent == "redliner" and seen[agent] == 1:
            return Failure(503, headers={"retry-after": "4"})
        time.sleep(2.5)
        return default_reply(body)

    model = serve(0, reply)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    start(
        create_app(Settings(groq_api_key="x", groq_base_url=f"http://127.0.0.1:{model.server_port}",
                            llm_concurrency=1)),
        8796,
    )
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        page = context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto("http://127.0.0.1:8796/")
        sign_up(page)
        page.get_by_label("Contract file").set_input_files(SAMPLE)
        expect(page.get_by_role("heading", name="Check the extracted text")).to_be_visible()
        preview = page.url
        other = context.new_page()
        other.goto(preview)
        page.get_by_role("button", name="Start review").click()
        activity = page.get_by_label("Current activity")
        expect(activity.get_by_text("The extraction agent is working.")).to_be_visible()
        run_url = page.url

        # Starting it again elsewhere opens the review that is running, not a second one
        other.get_by_role("button", name="Start review").click()
        expect(other).to_have_url(run_url)
        other.close()

        # A limit is shown as a wait, with Groq's own time counting down between two answers
        expect(activity.get_by_text("Waiting for AI capacity")).to_be_visible(timeout=10_000)
        text = activity.get_by_text("Your contract is safe.")
        expect(text).to_contain_text(re.compile(r"automatically in about \d+ seconds"))
        expect(page.get_by_text("is working")).to_have_count(0)

        def seconds() -> int:
            return int(re.search(r"about (\d+) second", text.inner_text())[1])

        before = seconds()
        page.screenshot(path=shots / "progress-waiting.png")
        page.wait_for_timeout(2100)
        assert 1 <= before - seconds() <= 4, "the countdown does not follow the clock"
        body = page.locator("body").inner_text()
        assert "%" not in body, "the page shows a percentage that nobody measured"

        # A refresh and a lost connection change nothing
        page.reload()
        expect(activity.get_by_text("Waiting for AI capacity")).to_be_visible()
        context.set_offline(True)
        expect(activity.get_by_text("Connection lost. Trying again.")).to_be_visible(timeout=10_000)
        expect(activity.get_by_text("is working")).to_have_count(0)
        page.screenshot(path=shots / "progress-offline.png")
        context.set_offline(False)
        expect(activity.get_by_text("Connection lost")).to_have_count(0, timeout=10_000)

        # Then the same request goes out again, and an outage is not called a capacity limit
        expect(activity.get_by_text("Trying again shortly")).to_be_visible(timeout=25_000)
        expect(activity.get_by_text("The AI service had a problem")).to_be_visible()
        expect(page.locator("li[aria-current=step]")).to_contain_text("Draft replacement wording")
        page.screenshot(path=shots / "progress-retrying.png")
        expect(activity.get_by_text("The independent validation agent is working.")).to_be_visible(
            timeout=15_000
        )
        page.screenshot(path=shots / "progress-working.png")
        expect(page.get_by_text("Review finished")).to_be_visible(timeout=25_000)
        page.reload()  # an old review is not announced as new
        expect(page.get_by_text("Awaiting your review")).to_be_visible()
        expect(page.get_by_text("Review finished")).to_have_count(0)

        # A failure is stated as one
        broken.set()
        page.goto(preview)
        page.get_by_role("button", name="Start review").click()
        expect(page.get_by_role("heading", name="This review did not finish")).to_be_visible()
        assert not errors, errors
        browser.close()
    print("Progress check passed")


if __name__ == "__main__":
    folder = Path(sys.argv[1] if len(sys.argv) > 1 else "screenshots")
    folder.mkdir(parents=True, exist_ok=True)
    main(folder)
