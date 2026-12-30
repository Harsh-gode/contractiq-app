import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from app.api.routes import router
from app.core.config import PROJECT_ROOT, Settings
from app.core.observability import Tracer
from app.ingestion.parser import IngestionError
from app.llm.base import LLM
from app.llm.groq import GroqLLM
from app.pipeline.runner import ReviewRunner
from app.playbook.loader import load_playbook
from app.review.service import DecisionError
from app.store.memory import IntegrityError, Store
from app.store.repository import NotFoundError

# The React dev server. Its proxy avoids CORS; this also allows direct calls.
DEV_ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173"]
FRONTEND = PROJECT_ROOT / "frontend" / "dist"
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

    store = store or Store()
    load_playbook()  # fail at startup, not mid-review, if the playbook is invalid

    runner = ReviewRunner(settings, store, llm, tracer) if llm else None
    if runner is None:
        log.warning("GROQ_API_KEY is not set: new reviews are disabled.")

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        if runner:
            runner.close()

    app = FastAPI(title="ContractIQ", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[*DEV_ORIGINS, *settings.allowed_origins],
        allow_methods=["GET", "POST"],
        allow_headers=["*"],
    )
    app.state.settings = settings
    app.state.store = store
    app.state.tracer = tracer
    app.state.runner = runner
    app.include_router(router)

    def error(status: int):
        def handle(_: Request, exc: Exception) -> JSONResponse:
            return JSONResponse({"detail": str(exc)}, status_code=status)

        return handle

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
        return FileResponse(root / "index.html", headers={"Cache-Control": "no-cache"})
