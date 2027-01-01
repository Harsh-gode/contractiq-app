"""Guests in Chrome: isolation between browsers, tabs, sessions that end, limits and deleting.

Not collected by pytest. Same requirements as browser_check:

    python -m tests.e2e.guest_check [screenshot-folder]
"""

import re
import sys
import threading
from datetime import timedelta
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from app.auth import guests
from app.core.config import Settings
from app.domain.models import now
from app.main import create_app
from tests.e2e.browser_check import start
from tests.scripted_model import serve

HOME = "http://127.0.0.1:8797/"
NOTE = {"name": "note.txt", "mimeType": "text/plain",
        "buffer": b"1. Fees. Customer pays each invoice within 30 days.\n" * 4}
TOKEN = "JSON.parse(localStorage['contractiq.session']).token"


def main(shots: Path) -> None:
    model = serve(0, delay=0.2)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    app = create_app(Settings(
        groq_api_key="x", groq_base_url=f"http://127.0.0.1:{model.server_port}",
        guest_runs_per_day=1, signup_code="only for accounts",
    ))
    store = app.state.store
    start(app, 8797)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        asha, ben = (browser.new_context(viewport={"width": 1280, "height": 900}) for _ in range(2))
        page, other = asha.new_page(), ben.new_page()
        errors: list[str] = []
        for each in (page, other):
            each.on("pageerror", lambda e: errors.append(str(e)))

        # Two tabs that start at the same moment share one session
        second = asha.new_page()
        for tab in (page, second):
            tab.goto(HOME)
            expect(tab.get_by_text("No account needed")).to_be_visible()
        assert store.where("guests") == []
        page.get_by_label("Contract file").set_input_files(NOTE)
        second.get_by_label("Contract file").set_input_files(NOTE)
        for tab in (page, second):
            expect(tab.get_by_role("heading", name="Check the extracted text")).to_be_visible()
        assert len(store.where("guests")) == 1 and len(store.where("contracts")) == 2
        second.close()

        # A whole review, without any form
        page.get_by_role("button", name="Analyse Contract").click()
        expect(page.get_by_text("Risk report")).to_be_visible(timeout=30_000)
        review = page.url
        token = page.evaluate(TOKEN)
        assert token not in review and asha.cookies() == []
        with page.expect_download() as download:
            page.get_by_role("link", name="Risk report").click()
            page.get_by_role("button", name="Download for Word").click()
        assert Path(download.value.path()).read_bytes()[:2] == b"PK"

        # Another browser cannot open it, with or without a session of its own
        other.goto(review)
        expect(other.get_by_text("This page can't be opened here")).to_be_visible()
        other.get_by_role("link", name="Start a new review").click()
        other.get_by_label("Contract file").set_input_files(NOTE)
        expect(other.get_by_role("heading", name="Check the extracted text")).to_be_visible()
        assert other.evaluate(TOKEN) != token
        for url in (review, review + "/report"):
            other.goto(url)
            expect(other.get_by_text("not found")).to_be_visible()
        other.goto(HOME)
        expect(other.get_by_text("No reviews yet")).to_be_visible()

        # The daily limit is explained
        page.goto(HOME)
        page.get_by_label("Contract file").set_input_files(NOTE)
        page.get_by_role("button", name="Analyse Contract").click()
        expect(page.get_by_text("You have used your 1 reviews for today")).to_be_visible()

        # A session that ended: said plainly, and the next upload just works
        for guest in store.where("guests"):
            if guest.id == guests.token_id(token):
                store.replace("guests", guest.model_copy(
                    update={"created_at": now() - timedelta(days=8)}))
        page.goto(review)
        expect(page.get_by_role("heading", name="Your session has ended")).to_be_visible()
        page.screenshot(path=shots / "guest-ended.png")
        page.get_by_role("link", name="Start a new review").click()
        expect(page.get_by_text("Your last session has ended")).to_be_visible()
        page.get_by_label("Contract file").set_input_files(NOTE)
        expect(page.get_by_role("heading", name="Check the extracted text")).to_be_visible()
        assert page.evaluate(TOKEN) != token

        # The same when it ends while the upload page is open
        page.goto(HOME)
        expect(page.get_by_text("Uploaded, not reviewed")).to_be_visible()
        fresh = guests.token_id(page.evaluate(TOKEN))
        store.remove("guests", [fresh])  # as after a restart
        page.get_by_label("Contract file").set_input_files(NOTE)
        expect(page.get_by_role("heading", name="Check the extracted text")).to_be_visible()

        # Delete everything
        page.get_by_role("link", name="Your session").click()
        expect(page.get_by_text(re.compile("24 hours without use, and after 7 days"))).to_be_visible()
        page.screenshot(path=shots / "guest-session.png")
        mine = guests.token_id(page.evaluate(TOKEN))
        owner = store.get("guests", mine).owner_id
        page.get_by_role("button", name="Delete my session and data").click()
        page.get_by_role("button", name="Keep").click()
        page.get_by_role("button", name="Delete my session and data").click()
        page.get_by_role("button", name="Yes, delete everything").click()
        expect(page.get_by_role("button", name="Upload Your Contract")).to_be_visible()
        expect(page.get_by_text("has ended")).to_have_count(0)
        assert store.get("guests", mine) is None and store.where("contracts", owner_id=owner) == []
        assert page.evaluate("localStorage.length") == 0

        # While the server cannot be reached, the page still shows, and says so
        page.route("**/api/health", lambda route: route.abort())
        page.reload()
        expect(page.get_by_text("The server can't be reached")).to_be_visible()
        expect(page.get_by_role("button", name="Upload Your Contract")).to_be_visible()
        assert not errors, errors
        browser.close()
    print("Guest check passed")


if __name__ == "__main__":
    folder = Path(sys.argv[1] if len(sys.argv) > 1 else "screenshots")
    folder.mkdir(parents=True, exist_ok=True)
    main(folder)
