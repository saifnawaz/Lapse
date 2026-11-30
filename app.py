"""FastAPI web server.

Run with:  uvicorn app:app --reload
"""
import contextvars
import hashlib
import io
import math
import logging
import os
import secrets
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

from authlib.integrations.starlette_client import OAuth, OAuthError
from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image
from pillow_heif import register_heif_opener
from pydantic import BaseModel, Field
from starlette.middleware.sessions import SessionMiddleware

import db
import srs
import study_ai
from context import least_covered, related_context
from quiz import pick_questions, plan_practice
from study_ai import (
    GenerationError, explain_topic, extract_text, generate, generate_flashcards, generate_from_photos, generate_mcqs,
    generate_practice, make_client, read_pdf, text_for_first_generate, why_wrong,
)

MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "4"))  # Vercel accepts request bodies up to 4.5 MB
MAX_PHOTOS = 10  # one photo upload = one note
PHOTO_TYPES = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}  # HEIC/HEIF becomes JPEG
register_heif_opener()  # lets Pillow open iPhone photos (HEIC)
UPLOAD_DIR = Path("uploads")  # saved PDFs (local only), named by their SHA-256 hash
MORE_TEXT_CHARS = 9000  # "Generate more" sends at most this much PDF text (about 3k tokens)
GENERIC_ERROR = "Something went wrong while talking to the AI. Please try again."

# Daily limits per user (reset at midnight UTC). The admin has none. "ai" counts only NEW AI answers
# (explain, why wrong, practice): saved/cached answers are free and unlimited.
DAILY_LIMITS = {
    "upload": int(os.getenv("DAILY_UPLOADS", "5")),
    "more": int(os.getenv("DAILY_GENERATE_MORE", "10")),  # generate more MCQs / flashcards
    "ai": int(os.getenv("DAILY_AI_ANSWERS", "20")),
    "demo": 10,  # a guest's new AI answers
}
LIMIT_NAMES = {"upload": "uploads", "more": "\"Generate more\" runs", "ai": "new AI answers",
               "demo": "new AI answers in this demo"}
TOTAL_DAILY_DEMO_CALLS = 200  # all guests together
DEMO_LIMIT_MESSAGE = ("The demo has used all of today's new AI answers. "
                      "Saved explanations and answers still work. Try again tomorrow.")
log = logging.getLogger(__name__)
study_ai.usage_hook = db.log_usage  # every Gemini call's token counts go to the ai_usage table
study_ai.cache_get, study_ai.cache_put = db.cache_get, db.cache_put  # identical requests: no new call


class QuotaExceeded(Exception):
    pass


# Who the current AI action is for: {"request": Request or None, "counted": bool}, set by call_ai().
ai_caller = contextvars.ContextVar("ai_caller", default=None)


def spend_ai_call(feature):
    """study_ai.before_call: runs right before a real Gemini request.

    One user action counts once, however many retries or uploads it needs.
    """
    caller = ai_caller.get()
    if caller is None or caller["counted"] or caller["request"] is None:
        return
    request = caller["request"]
    kind = "ai" if signed_in_user(request) else "demo"
    if kind == "demo" and db.used_today("demo") >= TOTAL_DAILY_DEMO_CALLS:
        raise QuotaExceeded(DEMO_LIMIT_MESSAGE)
    check_quota(request, kind)
    count_use(request, kind)
    caller["counted"] = True


def next_reset():
    return datetime.combine(datetime.now(timezone.utc).date() + timedelta(days=1), time(), timezone.utc)


def quota(request, kind):
    """{used, limit, left} today for this user, or None for the admin (no limits)."""
    if is_admin(request):
        return None
    used, limit = db.used_today(kind, current_user(request)), DAILY_LIMITS[kind]
    return {"used": used, "limit": limit, "left": max(limit - used, 0)}


def check_quota(request, kind):
    """Raise QuotaExceeded (a 429 saying what's left and when it resets) if none is left today."""
    q = quota(request, kind)
    if q and q["left"] == 0:
        minutes = math.ceil((next_reset() - datetime.now(timezone.utc)).total_seconds() / 60)
        raise QuotaExceeded(f"You've used all {q['limit']} {LIMIT_NAMES[kind]} for today (0 left). "
                            f"The limit resets at midnight UTC, in {minutes // 60} h {minutes % 60} min.")


def count_use(request, kind):
    if not is_admin(request):
        db.count_use(current_user(request), kind)


study_ai.before_call = spend_ai_call


@asynccontextmanager
async def lifespan(app):
    # Local SQLite: create/upgrade tables on start. Postgres: skipped, so cold starts don't pay
    # for ~10 CREATE TABLE round trips; run "python db.py" (or migrate_to_postgres.py) once instead.
    if not db.is_postgres():
        db.init_db()
    yield


app = FastAPI(title="Lapse", lifespan=lifespan)  # Vercel's FastAPI preset serves this "app"


