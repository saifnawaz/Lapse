"""Sign in with Google: callback (Google mocked), session, logout, admin, guest progress moving to the user."""
import pytest
from fastapi.testclient import TestClient

import app as app_module
import db
from conftest import google_login


def mcq(subtopic):
    return {"question": f"Q {subtopic}", "options": ["A", "B", "C", "D"], "answer": 0, "subtopic": subtopic}


@pytest.fixture
def demo():
    return db.save_note({"subject": "Math", "topic": "Sets", "mcqs": [mcq("Sets")],
                         "flashcards": [{"front": "f", "back": "b"}]})


def test_callback_creates_user_and_signs_in():
    with TestClient(app_module.app) as c:
        assert c.get("/me").json()["user"] is None
        uid = google_login(c, sub="g-1", email="ann@example.com", name="Ann")
        me = c.get("/me").json()
        assert me["user"] == {"name": "Ann", "email": "ann@example.com"} and me["admin"] is False
        cookie = c.cookies.get("lapse_session")
        assert cookie
        # Signing in again finds the same user (and updates the name).
        assert google_login(c, sub="g-1", email="ann@example.com", name="Ann B") == uid
        assert c.get("/me").json()["user"]["name"] == "Ann B"


def test_session_cookie_is_httponly_and_lax():
    with TestClient(app_module.app) as c:
        c.get("/subjects")
        async def fake_token(request):
            return {"userinfo": {"sub": "s", "email": "a@b.c", "name": "A", "email_verified": True}}
        from unittest.mock import patch
        with patch.object(app_module.oauth.google, "authorize_access_token", fake_token):
            r = c.get("/auth/callback", follow_redirects=False)
        cookie = next(h for h in r.headers.get_list("set-cookie") if h.startswith("lapse_session="))
        assert "httponly" in cookie.lower() and "samesite=lax" in cookie.lower()


def test_unverified_email_is_not_signed_in():
    with TestClient(app_module.app) as c:
        assert google_login(c, verified=False) is None
        assert c.get("/me").json()["user"] is None


def test_logout():
    with TestClient(app_module.app) as c:
        google_login(c)
        assert c.post("/auth/logout").json() == {"ok": True}
        assert c.get("/me").json()["user"] is None


def test_login_not_configured(monkeypatch):
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    with TestClient(app_module.app) as c:
        assert c.get("/auth/login", follow_redirects=False).status_code == 503


def test_guests_cannot_edit(demo):
    sid = db.create_subject("Math")
    with TestClient(app_module.app) as c:
        for method, url, kwargs in [
            ("post", "/generate", {"files": {"file": ("a.pdf", b"%PDF", "application/pdf")}}),
            ("post", "/subjects", {"json": {"name": "Physics"}}),
            ("patch", f"/subjects/{sid}", {"json": {"name": "Maths"}}),
            ("post", f"/notes/{demo}/mcqs", {}),
            ("post", f"/notes/{demo}/flashcards", {}),
            ("delete", f"/notes/{demo}", {}),
            ("post", f"/subjects/{sid}/topics/Sets/explain?regenerate=true", {}),
        ]:
            r = getattr(c, method)(url, **kwargs)
            assert r.status_code == 401, url
    assert db.get_note(demo) is not None


def test_admin_is_the_user_with_admin_email(monkeypatch):
    monkeypatch.setenv("ADMIN_EMAIL", "Boss@Example.com")
    with TestClient(app_module.app) as a, TestClient(app_module.app) as b:
        google_login(a, sub="g-boss", email="boss@example.com")
        google_login(b, sub="g-other", email="other@example.com")
        assert a.get("/me").json()["admin"] is True  # case-insensitive
        assert b.get("/me").json()["admin"] is False


def test_first_login_moves_guest_progress_and_drops_guest_id(demo):
    with TestClient(app_module.app) as c:
        c.post("/attempts", json={"note_id": demo, "question_index": 0, "chosen": 0})
        card = c.get("/cards/due").json()[0]
        c.post(f"/cards/{card['id']}/review", json={"quality": 4})
        guest_id = c.cookies.get("lapse_uid")

        uid = google_login(c)
        assert c.cookies.get("lapse_uid") != guest_id  # old guest id cleared (the next request got a new one)
        assert db.progress(user_id=uid)[0]["attempts"] == 1
        assert db.get_card(card["id"], uid)["repetitions"] == 1
        assert db.progress(user_id=guest_id) == []
        assert db.get_card(card["id"], guest_id)["repetitions"] == 0


def test_second_login_does_not_take_another_guests_progress(demo):
    with TestClient(app_module.app) as first:
        google_login(first)
    with TestClient(app_module.app) as c:
        c.post("/attempts", json={"note_id": demo, "question_index": 0, "chosen": 0})
        uid = google_login(c)  # same Google account, not a first login
        assert db.progress(user_id=uid) == []


def test_admin_first_login_gets_owner_progress(demo, monkeypatch):
    monkeypatch.setenv("ADMIN_EMAIL", "boss@example.com")
    db.save_attempt(demo, 0, "Sets", "Math", 0, True, user_id=db.OWNER)
    with TestClient(app_module.app) as c:
        uid = google_login(c, email="boss@example.com")
    assert db.progress(user_id=uid)[0]["attempts"] == 1
    assert db.progress() == []


def test_demo_link_sets_mode_and_sign_out_clears_it():
    with TestClient(app_module.app) as c:
        assert c.get("/me").json()["demo_mode"] is False  # landing page
        r = c.get("/demo", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/"
        cookie = next(h for h in r.headers.get_list("set-cookie") if h.startswith("lapse_mode="))
        assert cookie.startswith("lapse_mode=demo") and "httponly" in cookie.lower()
        assert c.get("/me").json()["demo_mode"] is True

        google_login(c)
        c.post("/auth/logout")
        me = c.get("/me").json()
        assert me["user"] is None and me["demo_mode"] is False  # back to the landing page


def test_privacy_link():
    with TestClient(app_module.app) as c:
        r = c.get("/privacy", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/#/privacy"


def test_login_link_opens_the_sign_in_page_even_in_demo_mode():
    with TestClient(app_module.app) as c:
        c.get("/demo")
        r = c.get("/login", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/#/login"
        assert c.get("/me").json()["demo_mode"] is True  # /login doesn't drop the demo choice
