"""Accounts, privacy, stopping, deleting and the exported files, in Chrome.

Independent of browser_check, so both can run at once. Same requirements:

    python -m tests.e2e.account_check [output-folder]
"""

import io
import re
import sys
import threading
from pathlib import Path

from docx import Document
from playwright.sync_api import expect, sync_playwright
from pypdf import PdfReader

from app.core.config import Settings
from app.main import create_app
from tests.e2e.browser_check import sign_up, start
from tests.scripted_model import serve

NOTE = b"1. Fees. Customer pays each invoice within 30 days.\n" * 4
HOME = "http://127.0.0.1:8795/"
SIGN_IN = HOME + "signin"


def main(out: Path) -> None:
    model = serve(0, delay=0.4)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    settings = Settings(
        groq_api_key="test", groq_base_url=f"http://127.0.0.1:{model.server_port}", llm_concurrency=2
    )
    start(create_app(settings), 8795)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        problems: list[str] = []
        page.on("pageerror", lambda e: problems.append(str(e)))
        page.goto(HOME)
        page.get_by_role("link", name="Sign in").click()

        # Signing in with the wrong details, then an account made with the keyboard only
        page.get_by_label("Email").fill("asha@example.com")
        page.get_by_label("Password").fill("wrong password")
        page.keyboard.press("Enter")
        expect(page.get_by_text("The email or password is not right.")).to_be_visible()
        toggle = page.get_by_role("button", name="Create an account")
        toggle.focus()
        page.keyboard.press("Enter")
        page.get_by_label("Name").focus()
        for text in ("Asha Rao", "asha@example.com", "a long test password"):
            page.keyboard.type(text)
            page.keyboard.press("Tab")
        page.keyboard.press("Enter")
        expect(page.get_by_text("No reviews yet")).to_be_visible()

        # Stop a review, then resume it
        page.get_by_role("button", name="Use the sample contract").click()
        page.get_by_role("button", name="Stop review").click()
        expect(page.get_by_role("heading", name="Review stopped")).to_be_visible(timeout=15_000)
        page.get_by_role("button", name="Resume review").click()
        expect(page.get_by_text("11 of 13 findings left")).to_be_visible(timeout=40_000)
        run_url = page.url

        # The exported files hold every finding, once, and nothing internal
        page.get_by_role("link", name="Risk report").click()
        expect(page.get_by_role("heading", name="Executive summary")).to_be_visible()
        with page.expect_download() as download:
            page.get_by_role("button", name="Download for Word").click()
        assert download.value.suggested_filename.endswith("risk report.docx")
        word = Path(download.value.path()).read_bytes()
        (out / "report.docx").write_bytes(word)
        printed = page.pdf(path=out / "report.pdf", prefer_css_page_size=True, print_background=True)
        report = page.evaluate(
            """async (run) => (await fetch(`/api/runs/${run}/report`, {headers: {Authorization:
            `Bearer ${JSON.parse(localStorage["contractiq.session"]).token}`}})).json()""",
            run_url.rsplit("/", 1)[1],
        )
        document = Document(io.BytesIO(word))
        pages = [page.extract_text() for page in PdfReader(io.BytesIO(printed)).pages]
        for name, text in {
            "PDF": " ".join(pages),
            "Word": " ".join(x.text for x in document.paragraphs),
        }.items():
            flat = re.sub(r"\s+", "", text)
            items = [i for r in report["rules"] for i in r["items"]] + report["unmapped"]
            for item in items:
                for wanted in (item["evidence"], item["summary"], *(
                    r["text"] for r in item["recommendations"]
                )):
                    if wanted:
                        assert re.sub(r"\s+", "", wanted) in flat, f"{name} lacks: {wanted}"
                assert item["finding_id"] not in flat
            for limitation in report["limitations"]:
                assert re.sub(r"\s+", "", limitation) in flat, f"{name} lacks a limitation"
            assert "undefined" not in flat and "[object" not in flat and "Bearer" not in flat
        assert "Backtothereview" not in re.sub(r"\s+", "", " ".join(pages))
        print(f"PDF: {len(pages)} pages. Word: {len(document.paragraphs)} paragraphs")

        # Another user sees none of it
        page.get_by_role("button", name="Sign out").click()
        expect(page.get_by_role("button", name="Upload Your Contract")).to_be_visible()
        expect(page.get_by_text("Past reviews")).to_have_count(0)
        sign_up(page, "Ben", "ben@example.com")
        expect(page.get_by_text("No reviews yet")).to_be_visible()
        page.goto(run_url)
        expect(page.get_by_text("not found")).to_be_visible()
        page.goto(HOME + "account")
        page.get_by_label("Password").fill("not the password")
        page.get_by_role("button", name="Delete account and data").click()
        expect(page.get_by_text("The password is not right.")).to_be_visible()
        page.get_by_label("Password").fill("a long test password")
        page.get_by_role("button", name="Delete account and data").click()
        expect(page.get_by_text("Sign in").first).to_be_visible()
        expect(page.get_by_role("button", name="Sign out")).to_have_count(0)

        # The first user signs in again, deletes a preview and then the review
        page.goto(SIGN_IN)
        page.get_by_label("Email").fill("ASHA@example.com")
        page.get_by_label("Password").fill("a long test password")
        page.get_by_role("button", name="Sign in", exact=True).click()
        file = {"name": "note.txt", "mimeType": "text/plain", "buffer": NOTE}
        page.get_by_label("Contract file").set_input_files(file)
        expect(page.get_by_role("heading", name="Check the extracted text")).to_be_visible()
        page.get_by_role("link", name="All reviews").click()
        expect(page.get_by_role("cell", name="Stopped")).to_be_visible()
        expect(page.get_by_role("heading", name="Uploaded, not reviewed")).to_be_visible()
        page.screenshot(path=out / "8-home-with-uploads.png", full_page=True)
        page.get_by_role("button", name="Delete note.txt").click()
        page.get_by_role("button", name="Keep").click()
        page.get_by_role("button", name="Delete note.txt").click()
        page.get_by_role("button", name="Delete with all its reviews").click()
        expect(page.get_by_text("Uploaded, not reviewed")).to_have_count(0)
        page.get_by_role("button", name=re.compile("Delete meridian")).first.click()
        page.get_by_role("button", name="Delete with all its reviews").click()
        expect(page.get_by_text("No reviews yet")).to_be_visible()

        # A session that ended on the server is said to have ended
        page.evaluate(
            """fetch("/api/auth/logout", {method: "POST", headers: {Authorization:
            `Bearer ${JSON.parse(localStorage["contractiq.session"]).token}`}})"""
        )
        page.reload()
        expect(page.get_by_text("Your last session has ended")).to_be_visible()

        assert not problems, problems
        browser.close()
    print("Account check passed")


if __name__ == "__main__":
    target = Path(sys.argv[1] if len(sys.argv) > 1 else "../docs/screenshots")
    target.mkdir(parents=True, exist_ok=True)
    main(target)
