import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[3]


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, "").strip() or default


@dataclass(frozen=True)
class Settings:
    # Secrets are kept out of repr so they cannot reach a log line.
    groq_api_key: str = field(default="", repr=False)
    groq_base_url: str = "https://api.groq.com/openai/v1"
    model: str = "openai/gpt-oss-120b"
    effort: str = "medium"  # empty for models without reasoning
    # Groq counts this towards the tokens-per-minute limit, so a high value can block requests.
    max_completion_tokens: int = 4096
    llm_concurrency: int = 2
    max_runs_per_day: int = 30
    review_minutes: int = 60  # a review that takes longer stops and keeps its progress
    database: Path | None = None  # None keeps everything in memory
    retention_days: int = 30  # contracts and their reviews are deleted after this; 0 keeps them
    signup_code: str = field(default="", repr=False)  # empty lets anyone create an account
    allowed_origins: tuple[str, ...] = ()  # deployed frontends, besides the local one
    langfuse_public_key: str = ""
    langfuse_secret_key: str = field(default="", repr=False)
    langfuse_base_url: str = "https://cloud.langfuse.com"
    langfuse_capture_content: bool = False

    @classmethod
    def from_env(cls) -> "Settings":
        # Values already set in the environment win over the file.
        load_dotenv(PROJECT_ROOT / "backend" / ".env")
        database = _env("CONTRACTIQ_DATABASE", str(PROJECT_ROOT / "backend/data/contractiq.db"))
        return cls(
            database=None if database == ":memory:" else Path(database),
            retention_days=int(_env("CONTRACTIQ_RETENTION_DAYS", str(cls.retention_days))),
            signup_code=_env("CONTRACTIQ_SIGNUP_CODE"),
            groq_api_key=_env("GROQ_API_KEY"),
            groq_base_url=_env("GROQ_BASE_URL", cls.groq_base_url),
            model=_env("GROQ_MODEL", cls.model),
            # Set but empty means "do not send a reasoning effort".
            effort=os.environ.get("GROQ_REASONING_EFFORT", cls.effort).strip(),
            max_completion_tokens=int(
                _env("GROQ_MAX_COMPLETION_TOKENS", str(cls.max_completion_tokens))
            ),
            llm_concurrency=int(_env("CONTRACTIQ_LLM_CONCURRENCY", str(cls.llm_concurrency))),
            max_runs_per_day=int(_env("CONTRACTIQ_MAX_RUNS_PER_DAY", str(cls.max_runs_per_day))),
            review_minutes=int(
                _env("CONTRACTIQ_REVIEW_TIMEOUT_MINUTES", str(cls.review_minutes))
            ),
            allowed_origins=tuple(
                origin.strip().rstrip("/")
                for origin in _env("CONTRACTIQ_ALLOWED_ORIGINS").split(",")
                if origin.strip()
            ),
            langfuse_public_key=_env("LANGFUSE_PUBLIC_KEY"),
            langfuse_secret_key=_env("LANGFUSE_SECRET_KEY"),
            langfuse_base_url=_env("LANGFUSE_BASE_URL", cls.langfuse_base_url),
            langfuse_capture_content=_env("LANGFUSE_CAPTURE_CONTENT").lower() == "true",
        )
