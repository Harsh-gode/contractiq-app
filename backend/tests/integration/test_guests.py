"""Guests: the whole workflow without an account, and the walls between one guest and the next."""

import io
import logging
import threading
import time
from datetime import timedelta

import pytest
from docx import Document
from fastapi.testclient import TestClient

from app.auth import guests
from app.auth.limits import RateLimiter
from app.core.config import Settings
from app.domain.models import now
from app.main import create_app
from app.store import repository as repo
from app.store.memory import TABLES, IntegrityError, Store
from tests.clients import signed_in
from tests.factories import seed_reviewable_run
from tests.integration.test_accounts import ALICE, api_routes, wait_for
from tests.scripted_model import ScriptedLLM

TEXT = b"1. Termination. Either party may terminate this Agreement for convenience on 7 days' notice."
FILE = {"file": ("small.txt", TEXT)}


def enter(client, **headers):
    """The header of a new guest."""
    made = client.post("/api/guest", headers=headers)
    assert made.status_code == 201, made.text
    return {"Authorization": f"Bearer {made.json()['token']}"}


def guest_of(store, header):
    return guests.find_guest(store, header["Authorization"].removeprefix("Bearer "))


def age(store, header, **change):
    """Pretend that time has passed for this guest."""
    guest = guest_of(store, header)
    store.replace("guests", guest.model_copy(update=change))


@pytest.fixture
def held():
    """A model that waits in the first assessment until it is released."""
    entered, release = threading.Event(), threading.Event()

    def hold(_, answer):
        entered.set()
        release.wait(15)
        return answer

    yield ScriptedLLM(assessor=hold), entered, release
    release.set()


# --- The whole workflow without signing up -------------------------------------------------


def test_a_guest_can_do_a_whole_review_without_an_account():
    app = create_app(Settings(signup_code="only for accounts"), ScriptedLLM())
    with TestClient(app) as client:
        client.headers.update(enter(client))
        contract = client.post("/api/contracts/sample").json()
        assert client.get(f"/api/contracts/{contract['id']}").json()["canonical_text"]
        started = client.post(f"/api/contracts/{contract['id']}/runs")
        assert started.status_code == 202
        run = started.json()["id"]
        progress = client.get(f"/api/runs/{run}").json()
        assert {"stage", "activity", "stages_done"} <= set(progress)
        assert wait_for(client, run)["status"] == "AWAITING_REVIEW"

        views = client.get(f"/api/runs/{run}/findings").json()
        assert len(views) == 13
        assert all(v["provision"]["evidence"]["text"] for v in views if v["provision"])
        assert any(v["bundle"]["redlines"] for v in views) and not any(v["decisions"] for v in views)
        finding = next(v["bundle"]["finding"]["id"] for v in views if v["bundle"]["redlines"])
        body = {"reviewer": "Guest reviewer", "action": "REJECT", "reason": "Side letter"}
        decided = client.post(f"/api/findings/{finding}/decisions", json=body)
        assert decided.status_code == 201 and decided.json()["account"] == "guest"
        # A person still has to decide the rest
        done = client.post(f"/api/runs/{run}/complete", json={"reviewer": "Guest reviewer"})
        assert done.status_code == 409

        assert client.get(f"/api/runs/{run}/report").json()["rules"]
        word = client.get(f"/api/runs/{run}/report.docx")
        assert "Executive summary" in "\n".join(
            p.text for p in Document(io.BytesIO(word.content)).paragraphs
        )
        for part in ("audit", "stages"):
            assert client.get(f"/api/runs/{run}/{part}").status_code == 200
        assert len(client.get("/api/runs").json()) == 1

        assert client.delete(f"/api/contracts/{contract['id']}").status_code == 204
        assert client.get(f"/api/runs/{run}").status_code == 404


