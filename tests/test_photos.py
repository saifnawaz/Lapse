"""Photo uploads: 1-10 photos make ONE note; HEIC becomes JPEG; size, count and type limits;
a clear error when too little can be read. Gemini is faked (no real calls)."""
import io
import json

import pytest
from fastapi.testclient import TestClient
from PIL import Image

import app as app_module
import db
import study_ai
from conftest import USER, google_login

NOTES = {"subject": "Physics", "topic": "Motion", "notes": ["Speed is distance over time.", "Velocity has a direction."]}
MCQS = {"mcqs": [{"question": "What is speed?", "options": ["A", "B", "C", "D"], "answer": 0, "subtopic": "Motion"}]}


def image(kind="JPEG", color="white"):
    buf = io.BytesIO()
    Image.new("RGB", (40, 30), color).save(buf, format=kind)
    return buf.getvalue()


class Gemini:
    """A fake genai.Client that records uploads and prompts."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.uploads = []  # (display name, mime type)
        self.contents = []
        self.models = self.files = self

    def upload(self, file, config=None):
        self.uploads.append((config.display_name, config.mime_type))
        return type("File", (), {"uri": f"https://gemini/files/{len(self.uploads)}"})()

    def generate_content(self, model, contents, config):
        self.contents.append(contents)
        return type("Response", (), {"text": json.dumps(self.answers.pop(0))})()


@pytest.fixture
def gemini(monkeypatch):
    fake = Gemini(NOTES, MCQS)
    monkeypatch.setattr(app_module, "make_client", lambda: fake)
    monkeypatch.setattr(study_ai.time, "sleep", lambda s: None)
    return fake


@pytest.fixture
def client():
    with TestClient(app_module.app) as c:
        google_login(c)
        yield c


def upload(client, *photos, subject="Physics"):
    files = [("photos", (f"p{i}.{kind.lower()}", data, f"image/{kind.lower()}")) for i, (kind, data) in enumerate(photos)]
    return client.post("/generate/photos", files=files, data={"subject": subject})


def test_several_photos_make_one_note_in_order(client, gemini):
    r = upload(client, ("JPEG", image()), ("PNG", image("PNG")), ("WEBP", image("WEBP")))
    assert r.status_code == 200
    note = r.json()
    assert note["notes"] == NOTES["notes"] and note["mcqs"] == []
    assert note["filename"] == "From 3 photos" and note["pdf_path"] is None
    # Uploaded to Gemini in the order chosen, with the type read from the bytes; then one prompt for all.
    assert [mime for _, mime in gemini.uploads] == ["image/jpeg", "image/png", "image/webp"]
    assert len(gemini.contents) == 1 and gemini.contents[0][-1] == study_ai.PHOTO_PROMPT
    assert "[unclear]" in study_ai.PHOTO_PROMPT and study_ai.MATH in study_ai.PHOTO_PROMPT
    assert len(db.list_notes(owner=USER)) == 1

    # The MCQ step attaches the same three Gemini files instead of uploading again.
    assert client.post(f"/notes/{note['id']}/mcqs").json()["mcq_count"] == 1
    attached = [part.file_data.file_uri for part in gemini.contents[1][:-1]]
    assert attached == ["https://gemini/files/1", "https://gemini/files/2", "https://gemini/files/3"]
    assert len(gemini.uploads) == 3


def test_heic_is_converted_to_jpeg():
    content, mime = app_module.read_photo(image("HEIF"))
    assert mime == "image/jpeg" and Image.open(io.BytesIO(content)).format == "JPEG"


def test_heic_upload_reaches_gemini_as_jpeg(client, gemini):
    assert upload(client, ("HEIF", image("HEIF"))).json()["filename"] == "From 1 photo"
    assert gemini.uploads == [("photo-1.jpeg", "image/jpeg")]


def test_photo_limits(client, gemini, monkeypatch):
    too_many = [("JPEG", image())] * (app_module.MAX_PHOTOS + 1)
    assert upload(client, *too_many).status_code == 400
    r = client.post("/generate/photos", files=[("photos", ("x.jpg", b"not an image", "image/jpeg"))])
    assert r.status_code == 400 and "JPG, PNG, WEBP or HEIC" in r.json()["detail"]
    monkeypatch.setattr(app_module, "MAX_UPLOAD_MB", 0)  # any size is over the limit now
    r = upload(client, ("JPEG", image()))
    assert r.status_code == 413 and "The limit is 0 MB." in r.json()["detail"]
    assert gemini.uploads == [] and db.list_notes(owner=USER) == []


def test_unreadable_photos_give_a_clear_error(client, monkeypatch):
    blurry = Gemini({"subject": "", "topic": "", "notes": ["[unclear]", "[unclear] [unclear]"]})
    monkeypatch.setattr(app_module, "make_client", lambda: blurry)
    r = upload(client, ("JPEG", image("JPEG", "black")))
    assert r.status_code == 502
    assert r.json()["detail"] == "Couldn't read enough from these photos. Try better light or a closer shot."
    assert db.list_notes(owner=USER) == []
    assert db.used_today("upload", USER) == 0  # a failed upload doesn't count


def test_photo_upload_counts_as_one_upload(client, gemini, monkeypatch):
    monkeypatch.setitem(app_module.DAILY_LIMITS, "upload", 1)
    assert upload(client, ("JPEG", image()), ("JPEG", image("JPEG", "gray"))).status_code == 200
    assert db.used_today("upload", USER) == 1
    assert upload(client, ("JPEG", image("JPEG", "red"))).status_code == 429
