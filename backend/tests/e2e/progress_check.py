"""Watches the progress page in Chrome while a stand-in for Groq refuses, fails and recovers.

Not collected by pytest. Same requirements as browser_check:

    python -m tests.e2e.progress_check [screenshot-folder]
"""

import json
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
from tests.e2e.browser_check import start
from tests.scripted_model import AGENTS, Failure, default_reply, serve

MINUTE = "Rate limit reached on tokens per minute (TPM): Limit 8000, Used 7000, Requested 3000."


ESTIMATE = (
    "Contract extraction and review typically take about 3 minutes. "
    "Please keep this page open while the process completes."
)
NEUTRAL = "The review could not be completed at this time. Please try again later."
TECHNICAL = re.compile(r"groq|rate.?limit|token|quota|capacity|\bAPI\b|API_|retry|\d+ s\b", re.I)
INTERNAL = re.compile(
    r"rate.?limit|capacity|AI service|paused|resume|retry|trying again|problem|in about \d|\bAPI\b", re.I
)


def no_internals(page) -> None:
    """The estimate is there, and nothing about limits, countdowns or warnings."""
    expect(page.get_by_text(ESTIMATE, exact=True)).to_be_visible()
    main = page.locator("main")
    assert not (found := INTERNAL.search(main.inner_text())), found
    assert not re.search("amber|red-|yellow|orange", main.inner_html())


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
        page.get_by_label("Contract file").set_input_files(SAMPLE)
        expect(page.get_by_role("heading", name="Check the extracted text")).to_be_visible()
        preview = page.url
        other = context.new_page()
        other.goto(preview)
        page.get_by_role("button", name="Analyse Contract").click()
        activity = page.get_by_label("Current activity")
        expect(activity.get_by_text("The extraction agent is working.")).to_be_visible()
        run_url = page.url

        # Starting it again elsewhere opens the review that is running, not a second one
        other.get_by_role("button", name="Analyse Contract").click()
        expect(other).to_have_url(run_url)
        other.close()

        # A limit is not shown: only that the review goes on, and how long one usually takes
        calm = activity.get_by_text("Review in progress")
        expect(calm).to_be_visible(timeout=10_000)
        expect(page.get_by_text("is working")).to_have_count(0)
        expect(page.locator("li[aria-current=step]")).to_contain_text("Assess against the playbook")
        no_internals(page)
        page.screenshot(path=shots / "progress-waiting.png")
        body = page.locator("body").inner_text()
        assert "%" not in body, "the page shows a percentage that nobody measured"

        # A refresh and a lost connection change nothing
        page.reload()
        expect(calm).to_be_visible()
        context.set_offline(True)
        expect(activity.get_by_text("Connection lost. Trying again.")).to_be_visible(timeout=10_000)
        expect(activity.get_by_text("is working")).to_have_count(0)
        page.screenshot(path=shots / "progress-offline.png")
        context.set_offline(False)
        expect(activity.get_by_text("Connection lost")).to_have_count(0, timeout=10_000)

        # Then the review carries on, and a request that is repeated after an outage looks the same
        drafting = page.locator("li[aria-current=step]").filter(has_text="Draft replacement wording")
        expect(drafting).to_be_visible(timeout=25_000)
        expect(calm).to_be_visible()
        no_internals(page)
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
        page.get_by_role("button", name="Analyse Contract").click()
        expect(page.get_by_role("heading", name="This review did not finish")).to_be_visible()
        expect(page.get_by_text(NEUTRAL, exact=True)).to_be_visible()
        assert not TECHNICAL.search(page.locator("main").inner_text())
        page.screenshot(path=shots / "progress-failed.png")
        page.get_by_role("link", name="Back to the contract").click()
        expect(page.get_by_role("button", name="Analyse Contract")).to_be_visible()
        page.go_back()
        expect(page.get_by_text(NEUTRAL, exact=True)).to_be_visible()

        # Every reason the server can give, and one it does not know yet. Only its own are repeated.
        failure: dict = {}

        def answer(route):
            route.fulfill(json=json.loads(route.fetch().text()) | failure)

        page.route(re.compile(r"/api/runs/[^/]+$"), answer)
        secret = "Groq's rate limit of 8000 tokens was reached. Retry in 7 s. Check GROQ_API_KEY."
        for code, retryable, button in (
            ("provider_unavailable", True, "Resume review"), ("rate_limited", True, "Resume review"),
            ("daily_quota", True, "Resume review"), ("review_failed", False, "Review again"),
            ("internal", False, "Review again"), ("something_new", True, "Resume review"),
        ):
            failure.update(error_code=code, error=secret, retryable=retryable, retry_at=None)
            page.reload()
            expect(page.get_by_text(NEUTRAL, exact=True)).to_be_visible()
            expect(page.get_by_role("button", name=button)).to_be_enabled()
            assert not (found := TECHNICAL.search(page.locator("main").inner_text())), (code, found)
        failure.update(error_code="rate_limited", retry_at="2999-01-01T00:00:00Z", retryable=True)
        page.reload()
        expect(page.get_by_text(NEUTRAL, exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="Resume review")).to_have_count(0)
        assert "2999" not in page.locator("main").inner_text()
        for code in ("cancelled", "interrupted", "stopped", "deadline"):
            failure.update(error_code=code, error=f"Explained: {code}.", retry_at=None)
            page.reload()
            expect(page.get_by_text(f"Explained: {code}.")).to_be_visible()
            expect(page.get_by_role("button", name="Resume review")).to_be_enabled()

        # Waiting for another review is still shown as that
        failure.clear()
        failure.update(status="QUEUED", activity="queued", queue_ahead=2, stage="", stages_done=[])
        page.reload()
        expect(page.get_by_text("Waiting for its turn")).to_be_visible()
        expect(page.get_by_text("2 other reviews will finish first.")).to_be_visible()
        assert not errors, errors
        browser.close()
    print("Progress check passed")


if __name__ == "__main__":
    folder = Path(sys.argv[1] if len(sys.argv) > 1 else "screenshots")
    folder.mkdir(parents=True, exist_ok=True)
    main(folder)