def test_guests_and_accounts_get_the_same_review_with_the_same_requests():
    results = []
    for as_guest in (True, False):
        llm = ScriptedLLM()
        app = create_app(Settings(), llm)
        with signed_in(app) as client:
            if as_guest:
                client.headers.update(enter(client))
            contract = client.post("/api/contracts/sample").json()["id"]
            run = client.post(f"/api/contracts/{contract}/runs").json()["id"]
            wait_for(client, run)
            views = client.get(f"/api/runs/{run}/findings").json()
        found = sorted(
            (f["rule_id"] or "", f["verdict"], f["severity"] or "", f["disposition"],
             len(v["bundle"]["redlines"]), len(v["bundle"]["checks"]))
            for v in views for f in [v["bundle"]["finding"]]
        )
        results.append((found, sorted(agent for agent, _ in llm.requests)))
    assert results[0] == results[1]


# --- Tokens --------------------------------------------------------------------------------


def test_tokens_are_unpredictable_and_never_stored_or_logged(caplog):
    caplog.set_level(logging.DEBUG)
    app = create_app(Settings())
    with TestClient(app) as client:
        headers = [enter(client) for _ in range(5)]
        tokens = [h["Authorization"].removeprefix("Bearer ") for h in headers]
        bad = client.get("/api/runs", headers={"Authorization": "Bearer secret-guess"})
        for header in headers:
            client.post("/api/contracts", files=FILE, headers=header)
    store = app.state.store
    stored = "".join(r.model_dump_json() for t in TABLES for r in store.where(t))
    assert len(set(tokens)) == 5 and min(map(len, tokens)) >= 43
    assert len({g.owner_id for g in store.where("guests")}) == 5
    assert not any(t in stored or t in caplog.text for t in tokens)
    assert "Termination. Either party" not in caplog.text
    assert bad.status_code == 401 and "secret-guess" not in bad.text + caplog.text


def test_ids_are_not_accepted_as_tokens():
    app = create_app(Settings())
    with TestClient(app) as client:
        header = enter(client)
        contract = client.post("/api/contracts", files=FILE, headers=header).json()
        guest = guest_of(app.state.store, header)
        for guess in ("", "guest", guest.id, guest.owner_id, contract["id"], contract["owner_id"]):
            for scheme in ("Bearer", "Basic"):
                answer = client.get("/api/contracts", headers={"Authorization": f"{scheme} {guess}"})
                assert answer.status_code == 401


def test_a_guest_has_no_account_rights():
    app = create_app(Settings())
    with TestClient(app) as client:
        header = enter(client)
        assert client.get("/api/account", headers=header).status_code == 401
        body = {"password": "anything at all"}
        assert client.post("/api/account/delete", json=body, headers=header).status_code == 401
    with signed_in(app) as client:  # and an account is not deleted without its password
        assert client.post("/api/guest/delete").status_code == 403
        assert client.get("/api/runs").status_code == 200


# --- One guest and the next ----------------------------------------------------------------


def test_nothing_of_one_guest_can_be_reached_by_another_or_by_an_account(store):
    run, bundles = seed_reviewable_run(store)
    app = create_app(Settings(), ScriptedLLM(), store=store)
    with TestClient(app) as client:
        owner, stranger = enter(client), enter(client)
        contract = repo.get_contract(store, run.contract_id)
        mine = contract.model_copy(update={"owner_id": guest_of(store, owner).owner_id})
        store.remove("contracts", [contract.id])
        store.add("contracts", mine)
        account = {"Authorization": f"Bearer {client.post('/api/auth/signup', json=ALICE).json()['token']}"}
        ids = {"contract_id": contract.id, "run_id": run.id,
               "finding_id": bundles["termination"].finding.id}
        bodies = {"decisions": {"reviewer": "x", "action": "REJECT", "reason": "x"},
                  "complete": {"reviewer": "x"}}
        assert client.get(f"/api/runs/{run.id}/report", headers=owner).status_code == 200
        before = {t: store.where(t) for t in TABLES if t not in ("guests", "sessions", "users")}
        checked = 0
        for method, path in api_routes(app):
            if "{" not in path:
                continue
            for other in (stranger, account):
                body = bodies.get(path.rsplit("/", 1)[-1])
                answer = client.request(method, path.format(**ids), json=body, headers=other)
                missing = client.request(
                    method, path.format(**dict.fromkeys(ids, "none")), json=body, headers=other
                )
                assert answer.status_code == missing.status_code == 404, (method, path)
                checked += 1
        assert checked >= 22
        for path in ("/api/runs", "/api/contracts"):
            assert client.get(path, headers=stranger).json() == []
        assert before == {t: store.where(t) for t in before}


