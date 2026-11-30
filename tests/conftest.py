from unittest.mock import patch

import pytest

import db


@pytest.fixture(autouse=True)
def temp_db(tmp_path, monkeypatch):
    """Every test gets its own empty SQLite database, even if DATABASE_URL is set in .env.

    (tests/test_postgres.py switches to Postgres itself.)
    """
    monkeypatch.setattr(db, "DATABASE_URL", None)
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.delenv("ADMIN_EMAIL", raising=False)
    db.init_db()


def google_login(client, sub="g-ann", email="ann@example.com", name="Ann", verified=True):
    """Sign this TestClient in through /auth/callback with a mocked Google answer. Returns the user id (str)."""
    import app as app_module

    async def fake_token(request):
        return {"userinfo": {"sub": sub, "email": email, "name": name, "email_verified": verified}}

    with patch.object(app_module.oauth.google, "authorize_access_token", fake_token):
        r = client.get("/auth/callback", follow_redirects=False)
    assert r.status_code == 303
    user = client.get("/me").json()["user"]
    if user is None:
        return None
    with db.connect() as conn:
        return str(conn.execute("SELECT id FROM users WHERE google_sub = ?", (sub,)).fetchone()["id"])


@pytest.fixture
def login():
    return google_login


USER = "1"  # the first signed-in user in a fresh test database
