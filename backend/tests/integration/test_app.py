"""Upload to human decision, through the HTTP API."""

import textwrap
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest

from app.api.routes import SAMPLE
from app.core.config import Settings
from app.llm.base import LLMUnavailable
from app.main import create_app, serve_frontend
from tests.clients import signed_in
from tests.pdfs import make_pdf
from tests.scripted_model import ScriptedLLM


def wait_for(client, run_id):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        run = client.get(f"/api/runs/{run_id}").json()
        if run["status"] in ("AWAITING_REVIEW", "FAILED"):
            return run
        time.sleep(0.05)
    raise AssertionError(f"run stuck in {run['status']}")


def test_upload_to_completed_review():
    with signed_in(create_app(Settings(), ScriptedLLM())) as client:
        files = {"file": (SAMPLE.name, SAMPLE.read_bytes())}
        contract = client.post("/api/contracts", files=files).json()
        assert client.get(f"/api/contracts/{contract['id']}").json() == contract
        started = client.post(f"/api/contracts/{contract['id']}/runs")
        assert started.status_code == 202
        run_id = started.json()["id"]
        assert wait_for(client, run_id)["status"] == "AWAITING_REVIEW"

        for view in client.get(f"/api/runs/{run_id}/findings").json():
            finding, redlines = view["bundle"]["finding"], view["bundle"]["redlines"]
            body = {"reviewer": "Asha", "reason": "Checked with Legal"}
            if finding["disposition"] == "NO_ACTION":
                continue
            if finding["reading_outcomes"]:
                body["selected_reading_id"] = "FLOOR"
            if finding["rule_id"] == "P-07":
                body |= {"action": "EDIT", "final_text": "The laws of England apply."}
            elif redlines:
                body |= {"action": "APPROVE", "redline_id": redlines[0]["id"]}
            else:
                body["action"] = "ACKNOWLEDGE"
            response = client.post(f"/api/findings/{finding['id']}/decisions", json=body)
            assert response.status_code == 201, response.text
        done = client.post(f"/api/runs/{run_id}/complete", json={"reviewer": "Asha"})
        assert done.json()["status"] == "COMPLETED"
        report = client.get(f"/api/runs/{run_id}/report").json()

        again = client.get(f"/api/runs/{run_id}/report").json()
        assert again | {"generated_at": 0} == report | {"generated_at": 0}
        [summary] = client.get("/api/runs").json()
        assert (summary["run"]["status"], summary["undecided"]) == ("COMPLETED", 0)
        events = client.get(f"/api/runs/{run_id}/audit").json()
        assert {"RUN_CREATED", "STAGE_SUCCEEDED", "FINDING_RECORDED", "DECISION_RECORDED"} <= {
            e["event_type"] for e in events
        }

    with signed_in(create_app(Settings())) as client:  # history is kept in memory only
        assert client.get("/api/runs").json() == []

    assert report["overall_risk"] == "HIGH"
    assert (report["clauses_reviewed"], report["high_risks"], report["medium_risks"]) == (10, 3, 2)
    assert report["redlines"] == 5
    termination = report["rules"][1]["items"][0]  # AI, validator and human stay separate
    assert "30 days" in termination["recommendations"][0]["text"]
    assert termination["checks_total"] > 0 and termination["failed_checks"] == []
    assert termination["decision"]["reviewer"] == "Asha"
    assert [r["rule_id"] for r in report["rules"]] == [f"P-0{i}" for i in range(1, 8)]
    assert len(report["unmapped"]) == 6
    assert report["decided"] == report["needing_decision"] == 11
    law = report["rules"][6]["items"][0]["decision"]
    assert law["final_text"] == "The laws of England apply."


@pytest.mark.parametrize(
    ("text", "warned"),
    [("Either party may leave on 20 days' notice.", True),
     ("Either party may leave on forty-five (45) days' notice.", False)],
)
def test_edit_below_the_limit_is_allowed_with_a_warning(text, warned):
    with signed_in(create_app(Settings(), ScriptedLLM())) as client:
        contract = client.post("/api/contracts/sample").json()
        run = client.post(f"/api/contracts/{contract['id']}/runs").json()
        wait_for(client, run["id"])
        views = client.get(f"/api/runs/{run['id']}/findings").json()
        finding = next(v["bundle"]["finding"] for v in views
                       if v["bundle"]["finding"]["rule_id"] == "P-02")
        body = {"reviewer": "Asha", "action": "EDIT", "reason": "Agreed", "final_text": text}
        decision = client.post(f"/api/findings/{finding['id']}/decisions", json=body).json()
        assert bool(decision["policy_warnings"]) is warned


