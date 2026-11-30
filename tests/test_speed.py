"""Speed: a timeout on every Gemini call (handled like a 503), first generation split into steps,
reusing the uploaded Gemini file, and per-call logging of seconds and tries."""
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from google.genai import errors

import app as app_module
import db
import study_ai
from conftest import USER, google_login

NOTES = {"subject": "Math", "topic": "Sets", "notes": ["A set is a collection."]}
MCQS = {"mcqs": [{"question": "What is a set?", "options": ["A", "B", "C", "D"], "answer": 0, "subtopic": "Sets"}]}
CARDS = {"flashcards": [{"front": "Set?", "back": "A collection.", "subtopic": "Sets"}]}


def busy():
    return errors.ServerError(503, {"error": {"code": 503, "message": "overloaded", "status": "UNAVAILABLE"}})


def file_gone():
    return errors.ClientError(404, {"error": {"code": 404, "message": "File abc is not found.", "status": "NOT_FOUND"}})


class Gemini:
    """A fake genai.Client: each answer is a dict (returned as JSON) or an exception (raised)."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []  # (model, contents, timeout in ms)
        self.models = self.files = self

    def upload(self, file, config=None):
        return type("File", (), {"uri": "https://gemini/files/abc"})()

    def generate_content(self, model, contents, config):
        self.calls.append((model, contents, config.http_options.timeout))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return type("Response", (), {"text": json.dumps(answer)})()


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(study_ai.time, "sleep", lambda s: None)
    monkeypatch.setattr(study_ai, "MODEL", "main")
    monkeypatch.setattr(study_ai, "FALLBACKS", ["fallback"])
    monkeypatch.setattr(study_ai, "LITE_MODEL", "lite")


# ---------- timeouts and fallback ----------

@pytest.mark.parametrize("error", [httpx.ReadTimeout("slow"), busy()])
def test_timeout_or_503_retries_once_then_falls_back(error):
    gemini = Gemini(error, error, NOTES)
    assert study_ai.ask_with_fallback(gemini, ["prompt"], study_ai.validate_notes, "generate") == NOTES
    assert [model for model, _, _ in gemini.calls] == ["main", "main", "fallback"]


def test_each_feature_has_its_timeout():
    for feature, seconds in (("generate", 90), ("more_mcqs", 60), ("flashcards", 60), ("explain", 30), ("why_wrong", 30)):
        assert study_ai.config_for(feature).http_options.timeout == seconds * 1000


def test_timeout_is_sent_with_the_call():
    gemini = Gemini({"why": "because"})
    study_ai.ask_with_fallback(gemini, ["prompt"], study_ai.validate_why, "why_wrong")
    assert gemini.calls[0][2] == 30_000


def test_no_try_that_would_pass_the_deadline(monkeypatch):
    monkeypatch.setattr(study_ai, "DEADLINE_SECONDS", 60)  # less than generate's 90 s timeout
    gemini = Gemini(NOTES)
    with pytest.raises(study_ai.GenerationError, match="busy"):
        study_ai.ask_with_fallback(gemini, ["prompt"], study_ai.validate_notes, "generate")
    assert gemini.calls == []


def test_every_call_is_logged_with_try_and_seconds(monkeypatch):
    logged = []
    monkeypatch.setattr(study_ai, "usage_hook", lambda feature, model, usage: logged.append((feature, model, usage)))
    study_ai.ask_with_fallback(Gemini({"oops": 1}, NOTES), ["prompt"], study_ai.validate_notes, "generate")
    assert [(f, m, u["attempt"]) for f, m, u in logged] == [("generate", "main", 1), ("generate", "main", 2)]
    assert all(u["seconds"] is not None for _, _, u in logged)


def test_usage_page_shows_average_seconds():
    for seconds in (2.0, 4.0):
        db.log_usage("explain", "main", {"prompt_tokens": 1, "output_tokens": 1, "thinking_tokens": 0,
                                         "total_tokens": 2, "attempt": 1, "seconds": seconds})
    db.log_usage("explain", "main", {"prompt_tokens": 1, "output_tokens": 1, "thinking_tokens": 0, "total_tokens": 2})
    [row] = db.usage_summary()
    assert row["avg_seconds"] == 3.0  # rows without a time are left out


# ---------- the uploaded Gemini file is reused, with a fallback ----------

def test_image_pdf_keeps_the_gemini_file_and_steps_reuse_it():
    gemini = Gemini(NOTES, MCQS)
    data = study_ai.generate(gemini, "scan.pdf", b"%PDF-1.4 scanned")
    assert data["gemini_file"] == "https://gemini/files/abc"
    study_ai.generate_mcqs(gemini, "Math", "Sets", data["notes"], text="", gemini_file=data["gemini_file"])
    attached = gemini.calls[1][1][0]
    assert attached.file_data.file_uri == "https://gemini/files/abc"


def test_expired_gemini_file_falls_back_to_the_text():
    gemini = Gemini(file_gone(), CARDS)
    cards = study_ai.generate_flashcards(gemini, "Math", "Sets", ["n"], text="Sets are collections.",
                                         gemini_file="https://gemini/files/old")
    assert cards == CARDS["flashcards"]
    retry_contents = gemini.calls[1][1]
    assert len(retry_contents) == 1 and "Sets are collections." in retry_contents[0]  # no file part


# ---------- split endpoints: notes first, then MCQs and flashcards on their own ----------

@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(app_module, "UPLOAD_DIR", tmp_path / "uploads")
    monkeypatch.setattr(app_module, "make_client", lambda: None)
    monkeypatch.setitem(app_module.DAILY_LIMITS, "more", 0)  # the first batch must not need it
    with TestClient(app_module.app) as c:
        google_login(c)
        yield c


def test_generate_returns_notes_first_and_steps_fill_the_rest(client, monkeypatch):
    monkeypatch.setattr(app_module, "generate", lambda *a, **k: {**NOTES, "gemini_file": "https://gemini/files/abc"})
    seen = []

    def fake_more(items):
        def run(client, subject, topic, notes, existing=(), pdf_path=None, text="", gemini_file=None):
            seen.append(gemini_file)
            return items
        return run
    monkeypatch.setattr(app_module, "generate_mcqs", fake_more(MCQS["mcqs"]))
    monkeypatch.setattr(app_module, "generate_flashcards", fake_more(CARDS["flashcards"]))

    note = client.post("/generate", files={"file": ("a.pdf", b"%PDF-1.4 x", "application/pdf")}).json()
    assert note["notes"] == NOTES["notes"] and note["mcqs"] == []
    assert db.count_cards(note["id"]) == 0

    assert client.post(f"/notes/{note['id']}/mcqs").json() == {"added": 1, "mcq_count": 1}
    assert client.post(f"/notes/{note['id']}/flashcards").json() == {"added": 1, "card_count": 1}
    assert seen == ["https://gemini/files/abc"] * 2  # both steps reuse the uploaded file
    assert db.used_today("more", USER) == 0  # first batches don't count as "Generate more"
    assert client.post(f"/notes/{note['id']}/mcqs").status_code == 429  # a second batch does


def test_a_failed_step_keeps_the_others(client, monkeypatch):
    monkeypatch.setattr(app_module, "generate", lambda *a, **k: dict(NOTES))
    monkeypatch.setattr(app_module, "generate_mcqs", lambda *a, **k: (_ for _ in ()).throw(study_ai.GenerationError("busy")))
    monkeypatch.setattr(app_module, "generate_flashcards", lambda *a, **k: CARDS["flashcards"])
    note = client.post("/generate", files={"file": ("a.pdf", b"%PDF-1.4 y", "application/pdf")}).json()
    assert client.post(f"/notes/{note['id']}/mcqs").status_code == 502
    assert client.post(f"/notes/{note['id']}/flashcards").status_code == 200
    saved = db.get_note(note["id"], USER)
    assert saved["notes"] == NOTES["notes"] and db.count_cards(note["id"]) == 1  # notes and cards stay

    monkeypatch.setattr(app_module, "generate_mcqs", lambda *a, **k: MCQS["mcqs"])  # "Retry" works
    assert client.post(f"/notes/{note['id']}/mcqs").json()["mcq_count"] == 1
