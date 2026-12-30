import os

import pytest


# Tests must never inherit a production DATABASE_URL by accident.
os.environ.setdefault("TOPICLAB_TESTING", "1")
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")


@pytest.fixture(autouse=True)
def isolated_skill_hub_storage(tmp_path, monkeypatch):
    monkeypatch.setenv("SKILL_HUB_STORAGE_DIR", str(tmp_path / "skill_hub_uploads"))


@pytest.fixture
def seed_jwt_users():
    """After startup, create the account rows behind integration test JWTs."""
    from sqlalchemy import text
    from app.storage.database.postgres_client import get_db_session

    def seed():
        with get_db_session() as db:
            for uid, phone in [(1, "13800138000"), (2, "13800138002"), (7, "13800138007")]:
                db.execute(text("""INSERT INTO users(id,phone,handle,password)
                    VALUES (:id,:phone,:phone,'unused')"""), {"id": uid, "phone": phone})
    return seed
