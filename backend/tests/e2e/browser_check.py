"""Drives the built frontend in Chrome through a whole review, as a guest without an account.

Uses the real backend and Groq adapter, with the scripted stand-in instead of a real model.
Not collected by pytest. It needs `pip install playwright`, Google Chrome and a frontend build:

    python -m tests.e2e.browser_check [screenshot-folder]
"""

import logging
import re
import sys
import threading
import time
from pathlib import Path

import uvicorn
from playwright.sync_api import expect, sync_playwright

import textwrap

from app.api.routes import SAMPLE
from app.core.config import Settings
from app.main import create_app
from tests.pdfs import IMAGE, make_pdf
from tests.scripted_model import Failure, serve


def start(app, port):
    server = uvicorn.Server(uvicorn.Config(app, port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    return server


def sign_up(page, name="Asha Rao", email="asha@example.com", password="a long test password"):
    page.goto(page.url.split("/", 3)[0] + "//" + page.url.split("/", 3)[2] + "/signin")
    page.get_by_role("button", name="Create an account").click()
    page.get_by_label("Name").fill(name)
    page.get_by_label("Email").fill(email)
    page.get_by_label("Password").fill(password)
    page.get_by_role("button", name="Create account").click()
    expect(page.get_by_role("heading", name="Know what your contract")).to_be_visible()


def main(shots: Path) -> None:
    logging.getLogger("httpx").setLevel(logging.WARNING)
    model_server = serve(0, delay=1.8)
    threading.Thread(target=model_server.serve_forever, daemon=True).start()
    settings = Settings(
        groq_api_key="test",
        groq_base_url=f"http://127.0.0.1:{model_server.server_port}",
        llm_concurrency=4,
    )
    start(create_app(settings), 8791)
    start(create_app(Settings()), 8792)
    used_up = Failure(429, text="Limit reached on tokens per day (TPD).", headers={"retry-after": "7200"})
    quota_server = serve(0, lambda body: used_up)
    threading.Thread(target=quota_server.serve_forever, daemon=True).start()
    start(
        create_app(Settings(groq_api_key="x", groq_base_url=f"http://127.0.0.1:{quota_server.server_port}")),
        8793,
    )
    text = SAMPLE.read_text(encoding="utf-8").strip().split("\n")
    contract_pdf = make_pdf([[w for p in part for w in textwrap.wrap(p, 95)] for part in (text[:6], text[6:])])

    def pdf(name: str, data: bytes) -> dict:
        return {"name": name, "mimeType": "application/pdf", "buffer": data}

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        problems: list[str] = []
        page.on("pageerror", lambda e: problems.append(str(e)))
        page.on(
            "console",
            lambda m: "Content Security Policy" in m.text and problems.append(m.text),
        )

        def shot(name: str, full: bool = False) -> None:
            page.screenshot(path=shots / f"{name}.png", full_page=full)

        page.goto("http://127.0.0.1:8791/")
        expect(page.get_by_text("not a substitute for qualified")).to_be_visible()
        expect(page.get_by_role("button", name="Upload Your Contract")).to_be_enabled()
        expect(page.get_by_label("Password")).to_have_count(0)
        assert page.evaluate("localStorage.length") == 0, "a visit alone must not open a session"
        shot("0-welcome")

        # Bad files are explained, then a good PDF is previewed before the review starts
        upload = page.get_by_label("Contract file")
        upload.set_input_files({"name": "a.rtf", "mimeType": "text/rtf", "buffer": b"x"})
        expect(page.get_by_text("Upload a .pdf, .docx or .txt file.")).to_be_visible()
        upload.set_input_files(pdf("fake.pdf", b"not a pdf"))
        expect(page.get_by_text("This file is not a PDF")).to_be_visible()
        upload.set_input_files(pdf("scan.pdf", make_pdf([[IMAGE]])))
        expect(page.get_by_text("no selectable text")).to_be_visible()
        upload.set_input_files(pdf("large.pdf", b"x" * 10_000_001))
        expect(page.get_by_text("larger than 10 MB")).to_be_visible()
        upload.set_input_files(pdf("contract.pdf", contract_pdf))
        expect(page.get_by_role("heading", name="Check the extracted text")).to_be_visible()
        expect(page.get_by_text("2 pages · 10 clauses")).to_be_visible()
        expect(page.get_by_label("Extracted text").get_by_text("Page 2")).to_be_visible()
        shot("2-preview")
        preview_url = page.url
        page.get_by_role("button", name="Analyse Contract").click()
        expect(page.get_by_role("heading", name="Reviewing the contract")).to_be_visible()
        page.wait_for_timeout(1700)
        shot("2-progress")
        expect(page.get_by_text(re.compile(r"\d+ of \d+ requests done"))).to_be_visible(timeout=15_000)
        expect(page.get_by_text("11 of 13 findings left")).to_be_visible(timeout=40_000)
        run_url = page.url

        # Reviewer name is required, and the choice of reading comes before any draft
        nav = page.get_by_label("Findings")
        nav.get_by_role("button", name="Liability cap").click()
        expect(page.get_by_text("Draft replacement")).to_have_count(0)
        shot("3-liability-ambiguity")
        page.get_by_label("The cap must be at least 12 months").check()
        expect(page.get_by_text("Draft replacement")).to_be_visible()
        expect(page.get_by_text("Uncertain result.")).to_be_visible()
        expect(page.get_by_label("Reviewer")).to_have_value("Guest reviewer")
        page.get_by_label("Reviewer").fill("")
        page.get_by_role("button", name="Accept", exact=True).click()
        expect(page.get_by_text("Enter your name in the Reviewer box")).to_be_visible()
        page.get_by_label("Reviewer").fill("Asha Rao")
        page.get_by_label("Reason").fill("Rule owner confirmed a 12-month floor")
        page.get_by_role("button", name="Accept draft").click()
        expect(page.get_by_text("Accepted draft by Asha Rao").first).to_be_visible()
        shot("4-decision-recorded")

        nav.get_by_role("button", name="Termination notice").click()
        expect(page.get_by_text("Contract wording, clause 3, page 1")).to_be_visible()
        page.wait_for_timeout(200)
        assert page.evaluate("window.scrollY") == 0, "selecting a finding scrolled the page"
        expect(page.get_by_role("button", name="Complete review")).to_be_in_viewport()
        shot("5-redline")
        page.get_by_role("button", name="Edit wording").click()
        page.get_by_label("Final wording").fill("Either party may leave on 20 days' notice.")
        page.get_by_label("Reason").fill("Commercial compromise")
        page.get_by_role("button", name="Save edited wording").click()
        expect(page.get_by_text("P-02 expects at least 30 days")).to_be_visible()

        # The draft that needs a jurisdiction cannot be accepted as it stands
        nav.get_by_role("button", name="Governing law").click()
        expect(page.get_by_role("button", name="Accept", exact=True)).to_be_disabled()
        page.get_by_role("button", name="Edit wording").click()
        page.get_by_label("Reason").fill("Neutral venue")
        expect(page.get_by_role("button", name="Save edited wording")).to_be_disabled()
        page.get_by_label("Final wording").fill("The laws of England and Wales apply.")
        page.get_by_role("button", name="Save edited wording").click()
        expect(page.get_by_text("Edited wording by Asha Rao").first).to_be_visible()

        nav.get_by_role("button", name="Indemnification").click()
        page.get_by_role("button", name="Reject", exact=True).click()
        page.get_by_label("Reason").fill("Covered by a side letter")
        page.get_by_role("button", name="Reject change").click()
        expect(page.get_by_text("Rejected change by Asha Rao").first).to_be_visible()

        # A half-finished review survives a reload
        page.reload()
        expect(page.get_by_text("7 of 13 findings left")).to_be_visible()
        expect(page.get_by_role("button", name="Complete review")).to_be_disabled()
        nav.get_by_role("button", name="Data ownership").click()
        page.get_by_role("button", name="Accept", exact=True).click()
        page.get_by_role("button", name="Accept draft").click()
        for left in range(6, 0, -1):
            expect(page.get_by_text(f"{left} of 13 findings left")).to_be_visible()
            nav.get_by_role("button", name=re.compile("No playbook rule")).first.click()
            page.get_by_role("button", name="Acknowledge", exact=True).first.click()
            page.get_by_role("button", name="Acknowledge", exact=True).last.click()
        page.get_by_role("button", name="Complete review").click()
        expect(page.get_by_text("Completed")).to_be_visible()
        expect(page.get_by_text("Change your decision")).to_have_count(0)

        page.get_by_role("link", name="Risk report").click()
        expect(page.get_by_role("heading", name="High risk")).to_have_count(0)
        expect(page.get_by_text("High risk", exact=True)).to_be_visible()
        expect(page.get_by_text("A reviewer has decided every finding")).to_be_visible()
        expect(page.get_by_text("Warning: P-02 expects at least 30 days")).to_be_visible()
        for label in ("AI recommendation", "Validator result", "Human decision"):
            expect(page.get_by_text(label).first).to_be_visible()
        shot("6-report", full=True)

        page.get_by_role("link", name="All reviews").click()
        expect(page.get_by_role("cell", name="Completed")).to_be_visible()
        shot("1-home")

        # Narrow screens must not scroll sideways
        page.set_viewport_size({"width": 390, "height": 844})
        for url in ("http://127.0.0.1:8791/", "http://127.0.0.1:8791/session", preview_url, run_url, f"{run_url}/report"):
            page.goto(url)
            page.wait_for_load_state("networkidle")
            width = page.evaluate("document.documentElement.scrollWidth")
            assert width <= 390, f"{url} is {width}px wide on a 390px screen"
        page.goto(run_url)
        page.wait_for_load_state("networkidle")
        nav.get_by_role("button", name="Governing law").click()
        expect(page.get_by_role("heading", name="Governing law")).to_be_in_viewport()

        # Unknown review, and a server without a key
        page.goto("http://127.0.0.1:8791/runs/missing")
        expect(page.get_by_text("run missing not found")).to_be_visible()
        page.goto("http://127.0.0.1:8792/")
        expect(page.get_by_text("New reviews are switched off")).to_be_visible()
        expect(page.get_by_role("button", name="Upload Your Contract")).to_be_disabled()

        # When the AI service's daily quota is gone, no retry is offered until it can work, and the
        # reason stays internal, also when another review is started
        page.goto("http://127.0.0.1:8793/")
        page.get_by_role("button", name="Use the sample contract").click()
        neutral = page.get_by_text("The review could not be completed at this time. Please try again later.")
        expect(neutral).to_be_visible(timeout=15_000)
        expect(page.get_by_role("button", name="Resume review")).to_have_count(0)
        technical = re.compile(r"groq|rate|limit|quota|token|\bAPI\b|resume after", re.I)
        assert not technical.search(page.locator("main").inner_text())
        shot("7-quota")
        page.get_by_role("link", name="All reviews").click()
        page.get_by_role("button", name="Use the sample contract").click()
        expect(neutral).to_be_visible(timeout=15_000)
        expect(page.get_by_text(re.compile("daily limit"))).to_have_count(0)

        assert not problems, problems
        browser.close()
    print("Browser check passed")


if __name__ == "__main__":
    target = Path(sys.argv[1] if len(sys.argv) > 1 else "../docs/screenshots")
    target.mkdir(parents=True, exist_ok=True)
    main(target)
