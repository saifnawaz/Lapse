"""Data ownership: a user never reads or changes another user's data (404, not 403); demo content is read-only."""
import pytest
from fastapi.testclient import TestClient

import app as app_module
import db
from conftest import google_login

EXPLANATION = {"explanation": ["x"], "example": {"problem": "p", "solution": "s"}, "key_points": ["a", "b", "c"]}


def mcq(subtopic):
    return {"question": f"Q {subtopic}", "options": ["A", "B", "C", "D"], "answer": 0, "subtopic": subtopic}


def math_note(owner, topic="Sets"):
    return db.save_note({"subject": "Math", "topic": topic, "notes": [f"{owner} note"], "mcqs": [mcq(topic)],
                         "flashcards": [{"front": f"{owner} front", "back": "b"}]}, owner)


@pytest.fixture
def two_users(monkeypatch):
    monkeypatch.setattr(app_module, "make_client", lambda: None)
    monkeypatch.setattr(app_module, "explain_topic", lambda *a, **k: EXPLANATION)
    monkeypatch.setattr(app_module, "why_wrong", lambda *a, **k: "because")
    monkeypatch.setattr(app_module, "generate_mcqs", lambda *a, **k: [mcq("New")])
    monkeypatch.setattr(app_module, "generate_flashcards", lambda *a, **k: [{"front": "nf", "back": "nb"}])
    with TestClient(app_module.app) as a, TestClient(app_module.app) as b:
        ua = google_login(a, sub="g-a", email="a@example.com")
        ub = google_login(b, sub="g-b", email="b@example.com")
        yield a, b, ua, ub


def test_other_users_data_is_404_everywhere(two_users):
    a, b, ua, ub = two_users
    nid = math_note(ua)
    sid = a.get("/subjects").json()[0]["id"]
    card = a.get("/cards/due").json()[0]["id"]
    a.post(f"/subjects/{sid}/topics/Sets/explain")

    # B sees nothing of A's ...
    assert b.get("/subjects").json() == []
    assert b.get("/notes").json() == []
    assert b.get("/cards/due").json() == []
    assert b.get("/today").json()["due"] == 0
    # ... and every direct access by id is "not found".
    for method, url, kwargs in [
        ("get", f"/subjects/{sid}", {}),
        ("get", f"/subjects/{sid}/quiz", {}),
        ("patch", f"/subjects/{sid}", {"json": {"name": "Hacked"}}),
        ("post", f"/subjects/{sid}/topics/Sets/explain", {}),
        ("post", f"/subjects/{sid}/practice", {}),
        ("get", f"/notes/{nid}", {}),
        ("get", f"/notes/{nid}/cards", {}),
        ("delete", f"/notes/{nid}", {}),
        ("post", f"/notes/{nid}/mcqs", {}),
        ("post", f"/notes/{nid}/flashcards", {}),
        ("post", "/attempts", {"json": {"note_id": nid, "question_index": 0, "chosen": 0}}),
        ("post", "/why", {"json": {"note_id": nid, "question_index": 0, "chosen": 1}}),
        ("post", f"/cards/{card}/review", {"json": {"quality": 4}}),
    ]:
        assert getattr(b, method)(url, **kwargs).status_code == 404, url

    # Nothing of A's changed.
    note = db.get_note(nid, ua)
    assert note["subject"] == "Math" and len(note["mcqs"]) == 1
    assert db.count_cards(nid) == 1
    assert db.progress(user_id=ub) == []


def test_guests_do_not_see_users_content(two_users):
    a, _, ua, _ = two_users
    nid = math_note(ua)
    with TestClient(app_module.app) as guest:
        assert guest.get("/subjects").json() == []
        assert guest.get(f"/notes/{nid}").status_code == 404
        assert guest.get("/cards/due").json() == []


def test_same_subject_name_never_mixes(two_users):
    a, b, ua, ub = two_users
    math_note(ua, "Sets")
    math_note(ub, "Logic")
    db.save_note({"subject": "Math", "topic": "Demo", "mcqs": [mcq("Demo")]})  # demo, also "Math"
    for client, topic in ((a, "Sets"), (b, "Logic")):
        [subject] = client.get("/subjects").json()
        assert subject["pdf_count"] == 1 and subject["due_today"] == 1
        assert [n["topic"] for n in client.get("/notes?subject=Math").json()] == [topic]
        assert [q["subtopic"] for q in client.get(f"/subjects/{subject['id']}/quiz").json()] == [topic]
        assert [c["front"] for c in client.get("/cards/due").json()] == [f"{client is a and ua or ub} front"]


