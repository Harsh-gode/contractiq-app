import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from app.api.middleware import SafetyMiddleware
from app.api.auth import router as auth_router
from app.api.routes import router
from app.auth.limits import GuestLimits, RateLimiter, TooManyRequests
from app.auth.service import AuthError, SignupError
from app.core.config import PROJECT_ROOT, Settings
from app.core.observability import Tracer
from app.ingestion.parser import MAX_BYTES, IngestionError
from app.llm.base import LLM
from app.llm.groq import GroqLLM
from app.pipeline.runner import ReviewRunner
from app.playbook.loader import load_playbook
from app.review.service import DecisionError
from app.store import repository as repo
from app.store.memory import IntegrityError, Store
from app.store.repository import NotFoundError

# The React dev server. Its proxy avoids CORS; this also allows direct calls.
DEV_ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173"]
FRONTEND = PROJECT_ROOT / "frontend" / "dist"
# The same policy as frontend/vercel.json, so a local check tests what is deployed.
CSP = (
    "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
    "connect-src 'self' https:; object-src 'none'; base-uri 'none'; form-action 'self'; "
    "frame-ancestors 'none'"
)
log = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None,
    llm: LLM | None = None,
    tracer: Tracer | None = None,
    store: Store | None = None,
) -> FastAPI:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per API call is noise
    settings = settings or Settings.from_env()
    tracer = tracer or Tracer.from_settings(settings)
    if llm is None and settings.groq_api_key:
        llm = GroqLLM(settings, tracer)

    store = store or Store(settings.database)
    if cut_off := repo.recover(store):
        log.info("%d review(s) were cut off by a restart and can be resumed.", cut_off)
    repo.purge(store, settings.retention_days)
    load_playbook()  # fail at startup, not mid-review, if the playbook is invalid

    runner = ReviewRunner(settings, store, llm, tracer) if llm else None
    if runner is None:
        log.warning("GROQ_API_KEY is not set: new reviews are disabled.")
    if settings.allowed_origins and not settings.signup_code:
        log.warning("CONTRACTIQ_SIGNUP_CODE is not set: anyone can create an account.")

    if settings.allowed_origins and not settings.client_ip_header:
        log.info("CONTRACTIQ_CLIENT_IP_HEADER is not set: limits per visitor address are off.")

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        async def clean_up() -> None:
            while True:
                await asyncio.sleep(3600)
                await asyncio.to_thread(repo.purge, store, settings.retention_days)

        cleaning = asyncio.create_task(clean_up())
        yield
        cleaning.cancel()
        if runner:
            runner.close()
        store.close()

    # The API browser is for development. A deployed server does not describe itself to strangers.
    schema = None if settings.allowed_origins else "/openapi.json"
    app = FastAPI(title="ContractIQ", lifespan=lifespan, openapi_url=schema)
    # The last one added is the outermost, so CORS headers reach every error.
    app.add_middleware(
        SafetyMiddleware,
        max_body=MAX_BYTES + 100_000,  # room for the form around the file
        message=f"This file is larger than {MAX_BYTES // 1_000_000} MB.",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[*DEV_ORIGINS, *settings.allowed_origins],
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
        expose_headers=["Retry-After"],
    )
    app.state.settings = settings
    app.state.store = store
    app.state.tracer = tracer
    app.state.runner = runner
    app.state.login_limit = RateLimiter(10, 900, "Too many failed attempts. Try again later.")
    app.state.signup_limit = RateLimiter(20, 3600, "Too many new accounts. Try again later.")
    app.state.guest_limits = GuestLimits()
    app.state.upload_limit = RateLimiter(30, 3600, "Too many uploads. Try again later.")
    app.include_router(auth_router)
    app.include_router(router)

    def error(status: int):
        def handle(_: Request, exc: Exception) -> JSONResponse:
            return JSONResponse({"detail": str(exc)}, status_code=status)

        return handle

    def too_many(_: Request, exc: TooManyRequests) -> JSONResponse:
        headers = {"Retry-After": str(exc.seconds)}
        return JSONResponse({"detail": str(exc)}, status_code=429, headers=headers)

    def invalid(_: Request, exc: RequestValidationError) -> JSONResponse:
        # FastAPI's own answer repeats the input, which can be a password.
        problems = [{"loc": e["loc"], "msg": e["msg"], "type": e["type"]} for e in exc.errors()]
        return JSONResponse({"detail": problems}, status_code=422)

    app.add_exception_handler(RequestValidationError, invalid)
    app.add_exception_handler(TooManyRequests, too_many)
    app.add_exception_handler(AuthError, error(401))
    app.add_exception_handler(SignupError, error(409))
    app.add_exception_handler(NotFoundError, error(404))
    app.add_exception_handler(IngestionError, error(422))
    app.add_exception_handler(DecisionError, error(409))
    app.add_exception_handler(IntegrityError, error(409))

    if FRONTEND.exists():
        serve_frontend(app, FRONTEND)
    return app


def serve_frontend(app: FastAPI, root: Path) -> None:
    root = root.resolve()

    @app.get("/{path:path}", include_in_schema=False)
    def frontend(path: str) -> FileResponse:
        if path.startswith("api/"):
            raise HTTPException(404, "Not found")
        file = (root / path).resolve()
        if path and file.is_file() and file.is_relative_to(root):
            return FileResponse(file)
        # Client-side routes such as /runs/123 all load the same page.
        headers = {"Cache-Control": "no-cache", "Content-Security-Policy": CSP}
        return FileResponse(root / "index.html", headers=headers)