def test_problems_are_explained():
    with signed_in(create_app(Settings())) as client:
        assert client.get("/api/health").json()["ai_configured"] is False
        bad = client.post("/api/contracts", files={"file": ("a.rtf", b"x")})
        assert (bad.status_code, bad.json()["detail"]) == (422, "Upload a .pdf, .docx or .txt file.")
        contract = client.post("/api/contracts/sample").json()
        blocked = client.post(f"/api/contracts/{contract['id']}/runs")
        assert blocked.status_code == 503 and "GROQ_API_KEY" in blocked.json()["detail"]
        assert client.post("/api/contracts/nope/runs").status_code == 404


def test_daily_limit():
    settings = Settings(max_runs_per_day=1)
    with signed_in(create_app(settings, ScriptedLLM())) as client:
        contract = client.post("/api/contracts/sample").json()
        url = f"/api/contracts/{contract['id']}/runs"
        first = client.post(url)
        assert client.post(url).status_code == 429
        wait_for(client, first.json()["id"])


def test_only_the_local_frontend_may_call_across_origins():
    with signed_in(create_app(Settings())) as client:
        for origin, allowed in (("http://localhost:5173", True), ("https://example.com", False)):
            response = client.get("/api/health", headers={"Origin": origin})
            assert (response.headers.get("access-control-allow-origin") == origin) is allowed


def test_frontend_routes_and_path_traversal(tmp_path):
    root = tmp_path / "dist"
    root.mkdir()
    (root / "index.html").write_text("home")
    (root / "app.js").write_text("script")
    (tmp_path / "secret.txt").write_text("secret")
    app = create_app(Settings())
    app.router.routes = [r for r in app.router.routes if getattr(r, "path", "") != "/{path:path}"]
    serve_frontend(app, root)
    with signed_in(app) as client:
        assert client.get("/app.js").text == "script"
        assert client.get("/runs/123").text == "home"
        assert client.get("/%2e%2e/secret.txt").text == "home"
        assert client.get("/api/unknown").status_code == 404


def test_api_key_is_never_sent_to_the_browser():
    key = "gsk_test_do_not_leak"
    settings = Settings(groq_api_key=key, groq_base_url="http://127.0.0.1:9")
    with signed_in(create_app(settings)) as client:
        contract = client.post("/api/contracts/sample").json()
        run = client.post(f"/api/contracts/{contract['id']}/runs").json()
        assert wait_for(client, run["id"])["status"] == "FAILED"
        paths = ["health", "playbook", "runs", f"runs/{run['id']}"]
        paths += [f"runs/{run['id']}/{name}" for name in ("findings", "audit", "stages")]
        for path in paths:
            response = client.get(f"/api/{path}")
            assert response.status_code == 200 and key not in response.text
        assert key not in client.get("/openapi.json").text


def test_deployed_frontend_is_allowed_when_configured(monkeypatch):
    monkeypatch.setattr("app.core.config.load_dotenv", lambda path: None)
    monkeypatch.setenv("CONTRACTIQ_ALLOWED_ORIGINS", "https://a.vercel.app/, https://b.example")
    settings = Settings.from_env()
    assert settings.allowed_origins == ("https://a.vercel.app", "https://b.example")
    with signed_in(create_app(settings, ScriptedLLM())) as client:
        ask = {"Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type"}
        for origin, status in (("https://a.vercel.app", 200), ("https://evil.vercel.app", 400)):
            response = client.options("/api/runs/x/complete", headers={"Origin": origin, **ask})
            assert response.status_code == status


ORIGIN = {"Origin": "http://localhost:5173"}


def start(client, contract_id):
    return client.post(f"/api/contracts/{contract_id}/runs")


def test_pdf_goes_from_upload_to_report_with_page_references():
    text = SAMPLE.read_text(encoding="utf-8").strip().split("\n")
    pages = [[line for p in part for line in textwrap.wrap(p, 95)] for part in (text[:6], text[6:])]
    with signed_in(create_app(Settings(), ScriptedLLM())) as client:
        contract = client.post("/api/contracts", files={"file": ("c.pdf", make_pdf(pages))}).json()
        assert contract["canonical_text"] == "\n".join(text)
        run_id = start(client, contract["id"]).json()["id"]
        assert wait_for(client, run_id)["status"] == "AWAITING_REVIEW"
        report = client.get(f"/api/runs/{run_id}/report").json()
        clauses = [i["clause"] for r in report["rules"] for i in r["items"]]
        assert "3 Termination for Convenience (page 1)" in clauses
        assert "8 Governing Law (page 2)" in clauses