def test_deleting_a_session_removes_only_that_guests_data():
    app = create_app(Settings(), ScriptedLLM())
    store = app.state.store
    with TestClient(app) as client:
        leaving, staying = enter(client), enter(client)
        ids = [client.post("/api/contracts", files=FILE, headers=h).json()["id"] for h in (leaving, staying)]
        run = client.post(f"/api/contracts/{ids[0]}/runs", headers=leaving).json()["id"]
        assert wait_for_header(client, run, leaving) == "AWAITING_REVIEW"
        assert client.post("/api/guest/delete", headers=leaving).status_code == 204
        assert client.get("/api/runs", headers=leaving).status_code == 401
        assert client.get(f"/api/contracts/{ids[1]}", headers=staying).status_code == 200
    assert [c.id for c in store.where("contracts")] == [ids[1]]
    left = {t for t in TABLES if store.where(t)}
    assert left == {"guests", "contracts", "usage"}  # usage names nobody


def wait_for_header(client, run, header):
    deadline = time.monotonic() + 20
    while (s := client.get(f"/api/runs/{run}", headers=header).json()["status"]) not in (
        "AWAITING_REVIEW", "FAILED",
    ):
        assert time.monotonic() < deadline
        time.sleep(0.02)
    return s


# --- Expiry and cleaning up ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "works"),
    [
        ({"seen_at": timedelta(hours=23)}, True),
        ({"seen_at": timedelta(hours=24)}, False),
        ({"created_at": timedelta(days=6, hours=23)}, True),
        ({"created_at": timedelta(days=7)}, False),  # however often it is used
    ],
)
def test_a_session_ends_when_unused_or_old(change, works):
    app = create_app(Settings())
    store = app.state.store
    with TestClient(app) as client:
        header = enter(client)
        client.post("/api/contracts", files=FILE, headers=header)
        age(store, header, **{name: now() - ago for name, ago in change.items()})
        answer = client.get("/api/contracts", headers=header)
        assert answer.status_code == (200 if works else 401)
        if not works:
            assert answer.json()["detail"] == "This session has ended. Start a new one to continue."
            assert client.post("/api/contracts", files=FILE, headers=enter(client)).status_code == 201
    repo.purge(store, 0)  # even when the contracts of accounts are kept for good
    assert len(store.where("guests")) == 1 and len(store.where("contracts")) == 1


def test_use_keeps_a_session_open_without_writing_every_time():
    app = create_app(Settings())
    store = app.state.store
    with TestClient(app) as client:
        header = enter(client)
        before = guest_of(store, header).seen_at
        client.get("/api/runs", headers=header)
        assert guest_of(store, header).seen_at == before
        age(store, header, seen_at=now() - timedelta(hours=20))
        client.get("/api/runs", headers=header)
        assert now() - guest_of(store, header).seen_at < timedelta(minutes=1)


def test_cleaning_up_waits_for_a_running_review(held):
    llm, entered, release = held
    app = create_app(Settings(), llm)
    store = app.state.store
    with TestClient(app) as client:
        header = enter(client)
        contract = client.post("/api/contracts/sample", headers=header).json()["id"]
        run = client.post(f"/api/contracts/{contract}/runs", headers=header).json()["id"]
        assert entered.wait(10)
        refused = client.post("/api/guest/delete", headers=header)
        assert refused.status_code == 409 and "Stop it first" in refused.json()["detail"]
        age(store, header, created_at=now() - timedelta(days=8))
        repo.purge(store, 30)
        assert repo.get_run(store, run)
        release.set()
        deadline = time.monotonic() + 15
        while repo.is_active(repo.get_run(store, run)):
            assert time.monotonic() < deadline
            time.sleep(0.02)
        repo.purge(store, 30)
    assert not store.where("guests") and not store.where("contracts") and not store.where("runs")


