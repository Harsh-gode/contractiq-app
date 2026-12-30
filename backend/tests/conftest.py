import pytest

from app.store.memory import Store


@pytest.fixture
def store():
    return Store()