@app.exception_handler(QuotaExceeded)
def quota_exceeded(request: Request, e: QuotaExceeded):
    return JSONResponse(status_code=429, content={"detail": str(e)})

# On Vercel (which sets VERCEL=1) the disk is read-only, so Postgres is required.
if os.getenv("VERCEL") and not db.is_postgres():
    raise RuntimeError("DATABASE_URL is not set. On Vercel the disk is read-only, so Postgres is required.")


@app.get("/health")
def health():
    """Deploy check: which database is in use, and whether it answers."""
    kind = "postgres" if db.is_postgres() else "sqlite"
    try:
        with db.connect() as conn:
            conn.execute("SELECT 1")
    except Exception:
        log.exception("health check: database unreachable")
        return JSONResponse(status_code=503, content={"ok": False, "db": kind})
    return {"ok": True, "db": kind}


# ---------- Who is asking: a guest (cookie) or a signed-in Google user ----------

COOKIE = "lapse_uid"
COOKIE_DAYS = 365


def is_https(request: Request):
    return request.headers.get("x-forwarded-proto", request.url.scheme) == "https"


def valid_uuid(value):
    try:
        return str(uuid.UUID(value)) == value
    except (TypeError, ValueError):
        return False


@app.middleware("http")
async def guest_cookie(request: Request, call_next):
    """First visit: give the browser a random guest id in an httpOnly cookie.

    All per-user data (quiz answers, card schedules, AI limits) is stored under this id,
    so a real login later can map an account to a user_id and reuse everything.
    """
    guest_id = request.cookies.get(COOKIE)
    is_new = not valid_uuid(guest_id)
    if is_new:
        guest_id = str(uuid.uuid4())
    request.state.guest_id = guest_id
    response = await call_next(request)
    if is_new:
        response.set_cookie(COOKIE, guest_id, max_age=COOKIE_DAYS * 86400,
                            httponly=True, samesite="lax", secure=is_https(request))
    return response


# Signed session cookie (httpOnly, SameSite=Lax) holding the signed-in user's id.
SESSION_SECRET = os.getenv("SESSION_SECRET")
if db.is_postgres() and not SESSION_SECRET:
    raise RuntimeError("SESSION_SECRET is not set. Production needs it to sign the login cookie.")
app.add_middleware(
    SessionMiddleware, secret_key=SESSION_SECRET or secrets.token_hex(32),  # locally: logins end on restart
    session_cookie="lapse_session", max_age=30 * 86400, same_site="lax", https_only=db.is_postgres(),
)

oauth = OAuth()
oauth.register(
    "google", server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
    client_id=os.getenv("GOOGLE_CLIENT_ID"), client_secret=os.getenv("GOOGLE_CLIENT_SECRET"),
    client_kwargs={"scope": "openid email profile"},
)


def signed_in_user(request: Request):
    """The signed-in user's row, or None for a guest. Looked up once per request."""
    if not hasattr(request.state, "user"):
        user_id = request.session.get("user_id")
        request.state.user = db.get_user(user_id) if user_id else None  # None too if the account was deleted
    return request.state.user


def is_admin_email(email):
    admin = os.getenv("ADMIN_EMAIL", "").strip()
    return bool(admin) and (email or "").casefold() == admin.casefold()


def is_admin(request: Request):
    user = signed_in_user(request)
    return bool(user) and is_admin_email(user["email"])


def require_login(request: Request):
    """Dependency for upload, generate more, delete, create/rename subject and Regenerate."""
    if signed_in_user(request) is None:
        raise HTTPException(401, "Sign in with Google to do this.")


def current_user(request: Request):
    """user_id for per-user progress: the signed-in user's id, or the guest's cookie id."""
    user = signed_in_user(request)
    return str(user["id"]) if user else request.state.guest_id


def content_owner(request: Request):
    """Whose subjects and notes this request sees: the signed-in user's, or None = the demo (guests).

    Someone else's subject, note or card is simply not found (404). The admin manages the demo by
    sending "X-Demo: 1" (the #/demo/... pages do); anyone else sending it gets 403.
    """
    if request.headers.get("x-demo") == "1":
        if not is_admin(request):
            raise HTTPException(403, "Only the admin can manage demo content.")
        return None
    user = signed_in_user(request)
    return str(user["id"]) if user else None


def guest_id(request: Request):
    """The guest's id for a guest, else None (their own practice MCQs on demo notes: extra_mcqs)."""
    return None if signed_in_user(request) else request.state.guest_id


@app.get("/auth/login")
async def auth_login(request: Request):
    if not os.getenv("GOOGLE_CLIENT_ID"):
        raise HTTPException(503, "Google sign-in is not configured.")
    callback = str(request.url_for("auth_callback"))
    if is_https(request):
        callback = callback.replace("http://", "https://", 1)  # behind Vercel's proxy
    return await oauth.google.authorize_redirect(request, callback)


