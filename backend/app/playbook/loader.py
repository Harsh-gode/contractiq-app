from functools import lru_cache
from pathlib import Path

from app.domain.models import Playbook

PLAYBOOK_PATH = Path(__file__).parent / "data" / "playbook_v1.json"


@lru_cache
def load_playbook() -> Playbook:
    return Playbook.model_validate_json(PLAYBOOK_PATH.read_text(encoding="utf-8"))
