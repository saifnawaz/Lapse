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


# ---------- stats only count subjects the user can see ----------

def test_user_without_subjects_sees_empty_today_and_progress():
    demo = db.save_note({"subject": "Math", "topic": "Sets", "mcqs": [mcq("Sets")],
                         "flashcards": [{"front": "f", "back": "b"}]})
    with TestClient(app_module.app) as c:
        c.post("/attempts", json={"note_id": demo, "question_index": 0, "chosen": 1})  # as a guest: wrong
        assert c.get("/today").json()["weakest"]["subtopic"] == "Sets"  # guests count demo content
        assert c.get("/today").json()["last_score"]["attempts"] == 1
        google_login(c)  # the attempt moves to the new account, on a demo note they haven't loaded
        assert c.get("/today").json() == {"due": 0, "weakest": None, "last_score": None, "subjects": 0}
        assert c.get("/progress").json() == []

        c.post("/demo/copy")  # once loaded, the old answer counts again (it points at their copy)
        today = c.get("/today").json()
        assert today["subjects"] == 1 and today["weakest"]["subtopic"] == "Sets"
        assert today["last_score"]["attempts"] == 1


def test_stats_ignore_demo_answers_next_to_own_subjects():
    demo = db.save_note({"subject": "Math", "topic": "Sets", "mcqs": [mcq("Sets")]})
    with TestClient(app_module.app) as c:
        c.post("/attempts", json={"note_id": demo, "question_index": 0, "chosen": 1})
        uid = google_login(c)
        db.save_note({"subject": "Physics", "topic": "Motion", "mcqs": [mcq("Speed")]}, uid)
        assert c.get("/today").json()["weakest"] is None
        assert c.get("/progress").json() == []
        [physics] = c.get("/subjects").json()
        assert physics["attempts"] == 0


# ---------- the admin manages the demo (X-Demo: 1) ----------

DEMO = {"X-Demo": "1"}


@pytest.fixture
def admin_and_user(two_users, monkeypatch):
    monkeypatch.setenv("ADMIN_EMAIL", "a@example.com")
    monkeypatch.setattr(app_module, "generate", lambda *a, **k: {
        "subject": "x", "topic": "Uploaded", "notes": ["n"], "flashcards": [], "mcqs": [mcq("Up")]})
    monkeypatch.setattr(app_module, "UPLOAD_DIR", __import__("pathlib").Path(db.DB_PATH).parent / "uploads")
    return two_users


def test_admin_can_edit_demo(admin_and_user):
    admin, _, _, _ = admin_and_user
    demo = db.save_note({"subject": "Math", "topic": "Sets", "notes": ["n"], "mcqs": [mcq("Sets")]})
    sid = db.create_subject("Math")
    assert [s["name"] for s in admin.get("/subjects", headers=DEMO).json()] == ["Math"]
    assert admin.get("/subjects").json() == []  # their own list is separate

    r = admin.post("/generate", files={"file": ("a.pdf", b"%PDF-1.4 x", "application/pdf")},
                   data={"subject": "Math"}, headers=DEMO)
    assert r.status_code == 200
    assert db.get_note(r.json()["id"]) is not None  # saved as demo content
    assert admin.post(f"/notes/{demo}/mcqs", headers=DEMO).status_code == 200
    assert len(db.get_note(demo)["mcqs"]) == 2
    assert admin.patch(f"/subjects/{sid}", json={"name": "Maths"}, headers=DEMO).json()["name"] == "Maths"
    assert admin.delete(f"/notes/{demo}", headers=DEMO).status_code == 200
    assert db.get_note(demo) is None
    assert admin.post("/demo/copy", headers=DEMO).status_code == 400


def test_normal_user_cannot_edit_demo(admin_and_user):
    _, user, _, _ = admin_and_user
    demo = db.save_note({"subject": "Math", "topic": "Sets", "notes": ["n"], "mcqs": [mcq("Sets")]})
    sid = db.create_subject("Math")
    for headers, status in (({}, 404), (DEMO, 403)):
        assert user.delete(f"/notes/{demo}", headers=headers).status_code == status
        assert user.post(f"/notes/{demo}/mcqs", headers=headers).status_code == status
        assert user.patch(f"/subjects/{sid}", json={"name": "X"}, headers=headers).status_code == status
    r = user.post("/generate", files={"file": ("a.pdf", b"%PDF-1.4 x", "application/pdf")},
                  data={"subject": "Math"}, headers=DEMO)
    assert r.status_code == 403
    with TestClient(app_module.app) as guest:
        assert guest.get("/subjects", headers=DEMO).status_code == 403
    assert len(db.get_note(demo)["mcqs"]) == 1 and db.subject_names() == ["Math"]


# ---------- the admin creates demo subjects and moves subjects in and out of the demo ----------

def test_admin_creates_demo_subject(admin_and_user):
    admin, user, _, _ = admin_and_user
    r = admin.post("/subjects", json={"name": "Chemistry"}, headers=DEMO)
    assert r.status_code == 200
    assert db.subject_names() == ["Chemistry"]  # demo
    assert admin.get("/subjects").json() == []
    assert user.post("/subjects", json={"name": "Biology"}, headers=DEMO).status_code == 403
    assert db.subject_names() == ["Chemistry"]


def test_admin_moves_subject_to_demo_and_back(admin_and_user):
    admin, user, ua, _ = admin_and_user
    nid = math_note(ua)
    admin.post("/attempts", json={"note_id": nid, "question_index": 0, "chosen": 0})
    sid = admin.get("/subjects").json()[0]["id"]

    r = admin.post(f"/subjects/{sid}/move")  # own -> demo
    assert r.status_code == 200 and r.json()["id"] == sid
    assert admin.get("/subjects").json() == []
    assert db.get_note(nid) is not None and db.get_note(nid, ua) is None
    with TestClient(app_module.app) as guest:
        [math] = guest.get("/subjects").json()
        assert math["id"] == sid and math["pdf_count"] == 1
        assert guest.get(f"/notes/{nid}").status_code == 200

    assert admin.post(f"/subjects/{sid}/move", headers=DEMO).status_code == 200  # demo -> own
    [math] = admin.get("/subjects").json()
    assert math["id"] == sid and math["attempts"] == 1  # progress kept
    assert db.get_note(nid, ua) is not None and db.subject_names() == []


def test_move_refuses_name_clash(admin_and_user):
    admin, _, ua, _ = admin_and_user
    math_note(ua)
    db.create_subject("math")  # a demo subject with the same name
    sid = admin.get("/subjects").json()[0]["id"]
    r = admin.post(f"/subjects/{sid}/move")
    assert r.status_code == 409 and "Rename one first" in r.json()["detail"]
    assert len(admin.get("/subjects").json()) == 1


def test_only_admin_can_move(admin_and_user):
    _, user, _, ub = admin_and_user
    math_note(ub)
    sid = user.get("/subjects").json()[0]["id"]
    assert user.post(f"/subjects/{sid}/move").status_code == 403
    demo_sid = db.create_subject("Physics")
    assert user.post(f"/subjects/{demo_sid}/move", headers=DEMO).status_code == 403
    with TestClient(app_module.app) as guest:
        assert guest.post(f"/subjects/{demo_sid}/move").status_code == 403
    assert db.subject_names() == ["Physics"] and len(user.get("/subjects").json()) == 1
