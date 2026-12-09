import os
from datetime import datetime, timezone
from types import SimpleNamespace

os.environ.setdefault("JWT_SECRET", "ci-test-secret-change-this-value")

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.dependencies import current_profile
from app.db import Base, get_db
from app.main import app
from app.models import Notification, UserProfile


def test_notification_endpoints_are_user_scoped():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    Base.metadata.create_all(engine)
    db = TestingSession()
    db.add_all([
        UserProfile(id="notify-user", email="notify@example.test", first_name="Notify", last_name="User"),
        UserProfile(id="other-notify-user", email="other-notify@example.test", first_name="Other", last_name="User"),
        Notification(
            id="notify-one", user_id="notify-user", notification_type="salary.received",
            title="Salary received", message="Your salary payment was recorded.",
            data={"transaction_id": "txn-1"}, is_read=False,
        ),
        Notification(
            id="notify-two", user_id="notify-user", notification_type="split.completed",
            title="Split completed", message="Your split was completed.",
            data={"split_run_id": "run-1"}, is_read=False,
        ),
        Notification(
            id="notify-private", user_id="other-notify-user", notification_type="salary.received",
            title="Private", message="Other user's notification.",
            data={}, is_read=False,
        ),
    ])
    db.commit()
    db.close()

    def override_db():
        session = TestingSession()
        try:
            yield session
        finally:
            session.close()

    async def current_test_profile():
        return SimpleNamespace(id="notify-user")

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[current_profile] = current_test_profile

    try:
        with TestClient(app) as client:
            listing = client.get("/notifications")
            assert listing.status_code == 200
            body = listing.json()
            assert body["total"] == 2
            assert body["unread_count"] == 2
            assert len(body["items"]) == 2
            assert all(item["id"] != "notify-private" for item in body["items"])

            unread = client.get("/notifications?unread_only=true")
            assert unread.status_code == 200
            assert unread.json()["total"] == 2

            marked = client.patch("/notifications/notify-one/read")
            assert marked.status_code == 200
            assert marked.json()["is_read"] is True
            assert marked.json()["read_at"] is not None

            assert client.patch("/notifications/notify-private/read").status_code == 404

            read_all = client.post("/notifications/read-all")
            assert read_all.status_code == 200
            assert read_all.json()["updated"] == 1

            final = client.get("/notifications")
            assert final.json()["unread_count"] == 0
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(engine)
        engine.dispose()
