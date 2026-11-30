"""Daily limits: guests 10 new AI answers (200 for the whole demo); users per kind; the admin none."""
import pytest
from fastapi.testclient import TestClient

import app as app_module
import db
import study_ai
from conftest import google_login

@pytest.fixture
def note_id(monkeypatch):
    monkeypatch.setattr(app_module, "make_client", lambda: None)

    def fake_why(client, question, options, chosen, answer):
        study_ai.before_call("why_wrong")  # a real Gemini call would happen here
        study_ai.before_call("why_wrong")  # a retry: still one call for the limit
        return "because"

    monkeypatch.setattr(app_module, "why_wrong", fake_why)
    mcqs = [{"question": f"Q{i}", "options": ["A", "B", "C", "D"], "answer": 0} for i in range(5)]
    return db.save_note({"subject": "Math", "topic": "Sets", "mcqs": mcqs})


def ask(client, note_id, n):
    """The n-th different wrong answer (so each one is a new, uncached question)."""
    body = {"note_id": note_id, "question_index": n // 3, "chosen": n % 3 + 1}
    return client.post("/why", json=body)


def test_guest_gets_10_new_answers_a_day(note_id):
    with TestClient(app_module.app) as c:
        for n in range(10):
            assert ask(c, note_id, n).status_code == 200
        r = ask(c, note_id, 10)
        assert r.status_code == 429
        assert "all 10 new AI answers in this demo for today (0 left)" in r.json()["detail"]
        assert "resets at midnight UTC, in " in r.json()["detail"]
        assert ask(c, note_id, 0).json() == {"why": "because", "cached": True}  # saved answers stay free
    with TestClient(app_module.app) as other:
        assert ask(other, note_id, 10).status_code == 200  # another guest has their own 10


def test_whole_demo_limit(note_id, monkeypatch):
    monkeypatch.setattr(app_module, "TOTAL_DAILY_DEMO_CALLS", 2)
    for n in range(2):
        with TestClient(app_module.app) as c:
            assert ask(c, note_id, n).status_code == 200
    with TestClient(app_module.app) as c:
        r = ask(c, note_id, 2)
        assert r.status_code == 429
        assert r.json()["detail"] == app_module.DEMO_LIMIT_MESSAGE
    assert db.used_today("demo") == 2


def test_cached_answer_does_not_count(note_id, monkeypatch):
    monkeypatch.setattr(app_module, "why_wrong", lambda *a: "from the answer cache")  # no before_call
    with TestClient(app_module.app) as c:
        assert ask(c, note_id, 0).status_code == 200
    assert db.used_today("demo") == 0


# ---------- signed-in users: per-kind limits ----------

PDF = b"%PDF-1.4 tiny"
RESULT = {"subject": "Math", "topic": "T", "notes": ["n"], "flashcards": [],
          "mcqs": [{"question": "Q", "options": ["A", "B", "C", "D"], "answer": 0}]}


@pytest.fixture
def user(note_id, monkeypatch, tmp_path):
    monkeypatch.setattr(app_module, "UPLOAD_DIR", tmp_path / "uploads")
    monkeypatch.setattr(app_module, "generate", lambda *a, **k: dict(RESULT))
    monkeypatch.setattr(app_module, "generate_flashcards", lambda *a, **k: [{"front": f"F {db.now()}", "back": "B"}])
    monkeypatch.setattr(app_module, "generate_mcqs",
                        lambda *a, **k: [{"question": f"New {db.now()}", "options": ["A", "B", "C", "D"], "answer": 0}])
    monkeypatch.setitem(app_module.DAILY_LIMITS, "upload", 2)
    monkeypatch.setitem(app_module.DAILY_LIMITS, "more", 1)
    monkeypatch.setitem(app_module.DAILY_LIMITS, "ai", 3)
    with TestClient(app_module.app) as c:
        uid = google_login(c, email="u@example.com")
        mcqs = [{"question": f"Q{i}", "options": ["A", "B", "C", "D"], "answer": 0} for i in range(5)]
        own = db.save_note({"subject": "Math", "topic": "Sets", "mcqs": mcqs}, uid)
        yield c, own


def upload(c, name):
    return c.post("/generate", files={"file": (name, PDF + name.encode(), "application/pdf")})


def test_upload_limit(user):
    c, _ = user
    assert upload(c, "a.pdf").status_code == 200
    assert c.get("/me").json()["limits"]["upload"] == {"used": 1, "limit": 2, "left": 1}
    assert upload(c, "b.pdf").status_code == 200
    r = upload(c, "c.pdf")
    assert r.status_code == 429
    assert "all 2 uploads for today (0 left)" in r.json()["detail"]


def test_failed_upload_does_not_count(user, monkeypatch):
    c, _ = user
    monkeypatch.setattr(app_module, "generate", lambda *a, **k: (_ for _ in ()).throw(study_ai.GenerationError("x")))
    assert upload(c, "a.pdf").status_code == 502
    assert c.get("/me").json()["limits"]["upload"]["used"] == 0


def test_generate_more_limit(user):
    c, own = user
    assert c.post(f"/notes/{own}/mcqs").status_code == 200
    r = c.post(f"/notes/{own}/mcqs")
    assert r.status_code == 429 and "(0 left)" in r.json()["detail"]
    assert c.post(f"/notes/{own}/flashcards").status_code == 200  # the first batch is part of the upload
    assert c.post(f"/notes/{own}/flashcards").status_code == 429  # after that: the same counter


def test_user_ai_answer_limit(user):
    c, own = user
    for n in range(3):
        assert ask(c, own, n).status_code == 200
    r = ask(c, own, 3)
    assert r.status_code == 429 and "all 3 new AI answers for today (0 left)" in r.json()["detail"]
    assert ask(c, own, 0).json()["cached"] is True  # saved answers stay free
    assert c.get("/me").json()["limits"]["ai"] == {"used": 3, "limit": 3, "left": 0}


def test_admin_has_no_limits(user, monkeypatch):
    c, _ = user
    monkeypatch.setenv("ADMIN_EMAIL", "u@example.com")
    monkeypatch.setitem(app_module.DAILY_LIMITS, "upload", 0)
    monkeypatch.setitem(app_module.DAILY_LIMITS, "ai", 0)
    assert upload(c, "a.pdf").status_code == 200
    me = c.get("/me").json()
    assert me["admin"] is True and me["limits"] is None
    assert db.used_today("upload") == 0