def test_rename_and_explanations_stay_with_their_owner(two_users):
    a, b, ua, ub = two_users
    math_note(ua)
    math_note(ub)
    sid_a = a.get("/subjects").json()[0]["id"]
    sid_b = b.get("/subjects").json()[0]["id"]
    a.post(f"/subjects/{sid_a}/topics/Sets/explain")
    assert b.post(f"/subjects/{sid_b}/topics/Sets/explain").json()["cached"] is False  # not A's explanation

    a.patch(f"/subjects/{sid_a}", json={"name": "Algebra"})
    assert [s["name"] for s in a.get("/subjects").json()] == ["Algebra"]
    assert [s["name"] for s in b.get("/subjects").json()] == ["Math"]
    assert db.get_explanation("Math", "Sets", ub) is not None


def test_demo_is_read_only_for_everyone(two_users):
    a, _, _, _ = two_users
    demo = db.save_note({"subject": "Math", "topic": "Sets", "mcqs": [mcq("Sets")]})
    sid = db.create_subject("Math")
    assert a.get(f"/notes/{demo}").status_code == 404  # signed-in users see their own account only
    assert a.delete(f"/notes/{demo}").status_code == 404
    assert a.patch(f"/subjects/{sid}", json={"name": "X"}).status_code == 404
    assert db.get_note(demo) is not None and db.subject_names() == ["Math"]


def test_load_demo_copies_into_own_account_and_keeps_guest_progress():
    demo = db.save_note({"subject": "Math", "topic": "Sets", "mcqs": [mcq("Sets")],
                         "flashcards": [{"front": "f", "back": "b"}]})
    with TestClient(app_module.app) as c:
        c.post("/attempts", json={"note_id": demo, "question_index": 0, "chosen": 0})
        card = c.get("/cards/due").json()[0]["id"]
        c.post(f"/cards/{card}/review", json={"quality": 4})
        uid = google_login(c)
        assert c.get("/subjects").json() == []  # new users start empty

        assert c.post("/demo/copy").json() == {"copied": 1}
        assert c.post("/demo/copy").json() == {"copied": 0}  # twice: no duplicates
        [math] = c.get("/subjects").json()
        assert math["pdf_count"] == 1 and math["attempts"] == 1
        assert math["due_today"] == 0  # the reviewed card's schedule moved to the copy
        [copy] = c.get("/notes").json()
        assert copy["id"] != demo
        assert c.get(f"/notes/{copy['id']}").json()["accuracy"]["attempts"] == 1

        # The copy is theirs to change; the demo stays as it was.
        assert c.delete(f"/notes/{copy['id']}").status_code == 200
    assert db.get_note(demo) is not None and db.count_cards(demo) == 1
    with TestClient(app_module.app) as guest:
        assert guest.post("/demo/copy").status_code == 401


def test_delete_account_removes_only_their_data(two_users):
    a, b, ua, ub = two_users
    nid_a, nid_b = math_note(ua), math_note(ub)
    for client, nid in ((a, nid_a), (b, nid_b)):
        client.post("/attempts", json={"note_id": nid, "question_index": 0, "chosen": 0})
        card = client.get("/cards/due").json()[0]["id"]
        client.post(f"/cards/{card}/review", json={"quality": 4})

    assert a.delete("/account").json() == {"deleted": True}
    assert a.get("/me").json()["user"] is None  # signed out
    assert db.get_user(ua) is None and db.get_note(nid_a, ua) is None
    with db.connect() as conn:
        for table in ("attempts", "card_state"):
            assert conn.execute(f"SELECT COUNT(*) AS n FROM {table} WHERE user_id = ?", (ua,)).fetchone()["n"] == 0
        assert conn.execute("SELECT COUNT(*) AS n FROM subjects WHERE user_id = ?", (ua,)).fetchone()["n"] == 0
    # B is untouched.
    [subject] = b.get("/subjects").json()
    assert subject["attempts"] == 1 and subject["due_today"] == 0
    assert db.count_cards(nid_b) == 1