def test_cleaning_up_leaves_accounts_alone(store):
    run, _ = seed_reviewable_run(store)
    with signed_in(create_app(Settings(), store=store)) as client:
        age(store, enter(client), created_at=now() - timedelta(days=8))
        repo.purge(store, 30)
        assert client.get(f"/api/runs/{run.id}").status_code == 200
    assert store.where("guests") == [] and len(store.where("users")) == 1


def test_an_upload_does_not_outlive_a_session_that_ends_meanwhile(monkeypatch):
    app = create_app(Settings())
    store = app.state.store
    from app.api import routes

    real = routes.parse_contract

    def slow(name, data):
        repo.delete_guest(store, store.where("guests")[0])
        return real(name, data)

    with TestClient(app) as client:
        header = enter(client)
        monkeypatch.setattr(routes, "parse_contract", slow)
        assert client.post("/api/contracts", files=FILE, headers=header).status_code == 401
    assert store.where("contracts") == []


def test_a_session_survives_a_restart_if_the_file_does(tmp_path):
    path = tmp_path / "c.db"
    with TestClient(create_app(Settings(database=path))) as client:
        header = enter(client)
        contract = client.post("/api/contracts", files=FILE, headers=header).json()["id"]
    app = create_app(Settings(database=path))
    with TestClient(app) as client:
        assert client.get(f"/api/contracts/{contract}", headers=header).status_code == 200
        with pytest.raises(IntegrityError):
            app.state.store.replace("contracts", app.state.store.where("contracts")[0])


# --- Limits --------------------------------------------------------------------------------


def review(client, header):
    contract = client.post("/api/contracts", files=FILE, headers=header).json()["id"]
    return contract, client.post(f"/api/contracts/{contract}/runs", headers=header)


def test_a_guest_has_a_daily_number_of_reviews_that_deleting_does_not_reset():
    app = create_app(Settings(guest_runs_per_day=2), ScriptedLLM())
    with TestClient(app) as client:
        header = enter(client)
        for _ in range(2):
            contract, started = review(client, header)
            assert started.status_code == 202
            wait_for_header(client, started.json()["id"], header)
            assert client.delete(f"/api/contracts/{contract}", headers=header).status_code == 204
        _, refused = review(client, header)
        assert refused.status_code == 429 and "your 2 reviews" in refused.json()["detail"]
        assert review(client, enter(client))[1].status_code == 202  # another guest is not affected


def test_the_limit_for_everyone_still_applies_to_guests():
    app = create_app(Settings(max_runs_per_day=1, guest_runs_per_day=5), ScriptedLLM())
    with TestClient(app) as client:
        assert review(client, enter(client))[1].status_code == 202
        refused = review(client, enter(client))[1]
        assert refused.status_code == 429 and "daily limit of 1" in refused.json()["detail"]


def test_a_review_that_failed_through_nobodys_fault_is_not_counted():
    app = create_app(Settings(guest_runs_per_day=1), ScriptedLLM())
    store = app.state.store
    with TestClient(app) as client:
        header = enter(client)
        _, started = review(client, header)
        wait_for_header(client, started.json()["id"], header)
        store.remove("usage", [started.json()["id"]])  # what the runner does after an outage
        assert review(client, header)[1].status_code == 202


