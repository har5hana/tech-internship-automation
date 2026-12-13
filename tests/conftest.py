from __future__ import annotations
import pytest
import database

@pytest.fixture
def local_db(tmp_path, monkeypatch):
    path = tmp_path / "test.sqlite3"
    monkeypatch.setattr(database, "DB_PATH", path)
    database.initialize(path)
    yield path