@app.get("/auth/callback")
async def auth_callback(request: Request):
    """Google sends the browser back here. A new user gets the guest's progress (quiz answers and
    card schedules; session reports are built from those), then the guest id is dropped."""
    home = RedirectResponse("/", status_code=303)
    try:
        token = await oauth.google.authorize_access_token(request)
    except OAuthError as e:
        log.warning("Google sign-in failed: %s", e)
        return home
    info = token.get("userinfo") or {}
    if not info.get("sub") or not info.get("email") or not info.get("email_verified"):
        return home  # an unverified email could otherwise claim ADMIN_EMAIL
    user, created = db.login_user(info["sub"], info["email"], info.get("name") or info["email"])
    uid = str(user["id"])
    if created:
        db.move_progress(request.state.guest_id, uid)
        if is_admin_email(user["email"]):
            db.move_progress(db.OWNER, uid)  # the admin's progress from the passcode days
        home.delete_cookie(COOKIE)
    request.session["user_id"] = user["id"]
    return home


@app.post("/auth/logout")
def auth_logout(request: Request):
    """Sign out; also forget "Try the demo", so the next visit starts at the landing page."""
    request.session.clear()
    response = JSONResponse({"ok": True})
    response.delete_cookie(MODE_COOKIE)
    return response


MODE_COOKIE = "lapse_mode"  # "demo" after "Try the demo": skip the landing page next time


@app.get("/demo", include_in_schema=False)
def try_demo(request: Request):
    """"Try the demo" (and a shareable link): remember the choice, then open Home as a guest."""
    response = RedirectResponse("/", status_code=303)
    response.set_cookie(MODE_COOKIE, "demo", max_age=COOKIE_DAYS * 86400, httponly=True, samesite="lax",
                        secure=is_https(request))
    return response


@app.get("/privacy", include_in_schema=False)
def privacy():
    return RedirectResponse("/#/privacy", status_code=303)


@app.get("/login", include_in_schema=False)
def login_page():
    """The sign-in page, also for demo visitors and signed-in users (the header's "Sign in" goes here)."""
    return RedirectResponse("/#/login", status_code=303)


@app.delete("/account", dependencies=[Depends(require_login)])
def delete_account(request: Request, uid: str = Depends(current_user)):
    """Settings > "Delete my account and data": everything the user owns, their progress and the account."""
    for path in db.delete_user(uid):
        remove_pdf_if_unused(path)
    request.session.clear()
    return {"deleted": True}


@app.get("/me")
def me(request: Request):
    """What the page should show: the signed-in user (None for a guest) and whether they're the admin."""
    user = signed_in_user(request)
    limits = None
    if user and not is_admin(request):
        limits = {kind: quota(request, kind) for kind in ("upload", "more", "ai")}
    return {"user": user and {"name": user["name"], "email": user["email"]}, "admin": is_admin(request),
            "limits": limits, "resets_at": next_reset().isoformat(),
            "demo_mode": request.cookies.get(MODE_COOKIE) == "demo"}


def saves_pdfs():
    """Locally the PDF is kept in uploads/. In production (Postgres, read-only disk on Vercel)
    nothing is written to files: only the PDF's extracted text is stored, in the database."""
    return not db.is_postgres()


def remove_pdf_if_unused(pdf_path):
    """Delete a saved PDF unless another note still uses it (same file = same hash)."""
    if pdf_path and db.count_notes_with_pdf(pdf_path) == 0:
        Path(pdf_path).unlink(missing_ok=True)