def test_a_guest_runs_one_review_at_a_time_even_if_asked_all_at_once(held):
    llm, entered, _ = held
    app = create_app(Settings(guest_runs_per_day=9), llm)
    with TestClient(app) as client:
        header = enter(client)
        ids = [client.post("/api/contracts", files=FILE, headers=header).json()["id"] for _ in range(4)]
        codes = []
        threads = [
            threading.Thread(target=lambda c=c: codes.append(
                client.post(f"/api/contracts/{c}/runs", headers=header).status_code))
            for c in ids * 2
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert sorted(codes) == [202] + [409] * 7
        assert len(app.state.store.where("runs")) == len(app.state.store.where("usage")) == 1


def test_uploads_are_limited_in_number_kind_and_size():
    app = create_app(Settings())
    app.state.guest_limits.uploads_each = RateLimiter(12, 3600, "Too many uploads.")
    with TestClient(app) as client:
        header = enter(client)
        for name, data, code in (("a.exe", TEXT, 422), ("a.pdf", b"MZ", 422), ("a.txt", b"x" * 10_200_000, 413)):
            sent = client.post("/api/contracts", files={"file": (name, data)}, headers=header)
            assert sent.status_code == code
        made = [client.post("/api/contracts", files=FILE, headers=header) for _ in range(11)]
        assert [m.status_code for m in made] == [201] * 10 + [409]
        assert client.delete(f"/api/contracts/{made[0].json()['id']}", headers=header).status_code == 204
        assert client.post("/api/contracts", files=FILE, headers=header).status_code == 429
        assert client.post("/api/contracts", files=FILE, headers=enter(client)).status_code == 201
        full = RateLimiter(1, 60, "busy")
        full.record("all")
        app.state.guest_limits.uploads = (app.state.guest_limits.uploads[0], full)
        assert client.post("/api/contracts", files=FILE, headers=enter(client)).status_code == 429


def test_new_sessions_are_limited_for_everyone_together():
    app = create_app(Settings())
    limits = app.state.guest_limits
    limits.sessions = (limits.sessions[0], RateLimiter(3, 3600, "busy"))
    with TestClient(app) as client:
        header = [enter(client) for _ in range(3)][0]
        refused = client.post("/api/guest")
        assert refused.status_code == 429 and int(refused.headers["retry-after"]) > 3000
        assert client.get("/api/runs", headers=header).status_code == 200  # the others carry on


def test_an_address_counts_only_from_the_header_that_was_configured():
    with TestClient(create_app(Settings())) as client:  # none: a header proves nothing
        for _ in range(12):
            enter(client, **{"X-Forwarded-For": "203.0.113.9", "CF-Connecting-IP": "203.0.113.9"})

    app = create_app(Settings(client_ip_header="CF-Connecting-IP"))
    with TestClient(app) as client:
        here = {"CF-Connecting-IP": "203.0.113.9"}
        for i in range(10):  # a faked X-Forwarded-For does not help
            enter(client, **here, **{"X-Forwarded-For": f"198.51.100.{i}"})
        assert client.post("/api/guest", headers=here).status_code == 429
        enter(client, **{"CF-Connecting-IP": "203.0.113.10"})
        for i in range(10):  # one network, many IPv6 addresses
            enter(client, **{"CF-Connecting-IP": f"2001:db8:1:2::{i:x}"})
        assert client.post(
            "/api/guest", headers={"CF-Connecting-IP": "2001:db8:1:2:ffff::1"}
        ).status_code == 429
        enter(client, **{"CF-Connecting-IP": "not an address"})


def test_new_sessions_do_not_reset_the_reviews_of_an_address():
    settings = Settings(client_ip_header="CF-Connecting-IP", guest_runs_per_day=1)
    app = create_app(settings, ScriptedLLM())
    app.state.guest_limits.reviews = RateLimiter(2, 86400, "used up")
    here = {"CF-Connecting-IP": "203.0.113.9"}
    with TestClient(app) as client:
        codes = []
        for _ in range(3):
            header = enter(client) | here
            contract = client.post("/api/contracts", files=FILE, headers=header).json()["id"]
            codes.append(client.post(f"/api/contracts/{contract}/runs", headers=header).status_code)
        assert codes == [202, 202, 429]
    assert len(app.state.store.where("runs")) == len(app.state.store.where("usage")) == 2


def test_requests_are_limited_per_guest():
    app = create_app(Settings())
    app.state.guest_limits.requests = RateLimiter(3, 60, "slow down")
    with TestClient(app) as client:
        first, second = enter(client), enter(client)
        codes = [client.get("/api/runs", headers=first).status_code for _ in range(4)]
        assert codes == [200, 200, 200, 429]
        assert client.get("/api/runs", headers=second).status_code == 200


def test_the_browser_learns_the_rules_but_no_secret():
    app = create_app(Settings(groq_api_key="", signup_code="letmein"))
    with TestClient(app) as client:
        health = client.get("/api/health").json()
        assert (health["guest_idle_hours"], health["guest_max_days"]) == (24, 7)
        assert set(client.post("/api/guest").json()) == {"token"}
    assert Store()  # an empty one still opens without guests
