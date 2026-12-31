import pytest

from app.store.memory import Store


@pytest.fixture(autouse=True)
def no_real_database(monkeypatch):
    """Tests never open the database that the developer uses."""
    monkeypatch.setenv("CONTRACTIQ_DATABASE", ":memory:")


@pytest.fixture
def store():
    return Store()