@app.post("/generate", dependencies=[Depends(require_login)])
def generate_notes(
    request: Request,
    file: UploadFile = File(...),
    subject: str = Form(""),
    force: bool = Form(False),  # True = "yes, generate again" after a duplicate warning
    owner: str | None = Depends(content_owner),
):
    check_quota(request, "upload")
    if not (file.filename or "").lower().endswith(".pdf"):
        raise HTTPException(400, "Please upload a PDF file.")

    # Read the upload ONCE. These same bytes are hashed, saved and sent to Gemini.
    content = file.file.read()
    if not content:
        raise HTTPException(400, "The uploaded file is empty")
    if len(content) > MAX_UPLOAD_MB * 1024 * 1024:
        size = -(-len(content) * 10 // (1024 * 1024)) / 10  # rounded up: 4.01 MB shows as 4.1
        raise HTTPException(413, f"This PDF is {size:.1f} MB. The limit is {MAX_UPLOAD_MB} MB.")

    # Same bytes = same hash, so this finds the same PDF even if it was renamed.
    pdf_hash = hashlib.sha256(content).hexdigest()
    subject = db.canonical_subject(subject, owner)
    duplicate = None if force else already_uploaded(subject, pdf_hash, owner, "This PDF")
    if duplicate:
        return duplicate

    # Locally, keep the PDF (named by its hash) so we can make more questions from it later.
    pdf_path = None
    if saves_pdfs():
        UPLOAD_DIR.mkdir(exist_ok=True)
        pdf_path = (UPLOAD_DIR / f"{pdf_hash}.pdf").as_posix()
        Path(pdf_path).write_bytes(content)
        saved_size = Path(pdf_path).stat().st_size
        if saved_size != len(content):
            remove_pdf_if_unused(pdf_path)
            log.error("saved %s is %d bytes, upload was %d", pdf_path, saved_size, len(content))
            raise HTTPException(500, "The PDF couldn't be saved. Please try again.")
    info = read_pdf(content)  # once; later calls use info["text"] instead of the PDF
    text = info["text"]
    try:
        # The bytes are sent from memory; the name is only Gemini's display name.
        data = generate(make_client(), pdf_path or Path(file.filename).name, content,
                        text_for_first_generate(info))
    except Exception as e:
        remove_pdf_if_unused(pdf_path)
        if isinstance(e, GenerationError):
            raise HTTPException(502, str(e))
        # Anything unexpected (network, Gemini SDK, ...) still gets a readable message.
        log.exception("generate failed")
        raise HTTPException(502, GENERIC_ERROR)

    if subject:
        data["subject"] = subject  # user's choice wins over Gemini's guess
    data.update(filename=file.filename, pdf_path=pdf_path, pdf_hash=pdf_hash, source_text=text)

    # Notes only, so the page opens quickly; the page then calls /notes/{id}/mcqs and /flashcards.
    note_id = db.save_note({**data, "mcqs": [], "flashcards": []}, owner)
    count_use(request, "upload")
    return public_note(db.get_note(note_id, owner))


def already_uploaded(subject, upload_hash, owner, what):
    """A 409 answer if the same file(s) are already a note in this subject (the page asks first), else None."""
    existing = subject and db.find_note_by_hash(subject, upload_hash, owner)
    if not existing:
        return None
    return JSONResponse(status_code=409, content={
        "detail": f'{what} {"is" if what == "This PDF" else "are"} already in {subject} as "{existing["topic"]}".',
        "duplicate_of": existing["id"],
    })


def read_photo(content):
    """(bytes, mime type) that Gemini reads. The type comes from the bytes, not the file name;
    HEIC/HEIF is converted to JPEG. Anything else is a 400."""
    try:
        image = Image.open(io.BytesIO(content))
        kind = image.format
        if kind == "HEIF":
            out = io.BytesIO()
            image.convert("RGB").save(out, "JPEG", quality=85)
            return out.getvalue(), "image/jpeg"
    except Exception:  # not an image, or too big to open safely
        kind = None
    if kind not in PHOTO_TYPES:
        raise HTTPException(400, "Photos must be JPG, PNG, WEBP or HEIC.")
    return content, PHOTO_TYPES[kind]


@app.post("/generate/photos", dependencies=[Depends(require_login)])
def generate_notes_from_photos(
    request: Request,
    photos: list[UploadFile] = File(...),  # in the order chosen; all of them make ONE note
    subject: str = Form(""),
    force: bool = Form(False),
    owner: str | None = Depends(content_owner),
):
    """Like /generate, from 1-10 photos (handwritten notes, a whiteboard, textbook pages).
    Nothing is stored on disk: only the text and the Gemini file ids. Counts as one upload."""
    check_quota(request, "upload")
    if not 1 <= len(photos) <= MAX_PHOTOS:
        raise HTTPException(400, f"Choose 1 to {MAX_PHOTOS} photos.")
    contents = [p.file.read() for p in photos]
    if not all(contents):
        raise HTTPException(400, "One of the photos is empty.")
    total = sum(len(c) for c in contents)
    if total > MAX_UPLOAD_MB * 1024 * 1024:
        size = -(-total * 10 // (1024 * 1024)) / 10
        raise HTTPException(413, f"These photos are {size:.1f} MB together. The limit is {MAX_UPLOAD_MB} MB.")
    images = [read_photo(c) for c in contents]
    photos_hash = hashlib.sha256(b"".join(hashlib.sha256(c).digest() for c, _ in images)).hexdigest()
    subject = db.canonical_subject(subject, owner)
    duplicate = None if force else already_uploaded(subject, photos_hash, owner, "These photos")
    if duplicate:
        return duplicate

    data = call_ai("generate photos", generate_from_photos, images)
    if subject:
        data["subject"] = subject
    n = len(images)
    note_id = db.save_note({**data, "mcqs": [], "flashcards": [], "filename": f"From {n} photo{'s' if n > 1 else ''}",
                            "pdf_hash": photos_hash, "source_text": ""}, owner)
    count_use(request, "upload")
    return public_note(db.get_note(note_id, owner))


def public_note(note):
    """A note for the page: without the (long) extracted PDF text."""
    note.pop("source_text", None)
    return note


def source_text(note):
    """The note's PDF text. Older notes get it extracted from the saved PDF now, once."""
    if note["source_text"] is None and note["pdf_path"] and Path(note["pdf_path"]).exists():
        note["source_text"] = extract_text(Path(note["pdf_path"]).read_bytes())
        db.set_source_text(note["id"], note["source_text"])
    return note["source_text"] or ""


# ---------- Subjects ----------

@app.get("/subjects")
def list_subjects(uid: str = Depends(current_user), owner: str | None = Depends(content_owner)):
    """Subject cards for the home page: name, PDFs, this user's cards due today and accuracy."""
    return db.subject_summaries(user_id=uid, owner=owner)


@app.get("/today")
def today_summary(uid: str = Depends(current_user), owner: str | None = Depends(content_owner)):
    """Home page "Today" box: cards due, weakest topic overall, score on the last quiz day."""
    subjects = db.subject_summaries(user_id=uid, owner=owner)
    ids = {s["name"].lower(): s["id"] for s in subjects}
    weakest = next(iter(db.progress(user_id=uid, owner=owner)), None) if subjects else None
    if weakest:
        weakest["subject_id"] = ids.get((weakest["subject"] or "").lower())
    return {
        "due": sum(s["due_today"] for s in subjects),
        "weakest": weakest,
        "last_score": db.last_score(uid, owner) if subjects else None,
        "subjects": len(subjects),
    }


class NewSubject(BaseModel):
    name: str = Field(min_length=1, max_length=100)


@app.post("/subjects", dependencies=[Depends(require_login)])
def create_subject(body: NewSubject, uid: str = Depends(current_user), owner: str | None = Depends(content_owner)):
    """Create a subject. If one with the same name (any case) exists, return that one."""
    if not body.name.strip():
        raise HTTPException(400, "Subject name can't be empty.")
    return db.get_subject(db.create_subject(body.name, owner), uid, owner)


@app.patch("/subjects/{subject_id}", dependencies=[Depends(require_login)])
def rename_subject(subject_id: int, body: NewSubject, uid: str = Depends(current_user), owner: str | None = Depends(content_owner)):
    """Rename a subject; renaming to an existing subject's name merges the two."""
    subject = db.get_subject(subject_id, owner=owner)
    if subject is None:
        raise HTTPException(404, "Subject not found.")
    if not body.name.strip():
        raise HTTPException(400, "Subject name can't be empty.")
    db.rename_subject(subject["name"], body.name, owner)
    return db.get_subject(db.create_subject(body.name, owner), uid, owner)


@app.post("/subjects/{subject_id}/move")
def move_subject(request: Request, subject_id: int, uid: str = Depends(current_user),
                 owner: str | None = Depends(content_owner)):
    """Admin only: move one of their subjects into the public demo, or (with X-Demo: 1) a demo subject
    into their own subjects. Same rows and ids, so links and everyone's progress stay valid."""
    if not is_admin(request):
        raise HTTPException(403, "Only the admin can move subjects into or out of the demo.")
    subject = db.get_subject(subject_id, owner=owner)
    if subject is None:
        raise HTTPException(404, "Subject not found.")
    target = uid if owner is None else None
    if not db.move_subject(subject["name"], owner, target):
        where = "your subjects" if target else "the demo"
        raise HTTPException(409, f'There is already a subject called "{subject["name"]}" in {where}. Rename one first.')
    return db.get_subject(subject_id, uid, target)


@app.get("/subjects/{subject_id}")
def get_subject(subject_id: int, uid: str = Depends(current_user), owner: str | None = Depends(content_owner)):
    """Subject overview: the summary plus this user's 3 weakest topics."""
    subject = db.get_subject(subject_id, uid, owner)
    if subject is None:
        raise HTTPException(404, "Subject not found.")
    subject["weakest"] = db.progress(subject["name"], user_id=uid, owner=owner)[:3]
    return subject


@app.get("/subjects/{subject_id}/quiz")
def subject_quiz(request: Request, subject_id: int, n: int = Query(10, ge=1, le=50), subtopic: str | None = None,
                 uid: str = Depends(current_user), owner: str | None = Depends(content_owner)):
    """Mixed MCQs from all PDFs in a subject; weak topics come up more often.

    With ?subtopic=..., only that topic (used by the "Practice" buttons).
    """
    subject = subject_or_404(subject_id, owner)
    questions = db.subject_questions(subject["name"], owner, guest_id(request))
    if subtopic:
        questions = [q for q in questions if q["subtopic"].casefold() == subtopic.casefold()]
    mastery = {
        r["subtopic"].casefold(): db.mastery_score(r["correct"], r["attempts"])
        for r in db.progress(subject["name"], user_id=uid, owner=owner)
    }
    return pick_questions(questions, mastery, n)


# ---------- AI tutor ----------

def subject_or_404(subject_id, owner):
    subject = db.get_subject(subject_id, owner=owner)
    if subject is None:
        raise HTTPException(404, "Subject not found.")
    return subject


def topic_context(subject_name, topics, owner):
    """Only the note bullets and PDF text pieces about these topics (not the whole subject).

    topics: [(subtopic, [its question stems])]. Returns (bullets, chunks).
    """
    notes = db.subject_notes(subject_name, owner)
    if not any(n["notes"] for n in notes):
        raise HTTPException(400, "This subject has no notes yet. Upload a PDF first.")
    return related_context(notes, topics)


def stems_about(questions, subtopic):
    return [q["question"] for q in questions if q["subtopic"].casefold() == subtopic.casefold()]


@app.post("/subjects/{subject_id}/topics/{subtopic:path}/explain")
def explain(request: Request, subject_id: int, subtopic: str, regenerate: bool = False, owner: str | None = Depends(content_owner)):
    """Explain one subtopic from the subject's notes. Saved and shared, so the next time is instant.

    ?regenerate=true (admin only) asks Gemini again and replaces the saved explanation.
    """
    if regenerate:
        require_login(request)
    subject = subject_or_404(subject_id, owner)
    subtopic = subtopic.strip()
    if not subtopic:
        raise HTTPException(400, "Topic can't be empty.")
    if not regenerate:
        saved = db.get_explanation(subject["name"], subtopic, owner)
        if saved:
            return {"subtopic": subtopic, **saved, "cached": True}
    questions = db.subject_questions(subject["name"], owner)
    bullets, chunks = topic_context(subject["name"], [(subtopic, stems_about(questions, subtopic))], owner)
    data = call_ai("explain", explain_topic, subject["name"], subtopic, bullets, chunks,
                   fresh=regenerate, request=request)
    db.save_explanation(subject["name"], subtopic, data, owner)
    return {"subtopic": subtopic, **db.get_explanation(subject["name"], subtopic, owner), "cached": False}


def topic_masteries(subject_name, questions, uid, owner):
    """[(subtopic, smoothed mastery)] for every topic that has questions or attempts.

    Topics never answered count as 0.5, like in the quiz picker.
    """
    topics = {q["subtopic"].casefold(): (q["subtopic"], 0.5) for q in questions}
    for r in db.progress(subject_name, user_id=uid, owner=owner):
        topics[r["subtopic"].casefold()] = (r["subtopic"], db.mastery_score(r["correct"], r["attempts"]))
    return list(topics.values())


@app.post("/subjects/{subject_id}/practice")
def practice(request: Request, subject_id: int, n: int = Query(8, ge=5, le=10),
             uid: str = Depends(current_user), owner: str | None = Depends(content_owner)):
    """Make n NEW MCQs for the weakest topics and return them as a quiz.

    They are saved as normal questions (marked "practice": true) on the note that
    already has the most questions about that topic, so answers count toward progress.
    A guest's go only to that guest (extra_mcqs): demo notes never change.
    """
    subject = subject_or_404(subject_id, owner)
    guest = guest_id(request)
    questions = db.subject_questions(subject["name"], owner, guest)
    plan = plan_practice(topic_masteries(subject["name"], questions, uid, owner), n)
    if not plan:
        raise HTTPException(400, "This subject has no questions yet. Upload a PDF first.")
    wanted = {topic.casefold() for topic, _ in plan}
    existing = [q["question"] for q in questions if q["subtopic"].casefold() in wanted]  # stems only
    bullets, chunks = topic_context(subject["name"], [(t, stems_about(questions, t)) for t, _ in plan],
                                    owner)
    mcqs = call_ai("practice", generate_practice, subject["name"], plan, bullets, existing, chunks,
                   request=request)

    # Which note each topic's new questions go to.
    home = {}
    for topic in wanted:
        counts = {}
        for q in questions:
            if q["subtopic"].casefold() == topic:
                counts[q["note_id"]] = counts.get(q["note_id"], 0) + 1
        home[topic] = max(counts, key=counts.get) if counts else questions[-1]["note_id"]
    by_note = {}
    for q in mcqs:
        by_note.setdefault(home[q["subtopic"].casefold()], []).append({**q, "practice": True})

    added = []
    for note_id, new in by_note.items():
        start = (db.add_guest_mcqs(guest, note_id, new) if guest else db.add_mcqs(note_id, new)) - len(new)
        added += [(note_id, start + i) for i in range(len(new))]
    fresh = {(q["note_id"], q["question_index"]): q for q in db.subject_questions(subject["name"], owner, guest)}
    return [fresh[key] for key in added]


class WhyRequest(BaseModel):
    note_id: int
    question_index: int
    chosen: int


@app.post("/why")
def why(request: Request, body: WhyRequest, owner: str | None = Depends(content_owner)):
    """Why was my answer wrong? Saved per (question, chosen option)."""
    note = db.get_note(body.note_id, owner, guest_id(request))
    if note is None:
        raise HTTPException(404, "Note not found.")
    if not 0 <= body.question_index < len(note["mcqs"]):
        raise HTTPException(400, "Invalid question_index.")
    q = note["mcqs"][body.question_index]
    if not 0 <= body.chosen < len(q["options"]):
        raise HTTPException(400, "Invalid chosen option.")
    if body.chosen == q["answer"]:
        raise HTTPException(400, "That answer is correct.")
    shared = body.question_index < note["shared_mcqs"]  # a guest's own question: not in the shared cache
    saved = shared and db.get_why(body.note_id, body.question_index, body.chosen)
    if saved:
        return {"why": saved, "cached": True}
    text = call_ai("why wrong", why_wrong, q["question"], q["options"], body.chosen, q["answer"], request=request)
    if shared:
        db.save_why(body.note_id, body.question_index, body.chosen, text)
    return {"why": text, "cached": False}


@app.get("/usage")
def usage():
    """Gemini tokens per feature: today, total and average per call."""
    return db.usage_summary()


@app.get("/notes")
def list_notes(subject: str | None = None, owner: str | None = Depends(content_owner)):
    return db.list_notes(subject, owner)


@app.get("/notes/{note_id}")
def get_note(request: Request, note_id: int, uid: str = Depends(current_user), owner: str | None = Depends(content_owner)):
    note = db.get_note(note_id, owner, guest_id(request))
    if note is None:
        raise HTTPException(404, "Note not found.")
    note["accuracy"] = db.note_accuracy(note_id, uid)  # None if this user never tried the quiz
    note["card_count"] = db.count_cards(note_id)
    return public_note(note)


@app.delete("/notes/{note_id}", dependencies=[Depends(require_login)])
def delete_note(note_id: int, owner: str | None = Depends(content_owner)):
    """Delete a note together with its quiz attempts, flashcards and saved PDF."""
    deleted = db.delete_note(note_id) if db.get_note(note_id, owner) else None
    if deleted is None:
        raise HTTPException(404, "Note not found.")
    remove_pdf_if_unused(deleted["pdf_path"])
    return {"deleted": note_id}


def call_ai(what, fn, *args, request=None, **kwargs):
    """Run a Gemini call for the user of this request (None or the admin = no daily limit).

    Over the limit gives a 429; any other failure a 502, both with a readable message.
    """
    token = ai_caller.set({"request": request, "counted": False})
    try:
        return fn(make_client(), *args, **kwargs)
    except QuotaExceeded as e:
        raise HTTPException(429, str(e))
    except GenerationError as e:
        raise HTTPException(502, str(e))
    except Exception:
        # Anything unexpected (network, Gemini SDK, ...) still gets a readable message.
        log.exception("%s failed", what)
        raise HTTPException(502, GENERIC_ERROR)
    finally:
        ai_caller.reset(token)


def generate_more(request, note_id, owner, generator, existing_of):
    """Shared code for the MCQ/flashcard steps after an upload, and "Generate more MCQs / flashcards".

    Sends the PDF already uploaded to Gemini if there is one, else the parts of the PDF's text that
    existing items cover least (the PDF itself only if it has no text, the notes if there's no PDF).
    The generator drops repeats. The first batch is part of the upload: no "Generate more" limit.
    """
    note = db.get_note(note_id, owner)
    if note is None:
        raise HTTPException(404, "Note not found.")
    existing = existing_of(note)
    first = not existing
    if not first:
        check_quota(request, "more")
    text = least_covered(source_text(note), existing, MORE_TEXT_CHARS)
    items = call_ai(
        "generate more", generator, note["subject"], note["topic"], note["notes"],
        existing=existing, pdf_path=note["pdf_path"], text=text, gemini_file=note.get("gemini_file"),
    )
    if not first:
        count_use(request, "more")
    return note, items


@app.post("/notes/{note_id}/flashcards", dependencies=[Depends(require_login)])
def make_flashcards(request: Request, note_id: int, owner: str | None = Depends(content_owner)):
    """Add new flashcards to a note (old ones are kept, duplicates skipped)."""
    note, cards = generate_more(
        request, note_id, owner, generate_flashcards, lambda n: [c["front"] for c in db.note_cards(note_id, owner=owner)]
    )
    before = db.count_cards(note_id)
    db.save_cards(note_id, note["subject"], cards)
    total = db.count_cards(note_id)
    return {"added": total - before, "card_count": total}


@app.post("/notes/{note_id}/mcqs", dependencies=[Depends(require_login)])
def make_mcqs(request: Request, note_id: int, owner: str | None = Depends(content_owner)):
    """Add new MCQs to a note (old ones are kept, duplicates skipped)."""
    note, mcqs = generate_more(request, note_id, owner, generate_mcqs, lambda n: [q["question"] for q in n["mcqs"]])
    total = db.add_mcqs(note_id, mcqs)
    return {"added": len(mcqs), "mcq_count": total}


@app.get("/notes/{note_id}/cards")
def list_note_cards(note_id: int, uid: str = Depends(current_user), owner: str | None = Depends(content_owner)):
    """All flashcards of one note with this user's schedule (for the PDF page's Flashcards tab)."""
    if db.get_note(note_id, owner) is None:
        raise HTTPException(404, "Note not found.")
    return db.note_cards(note_id, uid, owner)


class Attempt(BaseModel):
    """What the browser sends after answering one question."""
    note_id: int
    question_index: int
    chosen: int


@app.post("/attempts")
def record_attempt(request: Request, attempt: Attempt, uid: str = Depends(current_user), owner: str | None = Depends(content_owner)):
    note = db.get_note(attempt.note_id, owner, guest_id(request))
    if note is None:
        raise HTTPException(404, "Note not found.")
    if not 0 <= attempt.question_index < len(note["mcqs"]):
        raise HTTPException(400, "Invalid question_index.")
    question = note["mcqs"][attempt.question_index]
    if not 0 <= attempt.chosen < len(question["options"]):
        raise HTTPException(400, "Invalid chosen option.")

    # The server decides subtopic, subject and correctness from the saved note,
    # so the browser can't send wrong values.
    correct = attempt.chosen == question["answer"]
    subtopic = question.get("subtopic") or note["topic"]
    attempt_id = db.save_attempt(
        attempt.note_id, attempt.question_index, subtopic,
        note["subject"], attempt.chosen, correct, user_id=uid,
    )
    return {"id": attempt_id, "correct": correct, "subtopic": subtopic, "subject": note["subject"]}


@app.get("/progress")
def get_progress(subject: str | None = None, uid: str = Depends(current_user),
                 owner: str | None = Depends(content_owner)):
    return db.progress(subject, user_id=uid, owner=owner)


# ---------- Flashcards ----------

@app.get("/cards/due")
def get_due_cards(subject: str | None = None, uid: str = Depends(current_user), owner: str | None = Depends(content_owner)):
    return db.due_cards(subject, user_id=uid, owner=owner)


class Review(BaseModel):
    """One flashcard review: Again=1, Hard=3, Good=4, Easy=5."""
    quality: int = Field(ge=0, le=5)


@app.post("/cards/{card_id}/review")
def review_card(card_id: int, review: Review, uid: str = Depends(current_user), owner: str | None = Depends(content_owner)):
    """Schedule one card for this user only (SM-2)."""
    card = db.get_card(card_id, uid, owner)
    if card is None:
        raise HTTPException(404, "Card not found.")
    result = srs.sm2(review.quality, card["ease"], card["interval_days"], card["repetitions"])
    db.update_card(
        card_id, result["ease"], result["interval_days"], result["repetitions"],
        result["due_date"].isoformat(), user_id=uid,
    )
    return db.get_card(card_id, uid, owner)


@app.post("/demo/copy", dependencies=[Depends(require_login)])
def copy_demo(owner: str | None = Depends(content_owner)):
    """"Load demo subjects": copy the demo content into the signed-in user's own account."""
    if owner is None:
        raise HTTPException(400, "The demo can't be copied into itself.")
    return {"copied": db.copy_demo(owner)}


# ---------- Frontend ----------
# index.html links style.css and app.js with "?v=<hash of their contents>", so browsers can cache
# them for a year: any edit changes the hash and the URL. index.html itself is always revalidated.

STATIC_DIR = Path(__file__).parent / "static"
ASSETS = ("style.css", "app.js")
ASSET_VERSION = hashlib.sha256(b"".join((STATIC_DIR / a).read_bytes() for a in ASSETS)).hexdigest()[:10]
INDEX_HTML = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
for _asset in ASSETS:
    INDEX_HTML = INDEX_HTML.replace(f'"/{_asset}"', f'"/{_asset}?v={ASSET_VERSION}"')


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    """Browsers ask for /favicon.ico on their own; answer with the PNG instead of a 404."""
    return FileResponse(STATIC_DIR / "favicon.png", media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})


@app.get("/", include_in_schema=False)
@app.get("/index.html", include_in_schema=False)
def index():
    return HTMLResponse(INDEX_HTML, headers={"Cache-Control": "no-cache"})


class CachedStatic(StaticFiles):
    """Versioned requests (?v=...) are cached for a year; anything else revalidates."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        versioned = b"v=" in scope.get("query_string", b"")
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable" if versioned else "no-cache"
        return response


# Must come after the API routes.
app.mount("/", CachedStatic(directory=STATIC_DIR, html=True), name="static")