def test_oversized_uploads_are_refused_while_they_arrive():
    with signed_in(create_app(Settings())) as client:
        big = {"file": ("a.txt", b"x" * 10_200_000)}
        refused = client.post("/api/contracts", files=big, headers=ORIGIN)
        assert (refused.status_code, refused.json()["detail"]) == (413, "This file is larger than 10 MB.")
        assert refused.headers["access-control-allow-origin"] == ORIGIN["Origin"]

        sent = 0

        def endless():  # no length header, so only counting can stop it
            nonlocal sent
            yield b'--b\r\nContent-Disposition: form-data; name="file"; filename="a.txt"\r\n\r\n'
            for _ in range(100):
                sent += 1
                yield b"x" * 1_000_000

        headers = {"Content-Type": "multipart/form-data; boundary=b"}
        assert client.post("/api/contracts", content=endless(), headers=headers).status_code == 413


def test_a_crash_reaches_the_browser_as_a_readable_error(monkeypatch):
    monkeypatch.setattr("app.api.routes.repo.save_contract", lambda *_: 1 / 0)
    with signed_in(create_app(Settings())) as client:
        response = client.post("/api/contracts/sample", headers=ORIGIN)
        assert response.status_code == 500 and "Something went wrong" in response.json()["detail"]
        assert response.headers["access-control-allow-origin"] == ORIGIN["Origin"]


def test_a_review_that_can_be_resumed_does_not_use_up_the_daily_limit():
    fail = [True]

    def flaky(payload, answer):
        if fail:
            raise LLMUnavailable("Groq is limiting requests.", "rate_limited")
        return answer

    llm = ScriptedLLM(redline_validator=flaky)
    with signed_in(create_app(Settings(max_runs_per_day=1, llm_concurrency=1), llm)) as client:
        contract = client.post("/api/contracts/sample").json()
        failed = wait_for(client, start(client, contract["id"]).json()["id"])
        assert (failed["status"], failed["error_code"], failed["retryable"]) == ("FAILED", "rate_limited", True)

        before, _ = len(llm.calls), fail.clear()
        resumed = wait_for(client, start(client, contract["id"]).json()["id"])
        assert resumed["status"] == "AWAITING_REVIEW"
        # Only the five draft checks were left. Everything else was kept.
        assert [agent for agent, _ in llm.calls[before:]] == ["redline_validator"] * 5
        assert start(client, contract["id"]).status_code == 429


def test_no_review_starts_while_the_daily_quota_is_used_up():
    llm = ScriptedLLM()
    llm.quota_block = lambda: LLMUnavailable(
        "Daily limit used up.", "daily_quota", retry_at=datetime.now(UTC) + timedelta(hours=1)
    )
    with signed_in(create_app(Settings(), llm)) as client:
        contract = client.post("/api/contracts/sample").json()
        refused = start(client, contract["id"])
        assert (refused.status_code, refused.json()["detail"]) == (429, "Daily limit used up.")
        assert 3500 < int(refused.headers["retry-after"]) <= 3600


def test_simultaneous_starts_cannot_pass_the_limit():
    with signed_in(create_app(Settings(max_runs_per_day=3), ScriptedLLM())) as client:
        contracts = [client.post("/api/contracts/sample").json()["id"] for _ in range(12)]
        with ThreadPoolExecutor(12) as pool:
            codes = list(pool.map(lambda c: start(client, c).status_code, contracts))
        assert codes.count(202) == 3 and codes.count(429) == 9


def test_one_contract_is_never_reviewed_twice_at_once():
    release = threading.Event()
    llm = ScriptedLLM(extractor=lambda _, answer: release.wait(10) and answer)
    with signed_in(create_app(Settings(), llm)) as client:
        contract = client.post("/api/contracts/sample").json()["id"]
        with ThreadPoolExecutor(8) as pool:
            codes = list(pool.map(lambda _: start(client, contract).status_code, range(8)))
        release.set()
        assert codes.count(202) == 1 and codes.count(409) == 7


def test_progress_and_queue_position_are_visible():
    release = threading.Event()

    def hold(payload, answer):
        release.wait(10)
        return answer

    with signed_in(create_app(Settings(), ScriptedLLM(validator=hold))) as client:
        contracts = [client.post("/api/contracts/sample").json()["id"] for _ in range(2)]
        first, second = (start(client, c).json()["id"] for c in contracts)
        deadline = time.monotonic() + 10
        while (view := client.get(f"/api/runs/{first}").json())["status"] != "VALIDATING":
            assert time.monotonic() < deadline
            time.sleep(0.02)
        waiting = client.get(f"/api/runs/{second}").json()
        release.set()
        assert view["queue_ahead"] == 0
        assert (waiting["status"], waiting["queue_ahead"]) == ("QUEUED", 1)
        wait_for(client, second)


def test_a_review_that_takes_too_long_stops_and_can_be_resumed():
    with signed_in(create_app(Settings(review_minutes=0), ScriptedLLM())) as client:
        contract = client.post("/api/contracts/sample").json()
        run = wait_for(client, start(client, contract["id"]).json()["id"])
        assert (run["status"], run["error_code"], run["retryable"]) == ("FAILED", "deadline", True)
