from pydantic import BaseModel

from app.domain.models import SavedAnswer
from app.llm.base import LLMResult
from app.store.memory import Store


class SavedAnswers:
    """One contract's finished agent answers, by a hash of the request."""

    def __init__(self, store: Store, contract_id: str) -> None:
        self._store = store
        self._contract_id = contract_id

    def get[T: BaseModel](self, key: str, schema: type[T]) -> LLMResult[T] | None:
        saved = self._store.get("answers", f"{self._contract_id}:{key}")
        if saved is None:
            return None
        parsed = schema.model_validate(saved.answer)
        return LLMResult(parsed, saved.model, saved.input_tokens, saved.output_tokens)

    def put(self, key: str, result: LLMResult) -> None:
        record = SavedAnswer(
            id=f"{self._contract_id}:{key}",
            contract_id=self._contract_id,
            answer=result.parsed.model_dump(mode="json"),
            model=result.model,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
        )
        with self._store.transaction():  # two identical requests can finish together
            if self._store.get("answers", record.id) is None:
                self._store.add("answers", record)
