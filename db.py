"""Storage: SQLite locally, Postgres when DATABASE_URL is set.

All SQL is written once with "?" placeholders and portable syntax. The few differences
(placeholders, new row ids, schema) are handled here, in connect() and init_db().
Case-insensitive matching uses LOWER(a) = LOWER(b), which works on both.

Content: subjects, notes (with MCQs), cards, explanations, why_wrong. Subjects, notes and explanations have
an owner (user_id = a signed-in user's id as text); owner NULL = the read-only demo content guests see.
Content functions take owner=None (demo) and match it with COALESCE(user_id, '') = owner or "".
Cards and why_wrong belong to their note. ai_cache is keyed by its input, so it is shared safely.
Per-user progress (user_id = a user's id, a guest's cookie id, or OWNER): attempts, card_state, quota,
extra_mcqs (a guest's own practice MCQs on demo notes).
"""
import atexit
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timezone

from dotenv import load_dotenv

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL")  # set = Postgres (production); empty = SQLite file
DB_PATH = "notes.db"
UNCATEGORIZED = "Uncategorized"
OWNER = "owner"  # the admin's own progress (and all progress from before guest users existed)

_pool = None
_pool_url = None


def is_postgres():
    return bool(DATABASE_URL)


class Conn:
    """A connection that takes "?" placeholders on both databases and returns dict-like rows."""

    def __init__(self, raw, pg):
        self.raw, self.pg = raw, pg

    def sql(self, text):
        return text.replace("?", "%s") if self.pg else text

    def execute(self, text, params=()):
        return self.raw.execute(self.sql(text), params)

    def executemany(self, text, rows):
        if not rows:
            return
        if self.pg:
            with self.raw.cursor() as cur:
                cur.executemany(self.sql(text), rows)
        else:
            self.raw.executemany(text, rows)

    def insert(self, text, params=()):
        """Run an INSERT and return the new row's id."""
        if self.pg:
            return self.execute(text + " RETURNING id", params).fetchone()["id"]
        return self.execute(text, params).lastrowid


def pool():
    """One small Postgres connection pool per process (reused across requests on Vercel)."""
    global _pool, _pool_url
    if _pool is None or _pool_url != DATABASE_URL:
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool
        # prepare_threshold=None: no server-side prepared statements, so Neon's pooled
        # (PgBouncer) connection string works too.
        _pool = ConnectionPool(
            DATABASE_URL, min_size=1, max_size=4, open=True, check=ConnectionPool.check_connection,
            kwargs={"row_factory": dict_row, "prepare_threshold": None},
        )
        _pool_url = DATABASE_URL
        atexit.register(_pool.close)  # close cleanly at exit instead of in the garbage collector
    return _pool


@contextmanager
def connect():
    """One transaction: committed at the end of the "with" block, rolled back on an error."""
    if is_postgres():
        with pool().connection() as raw:
            yield Conn(raw, True)
        return
    raw = sqlite3.connect(DB_PATH)
    raw.row_factory = sqlite3.Row  # rows behave like dicts: row["topic"]
    try:
        with raw:
            yield Conn(raw, False)
    finally:
        raw.close()


# ---------- Schema ----------

SQLITE_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS notes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        subject TEXT, topic TEXT, notes TEXT, mcqs TEXT, created_at TEXT)""",
    """CREATE TABLE IF NOT EXISTS attempts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        note_id INTEGER REFERENCES notes(id),
        question_index INTEGER, subtopic TEXT, subject TEXT, chosen INTEGER,
        correct INTEGER,  -- 1 = true, 0 = false
        created_at TEXT)""",
    """CREATE TABLE IF NOT EXISTS cards (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        note_id INTEGER REFERENCES notes(id),
        front TEXT, back TEXT, subtopic TEXT, subject TEXT,
        ease REAL DEFAULT 2.5, interval_days INTEGER DEFAULT 0, repetitions INTEGER DEFAULT 0,
        due_date TEXT, last_reviewed TEXT)  -- schedule columns: only read by migrate() now""",
    """CREATE TABLE IF NOT EXISTS subjects (
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT,
        name TEXT COLLATE NOCASE,  -- "math" and "Math" count as the same name (unique per owner: migrate())
        created_at TEXT)""",
    """CREATE TABLE IF NOT EXISTS explanations (
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT,
        subject TEXT COLLATE NOCASE, subtopic TEXT COLLATE NOCASE,
        data TEXT,  -- JSON: explanation, example, key_points
        created_at TEXT)""",
    """CREATE TABLE IF NOT EXISTS why_wrong (
        note_id INTEGER REFERENCES notes(id), question_index INTEGER, chosen INTEGER,
        text TEXT, created_at TEXT, PRIMARY KEY (note_id, question_index, chosen))""",
    """CREATE TABLE IF NOT EXISTS ai_usage (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        feature TEXT, model TEXT, prompt_tokens INTEGER, output_tokens INTEGER,
        thinking_tokens INTEGER, total_tokens INTEGER, created_at TEXT,
        attempt INTEGER, seconds REAL)""",
    """CREATE TABLE IF NOT EXISTS ai_cache (
        key TEXT PRIMARY KEY,  -- sha256 of feature + input
        feature TEXT, data TEXT, created_at TEXT)""",
    """CREATE TABLE IF NOT EXISTS card_state (
        user_id TEXT, card_id INTEGER, ease REAL, interval_days INTEGER, repetitions INTEGER,
        due_date TEXT, last_reviewed TEXT, PRIMARY KEY (user_id, card_id))""",
    # A guest's own "Practice weak topics" MCQs on a demo note (the demo note itself never changes).
    # They come after the note's own MCQs, so question_index keeps working for attempts.
    """CREATE TABLE IF NOT EXISTS extra_mcqs (
        user_id TEXT, note_id INTEGER, mcqs TEXT, PRIMARY KEY (user_id, note_id))""",
    # Daily limit counters. kind: upload, more (generate more), ai (new AI answers), demo (a guest's).
    # (Older databases also have an unused ai_quota table from before the kinds.)
    """CREATE TABLE IF NOT EXISTS quota (
        user_id TEXT, day TEXT, kind TEXT, n INTEGER, PRIMARY KEY (user_id, day, kind))""",
    """CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT, google_sub TEXT UNIQUE NOT NULL, email TEXT, name TEXT,
        created_at TEXT)""",
]

POSTGRES_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS subjects (
        id BIGSERIAL PRIMARY KEY, name TEXT NOT NULL, created_at TEXT)""",
    """CREATE TABLE IF NOT EXISTS notes (
        id BIGSERIAL PRIMARY KEY, subject TEXT, topic TEXT, notes TEXT, mcqs TEXT, created_at TEXT,
        filename TEXT, pdf_path TEXT, pdf_hash TEXT, source_text TEXT)""",
    """CREATE TABLE IF NOT EXISTS attempts (
        id BIGSERIAL PRIMARY KEY, user_id TEXT, note_id BIGINT, question_index INTEGER,
        subtopic TEXT, subject TEXT, chosen INTEGER, correct INTEGER, created_at TEXT)""",
    "CREATE INDEX IF NOT EXISTS attempts_user ON attempts (user_id)",
    """CREATE TABLE IF NOT EXISTS cards (
        id BIGSERIAL PRIMARY KEY, note_id BIGINT, front TEXT, back TEXT, subtopic TEXT, subject TEXT,
        ease DOUBLE PRECISION DEFAULT 2.5, interval_days INTEGER DEFAULT 0, repetitions INTEGER DEFAULT 0,
        due_date TEXT, last_reviewed TEXT)""",
    "CREATE INDEX IF NOT EXISTS cards_note ON cards (note_id)",
    """CREATE TABLE IF NOT EXISTS card_state (
        user_id TEXT, card_id BIGINT, ease DOUBLE PRECISION, interval_days INTEGER, repetitions INTEGER,
        due_date TEXT, last_reviewed TEXT, PRIMARY KEY (user_id, card_id))""",
    """CREATE TABLE IF NOT EXISTS explanations (
        id BIGSERIAL PRIMARY KEY, subject TEXT, subtopic TEXT, data TEXT, created_at TEXT)""",
    """CREATE TABLE IF NOT EXISTS why_wrong (
        note_id BIGINT, question_index INTEGER, chosen INTEGER, text TEXT, created_at TEXT,
        PRIMARY KEY (note_id, question_index, chosen))""",
    """CREATE TABLE IF NOT EXISTS ai_usage (
        id BIGSERIAL PRIMARY KEY, feature TEXT, model TEXT, prompt_tokens INTEGER, output_tokens INTEGER,
        thinking_tokens INTEGER, total_tokens INTEGER, created_at TEXT)""",
    "ALTER TABLE ai_usage ADD COLUMN IF NOT EXISTS attempt INTEGER",
    "ALTER TABLE ai_usage ADD COLUMN IF NOT EXISTS seconds DOUBLE PRECISION",
    "ALTER TABLE notes ADD COLUMN IF NOT EXISTS gemini_file TEXT",
    """CREATE TABLE IF NOT EXISTS ai_cache (
        key TEXT PRIMARY KEY, feature TEXT, data TEXT, created_at TEXT)""",
    # A guest's own "Practice weak topics" MCQs on a demo note (the demo note itself never changes).
    # They come after the note's own MCQs, so question_index keeps working for attempts.
    """CREATE TABLE IF NOT EXISTS extra_mcqs (
        user_id TEXT, note_id BIGINT, mcqs TEXT, PRIMARY KEY (user_id, note_id))""",
    # Daily limit counters. kind: upload, more (generate more), ai (new AI answers), demo (a guest's).
    # (Older databases also have an unused ai_quota table from before the kinds.)
    """CREATE TABLE IF NOT EXISTS quota (
        user_id TEXT, day TEXT, kind TEXT, n INTEGER, PRIMARY KEY (user_id, day, kind))""",
    """CREATE TABLE IF NOT EXISTS users (
        id BIGSERIAL PRIMARY KEY, google_sub TEXT UNIQUE NOT NULL, email TEXT, name TEXT, created_at TEXT)""",
    # Owners (added after launch; all statements are safe to run again). Names are unique per owner.
    "ALTER TABLE subjects ADD COLUMN IF NOT EXISTS user_id TEXT",
    "DROP INDEX IF EXISTS subjects_name_ci",
    "CREATE UNIQUE INDEX IF NOT EXISTS subjects_owner_name ON subjects (COALESCE(user_id, ''), LOWER(name))",
    "ALTER TABLE notes ADD COLUMN IF NOT EXISTS user_id TEXT",
    "CREATE INDEX IF NOT EXISTS notes_owner ON notes (user_id)",
    "ALTER TABLE explanations ADD COLUMN IF NOT EXISTS user_id TEXT",
    "DROP INDEX IF EXISTS explanations_topic_ci",
    """CREATE UNIQUE INDEX IF NOT EXISTS explanations_owner_topic
       ON explanations (COALESCE(user_id, ''), LOWER(subject), LOWER(subtopic))""",
]


def init_db():
    """Create missing tables. The app runs this on start only for SQLite; for Postgres run it once:
    python db.py"""
    with connect() as conn:
        for statement in POSTGRES_SCHEMA if conn.pg else SQLITE_SCHEMA:
            conn.execute(statement)
        if not conn.pg:
            migrate(conn)


def migrate(conn):
    """Bring an older SQLite notes.db up to date. Safe to run every time.

    (Postgres databases are created with the current schema and filled by migrate_to_postgres.py.)
    """
    def columns(table):
        return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}

    # ALTER TABLE has no "IF NOT EXISTS".
    # source_text: the PDF's extracted text. NULL = not tried yet, "" = no usable text (scanned PDF).
    # user_id: the owner; NULL = demo content.
    # gemini_file: URI of the PDF uploaded to Gemini at first generate (reused by the MCQ/flashcard steps).
    for column in ("filename", "pdf_path", "pdf_hash", "source_text", "user_id", "gemini_file"):
        if column not in columns("notes"):
            conn.execute(f"ALTER TABLE notes ADD COLUMN {column} TEXT")
    for column, kind in (("attempt", "INTEGER"), ("seconds", "REAL")):
        if column not in columns("ai_usage"):
            conn.execute(f"ALTER TABLE ai_usage ADD COLUMN {column} {kind}")
    # Subjects and explanations were unique by name for everyone, now per owner. SQLite can't drop a
    # UNIQUE column constraint, so rebuild those two tables once (old rows become demo content).
    for table, cols in (("subjects", "id, name, created_at"), ("explanations", "id, subject, subtopic, data, created_at")):
        if "user_id" not in columns(table):
            conn.execute(f"ALTER TABLE {table} RENAME TO {table}_old")
            conn.execute(next(sql for sql in SQLITE_SCHEMA if f"EXISTS {table} (" in sql))
            conn.execute(f"INSERT INTO {table} ({cols}) SELECT {cols} FROM {table}_old")
            conn.execute(f"DROP TABLE {table}_old")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS subjects_owner_name ON subjects (COALESCE(user_id, ''), LOWER(name))")
    conn.execute("""CREATE UNIQUE INDEX IF NOT EXISTS explanations_owner_topic
                    ON explanations (COALESCE(user_id, ''), LOWER(subject), LOWER(subtopic))""")
    if "user_id" not in {row["name"] for row in conn.execute("PRAGMA table_info(attempts)")}:
        conn.execute("ALTER TABLE attempts ADD COLUMN user_id TEXT")

    # Progress from before guest users belongs to the owner: answers, and reviewed cards' schedules.
    conn.execute("UPDATE attempts SET user_id = ? WHERE user_id IS NULL", (OWNER,))
    conn.execute(
        """INSERT INTO card_state (user_id, card_id, ease, interval_days, repetitions, due_date, last_reviewed)
           SELECT ?, id, ease, interval_days, repetitions, due_date, last_reviewed
           FROM cards WHERE last_reviewed IS NOT NULL
           ON CONFLICT DO NOTHING""",
        (OWNER,),
    )

    # Every note belongs to a subject.
    for table in ("notes", "attempts", "cards"):
        conn.execute(
            f"UPDATE {table} SET subject = ? WHERE subject IS NULL OR TRIM(subject) = ''",
            (UNCATEGORIZED,),
        )
    # Register demo subjects that so far only existed as text on notes (from before the subjects table).
    conn.execute(
        """INSERT OR IGNORE INTO subjects (name, created_at)
           SELECT subject, MIN(created_at) FROM notes WHERE user_id IS NULL GROUP BY subject COLLATE NOCASE"""
    )
    # Use the registered demo spelling everywhere on demo content ("math" -> "Math").
    demo = {"notes": "user_id IS NULL"}
    for table in ("notes", "attempts", "cards"):
        is_demo = demo.get(table, "note_id IN (SELECT id FROM notes WHERE user_id IS NULL)")
        registered = f"SELECT name FROM subjects WHERE user_id IS NULL AND name = {table}.subject"
        conn.execute(f"UPDATE {table} SET subject = ({registered}) WHERE {is_demo} AND EXISTS ({registered})")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def local_day(timestamp):
    """The local calendar day ("YYYY-MM-DD") of a stored UTC timestamp."""
    return datetime.fromisoformat(timestamp).astimezone().date().isoformat()


# ---------- Subjects ----------

def subject_names(owner=None):
    """This owner's subject names, sorted."""
    with connect() as conn:
        rows = conn.execute("SELECT name FROM subjects WHERE COALESCE(user_id, '') = ? ORDER BY LOWER(name)",
                            (owner or "",)).fetchall()
    return [r["name"] for r in rows]


def ensure_subject(conn, name, owner=None):
    """Create the owner's subject if it doesn't exist yet. Returns its id."""
    conn.execute("INSERT INTO subjects (user_id, name, created_at) VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                 (owner, name, now()))
    return conn.execute("SELECT id FROM subjects WHERE COALESCE(user_id, '') = ? AND LOWER(name) = LOWER(?)",
                        (owner or "", name)).fetchone()["id"]


def create_subject(name, owner=None):
    """Create a subject (or find the owner's existing one with that name). Returns its id."""
    name = canonical_subject(name, owner)
    with connect() as conn:
        return ensure_subject(conn, name, owner)


def subject_summaries(subject_id=None, user_id=OWNER, owner=None):
    """Per subject of this owner: number of PDFs, this user's cards due today, quiz attempts/correct, accuracy %."""
    same_subject = "COALESCE(n.user_id, '') = COALESCE(s.user_id, '') AND LOWER(n.subject) = LOWER(s.name)"
    sql = f"""
        SELECT s.id, s.name,
               (SELECT COUNT(*) FROM notes n WHERE {same_subject}) AS pdf_count,
               (SELECT COUNT(*) FROM cards c JOIN notes n ON n.id = c.note_id
                  LEFT JOIN card_state cs ON cs.card_id = c.id AND cs.user_id = ?
                  WHERE {same_subject} AND (cs.due_date IS NULL OR cs.due_date <= ?)) AS due_today,
               (SELECT COUNT(*) FROM attempts a JOIN notes n ON n.id = a.note_id
                  WHERE a.user_id = ? AND {same_subject}) AS attempts,
               (SELECT COALESCE(SUM(a.correct), 0) FROM attempts a JOIN notes n ON n.id = a.note_id
                  WHERE a.user_id = ? AND {same_subject}) AS correct
        FROM subjects s WHERE COALESCE(s.user_id, '') = ?
    """
    params = [user_id, today(), user_id, user_id, owner or ""]
    if subject_id is not None:
        sql += " AND s.id = ?"
        params.append(subject_id)
    sql += " ORDER BY LOWER(s.name)"
    with connect() as conn:
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    for r in rows:
        r["correct"] = int(r["correct"])
        r["accuracy"] = round(100 * r["correct"] / r["attempts"]) if r["attempts"] else None
    return rows


def get_subject(subject_id, user_id=OWNER, owner=None):
    """The owner's subject, or None (also when it belongs to someone else)."""
    rows = subject_summaries(subject_id, user_id, owner)
    return rows[0] if rows else None


def canonical_subject(subject, owner=None):
    """Reuse the owner's existing spelling if one matches case-insensitively.

    "discrete mathematics" becomes "Discrete Mathematics" if that already exists.
    """
    subject = (subject or "").strip()
    for existing in subject_names(owner):
        if existing.casefold() == subject.casefold():
            return existing
    return subject


def rename_subject(old, new, owner=None):
    """Rename one owner's subject everywhere (notes, attempts, cards, explanations), matching old case-insensitively.

    Use it to merge two subjects: rename_subject("discrete", "Discrete Mathematics").
    Returns how many rows changed in each table.
    """
    old, new = old.strip(), new.strip()
    if new.casefold() != old.casefold():  # a pure case fix keeps the new spelling
        new = canonical_subject(new, owner)
    mine, me = "COALESCE(user_id, '') = ?", owner or ""
    changed = {}
    with connect() as conn:
        if new.casefold() != old.casefold():
            # Merging: a topic explained in both subjects keeps the target's explanation.
            conn.execute(
                f"""DELETE FROM explanations WHERE {mine} AND LOWER(subject) = LOWER(?) AND LOWER(subtopic) IN
                    (SELECT LOWER(subtopic) FROM explanations WHERE {mine} AND LOWER(subject) = LOWER(?))""",
                (me, old, me, new),
            )
        their_notes = f"note_id IN (SELECT id FROM notes WHERE {mine})"
        for table, owned in (("notes", mine), ("attempts", their_notes), ("cards", their_notes), ("explanations", mine)):
            cur = conn.execute(f"UPDATE {table} SET subject = ? WHERE {owned} AND LOWER(subject) = LOWER(?)",
                               (new, me, old))
            changed[table] = cur.rowcount
        # Subjects table: merge into the existing row, or rename the old one.
        find = f"SELECT id FROM subjects WHERE {mine} AND LOWER(name) = LOWER(?)"
        target = conn.execute(find, (me, new)).fetchone()
        source = conn.execute(find, (me, old)).fetchone()
        if source and target and source["id"] != target["id"]:
            conn.execute("DELETE FROM subjects WHERE id = ?", (source["id"],))
        elif source:
            conn.execute("UPDATE subjects SET name = ? WHERE id = ?", (new, source["id"]))
    return changed


# ---------- Notes ----------

def save_note(data, owner=None):
    """Save one generated result (and its flashcards, if any) for this owner. Returns the new row id."""
    subject = canonical_subject(data.get("subject", ""), owner) or UNCATEGORIZED
    with connect() as conn:
        ensure_subject(conn, subject, owner)
        note_id = conn.insert(
            """INSERT INTO notes (user_id, subject, topic, notes, mcqs, created_at, filename, pdf_path, pdf_hash,
                                  source_text, gemini_file)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                owner,
                subject,
                data.get("topic", ""),
                json.dumps(data.get("notes", []), ensure_ascii=False),
                json.dumps(data.get("mcqs", []), ensure_ascii=False),
                now(),
                data.get("filename"),
                data.get("pdf_path"),
                data.get("pdf_hash"),
                data.get("source_text"),
                data.get("gemini_file"),
            ),
        )
        insert_cards(conn, note_id, subject, data.get("flashcards", []))
        return note_id


def list_notes(subject=None, owner=None):
    """Short list of the owner's notes (newest first), without the notes/mcqs bodies."""
    sql = """
        SELECT id, subject, topic, filename, created_at, mcqs,
               (SELECT COUNT(*) FROM cards WHERE cards.note_id = notes.id) AS card_count
        FROM notes WHERE COALESCE(user_id, '') = ?
    """
    params = [owner or ""]
    if subject:
        sql += " AND LOWER(subject) = LOWER(?)"
        params.append(subject)
    sql += " ORDER BY id DESC"
    with connect() as conn:
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    for r in rows:
        r["mcq_count"] = len(json.loads(r.pop("mcqs") or "[]"))
    return rows


def get_note(note_id, owner=None, guest=None):
    """The owner's note, or None (also when it belongs to someone else).

    guest: for a demo note, also this guest's own practice MCQs after the note's ones;
    note["shared_mcqs"] is how many of the MCQs are the note's own.
    """
    with connect() as conn:
        row = conn.execute("SELECT * FROM notes WHERE id = ? AND COALESCE(user_id, '') = ?",
                           (note_id, owner or "")).fetchone()
        extra = guest_mcqs(conn, guest, [note_id]) if row and owner is None else {}
    if row is None:
        return None
    note = dict(row)
    note["notes"] = json.loads(note["notes"])
    note["mcqs"] = json.loads(note["mcqs"])
    note["shared_mcqs"] = len(note["mcqs"])
    note["mcqs"] += extra.get(note["id"], [])
    return note


def guest_mcqs(conn, guest, note_ids):
    """{note_id: [this guest's own practice MCQs]} for these demo notes."""
    if guest is None or not note_ids:
        return {}
    marks = ", ".join("?" * len(note_ids))
    rows = conn.execute(f"SELECT note_id, mcqs FROM extra_mcqs WHERE user_id = ? AND note_id IN ({marks})",
                        (guest, *note_ids)).fetchall()
    return {r["note_id"]: json.loads(r["mcqs"]) for r in rows}


def subject_notes(subject, owner=None):
    """All notes of the owner's subject (id, topic, notes list, source_text), oldest first."""
    with connect() as conn:
        rows = conn.execute(
            """SELECT id, topic, notes, source_text FROM notes
               WHERE COALESCE(user_id, '') = ? AND LOWER(subject) = LOWER(?) ORDER BY id""",
            (owner or "", subject),
        ).fetchall()
    return [{**dict(r), "notes": json.loads(r["notes"])} for r in rows]


def subject_questions(subject, owner=None, guest=None):
    """Every MCQ from every note in the owner's subject, with where it came from.

    guest: in a demo subject, this guest's own practice MCQs are included too (see get_note).
    """
    with connect() as conn:
        rows = conn.execute(
            "SELECT id, topic, mcqs FROM notes WHERE COALESCE(user_id, '') = ? AND LOWER(subject) = LOWER(?) ORDER BY id",
            (owner or "", subject),
        ).fetchall()
        extra = guest_mcqs(conn, guest, [r["id"] for r in rows]) if owner is None else {}
    questions = []
    for row in rows:
        for i, q in enumerate(json.loads(row["mcqs"]) + extra.get(row["id"], [])):
            questions.append({
                **q,
                "note_id": row["id"],
                "question_index": i,
                "note_topic": row["topic"],
                "subtopic": q.get("subtopic") or row["topic"],  # same rule as attempts
            })
    return questions


def add_mcqs(note_id, new_mcqs):
    """Append MCQs to a note. Old questions keep their index, so saved attempts stay valid."""
    with connect() as conn:
        row = conn.execute("SELECT mcqs FROM notes WHERE id = ?", (note_id,)).fetchone()
        mcqs = json.loads(row["mcqs"]) + list(new_mcqs)
        conn.execute(
            "UPDATE notes SET mcqs = ? WHERE id = ?",
            (json.dumps(mcqs, ensure_ascii=False), note_id),
        )
        return len(mcqs)


def add_guest_mcqs(guest, note_id, new_mcqs):
    """Save a guest's own practice MCQs for a demo note (the note is not changed).

    Returns the note's MCQ count as this guest sees it (note + own), like add_mcqs.
    """
    with connect() as conn:
        base = len(json.loads(conn.execute("SELECT mcqs FROM notes WHERE id = ?", (note_id,)).fetchone()["mcqs"]))
        mcqs = guest_mcqs(conn, guest, [note_id]).get(note_id, []) + list(new_mcqs)
        conn.execute(
            """INSERT INTO extra_mcqs (user_id, note_id, mcqs) VALUES (?, ?, ?)
               ON CONFLICT (user_id, note_id) DO UPDATE SET mcqs = excluded.mcqs""",
            (guest, note_id, json.dumps(mcqs, ensure_ascii=False)),
        )
        return base + len(mcqs)


def set_source_text(note_id, text):
    with connect() as conn:
        conn.execute("UPDATE notes SET source_text = ? WHERE id = ?", (text, note_id))


def find_note_by_hash(subject, pdf_hash, owner=None):
    """A note in the owner's subject made from the same PDF file, or None."""
    with connect() as conn:
        row = conn.execute(
            """SELECT id, topic FROM notes
               WHERE COALESCE(user_id, '') = ? AND LOWER(subject) = LOWER(?) AND pdf_hash = ? LIMIT 1""",
            (owner or "", subject, pdf_hash),
        ).fetchone()
    return dict(row) if row else None


def count_notes_with_pdf(pdf_path):
    with connect() as conn:
        return conn.execute("SELECT COUNT(*) AS n FROM notes WHERE pdf_path = ?", (pdf_path,)).fetchone()["n"]


def delete_note(note_id):
    """Delete a note with everyone's quiz attempts and card schedules for it, and its flashcards.

    Returns the deleted note row (so the caller can remove its PDF file), or None.
    All deletes run in one transaction, so either everything is deleted or nothing is.
    """
    with connect() as conn:
        row = conn.execute("SELECT * FROM notes WHERE id = ?", (note_id,)).fetchone()
        if row is None:
            return None
        conn.execute("DELETE FROM attempts WHERE note_id = ?", (note_id,))
        conn.execute("DELETE FROM card_state WHERE card_id IN (SELECT id FROM cards WHERE note_id = ?)", (note_id,))
        conn.execute("DELETE FROM cards WHERE note_id = ?", (note_id,))
        conn.execute("DELETE FROM why_wrong WHERE note_id = ?", (note_id,))
        conn.execute("DELETE FROM extra_mcqs WHERE note_id = ?", (note_id,))
        conn.execute("DELETE FROM notes WHERE id = ?", (note_id,))
        return dict(row)


# ---------- Quiz attempts (per user) ----------

def save_attempt(note_id, question_index, subtopic, subject, chosen, correct, user_id=OWNER):
    with connect() as conn:
        return conn.insert(
            """INSERT INTO attempts
               (user_id, note_id, question_index, subtopic, subject, chosen, correct, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (user_id, note_id, question_index, subtopic, subject, chosen, int(correct), now()),
        )


def mastery_score(correct, attempts):
    """Smoothed accuracy: (correct + 1) / (attempts + 2). Higher = better.

    With no data it starts at 0.5 ("don't know yet") and moves toward
    the real accuracy as more attempts come in.
    """
    return (correct + 1) / (attempts + 2)


# Stats count only answers on notes of the owner the user is looking at (their own subjects, or the
# demo for guests), so answers on demo notes a user never loaded don't show up.
VISIBLE_NOTE = "note_id IN (SELECT id FROM notes WHERE COALESCE(user_id, '') = ?)"


def progress(subject=None, user_id=OWNER, owner=None):
    """One row per (subject, subtopic) with raw accuracy %, lowest mastery first, on the owner's notes.

    The smoothed mastery score is only used for sorting; it is not returned.
    """
    sql = f"""
        SELECT MIN(subject) AS subject, MIN(subtopic) AS subtopic,
               COUNT(*) AS attempts, SUM(correct) AS correct
        FROM attempts WHERE user_id = ? AND {VISIBLE_NOTE}
    """
    params = [user_id, owner or ""]
    if subject:
        sql += " AND LOWER(subject) = LOWER(?)"
        params.append(subject)
    sql += " GROUP BY LOWER(subject), LOWER(subtopic)"

    with connect() as conn:
        rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
    for r in rows:
        r["correct"] = int(r["correct"])

    # Lowest mastery first; with equal mastery, more attempts first.
    rows.sort(key=lambda r: (mastery_score(r["correct"], r["attempts"]), -r["attempts"]))

    for r in rows:
        r["accuracy"] = round(100 * r["correct"] / r["attempts"])
    return rows


def last_score(user_id=OWNER, owner=None):
    """Score on the most recent (local) day with quiz answers on the owner's notes, or None if there are none."""
    with connect() as conn:
        rows = conn.execute(f"SELECT correct, created_at FROM attempts WHERE user_id = ? AND {VISIBLE_NOTE}",
                            (user_id, owner or "")).fetchall()
    if not rows:
        return None
    days = [(local_day(r["created_at"]), r["correct"]) for r in rows]
    last = max(day for day, _ in days)
    marks = [correct for day, correct in days if day == last]
    correct = int(sum(marks))
    return {"day": last, "attempts": len(marks), "correct": correct,
            "accuracy": round(100 * correct / len(marks))}


def note_accuracy(note_id, user_id=OWNER):
    """This user's accuracy on one note, or None if they never tried its quiz."""
    with connect() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS attempts, SUM(correct) AS correct FROM attempts WHERE note_id = ? AND user_id = ?",
            (note_id, user_id),
        ).fetchone()
    if row["attempts"] == 0:
        return None
    correct = int(row["correct"])
    return {"attempts": row["attempts"], "correct": correct, "accuracy": round(100 * correct / row["attempts"])}


# ---------- Flashcards: shared cards, per-user schedule ----------

def today():
    return date.today().isoformat()


# The owner's cards with this user's schedule. A card the user never reviewed is new: due today.
# Params: today, user_id, owner or "".
CARD_SELECT = """
    SELECT c.id, c.note_id, c.front, c.back, c.subtopic, c.subject,
           COALESCE(cs.ease, 2.5) AS ease,
           COALESCE(cs.interval_days, 0) AS interval_days,
           COALESCE(cs.repetitions, 0) AS repetitions,
           COALESCE(cs.due_date, ?) AS due_date,
           cs.last_reviewed
    FROM cards c JOIN notes n ON n.id = c.note_id
    LEFT JOIN card_state cs ON cs.card_id = c.id AND cs.user_id = ?
    WHERE COALESCE(n.user_id, '') = ?
"""


def insert_cards(conn, note_id, subject, cards):
    """Insert flashcards for a note."""
    conn.executemany(
        """INSERT INTO cards (note_id, front, back, subtopic, subject, due_date)
           VALUES (?, ?, ?, ?, ?, ?)""",
        [
            (note_id, c.get("front", ""), c.get("back", ""), c.get("subtopic", ""), subject, today())
            for c in cards
            if c.get("front") and c.get("back")  # skip broken cards from the model
        ],
    )


def save_cards(note_id, subject, cards):
    with connect() as conn:
        insert_cards(conn, note_id, subject, cards)


def note_cards(note_id, user_id=OWNER, owner=None):
    with connect() as conn:
        rows = conn.execute(CARD_SELECT + " AND c.note_id = ? ORDER BY c.id",
                            (today(), user_id, owner or "", note_id)).fetchall()
    return [dict(r) for r in rows]


def count_cards(note_id):
    with connect() as conn:
        return conn.execute("SELECT COUNT(*) AS n FROM cards WHERE note_id = ?", (note_id,)).fetchone()["n"]


def get_card(card_id, user_id=OWNER, owner=None):
    with connect() as conn:
        row = conn.execute(CARD_SELECT + " AND c.id = ?", (today(), user_id, owner or "", card_id)).fetchone()
    return dict(row) if row else None


def due_cards(subject=None, on=None, user_id=OWNER, owner=None):
    """The owner's cards due for this user on the given day (default today) or earlier, oldest due first."""
    sql = CARD_SELECT + " AND COALESCE(cs.due_date, ?) <= ?"
    params = [today(), user_id, owner or "", today(), on or today()]
    if subject:
        sql += " AND LOWER(c.subject) = LOWER(?)"
        params.append(subject)
    sql += " ORDER BY due_date, c.id"
    with connect() as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


def update_card(card_id, ease, interval_days, repetitions, due_date, user_id=OWNER):
    """Save this user's schedule for one card."""
    with connect() as conn:
        conn.execute(
            """INSERT INTO card_state (user_id, card_id, ease, interval_days, repetitions, due_date, last_reviewed)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (user_id, card_id) DO UPDATE SET
                 ease = excluded.ease, interval_days = excluded.interval_days,
                 repetitions = excluded.repetitions, due_date = excluded.due_date,
                 last_reviewed = excluded.last_reviewed""",
            (user_id, card_id, ease, interval_days, repetitions, due_date, now()),
        )


# ---------- AI tutor caches (shared) ----------

def get_explanation(subject, subtopic, owner=None):
    with connect() as conn:
        row = conn.execute(
            """SELECT data, created_at FROM explanations
               WHERE COALESCE(user_id, '') = ? AND LOWER(subject) = LOWER(?) AND LOWER(subtopic) = LOWER(?)""",
            (owner or "", subject, subtopic),
        ).fetchone()
    return {**json.loads(row["data"]), "created_at": row["created_at"]} if row else None


def save_explanation(subject, subtopic, data, owner=None):
    """Save (or replace, after "Regenerate") the explanation of one subtopic of the owner's subject."""
    with connect() as conn:
        conn.execute(
            """DELETE FROM explanations
               WHERE COALESCE(user_id, '') = ? AND LOWER(subject) = LOWER(?) AND LOWER(subtopic) = LOWER(?)""",
            (owner or "", subject, subtopic),
        )
        conn.execute(
            "INSERT INTO explanations (user_id, subject, subtopic, data, created_at) VALUES (?, ?, ?, ?, ?)",
            (owner, subject, subtopic, json.dumps(data, ensure_ascii=False), now()),
        )


def get_why(note_id, question_index, chosen):
    with connect() as conn:
        row = conn.execute(
            "SELECT text FROM why_wrong WHERE note_id = ? AND question_index = ? AND chosen = ?",
            (note_id, question_index, chosen),
        ).fetchone()
    return row["text"] if row else None


def save_why(note_id, question_index, chosen, text):
    with connect() as conn:
        conn.execute(
            """INSERT INTO why_wrong (note_id, question_index, chosen, text, created_at) VALUES (?, ?, ?, ?, ?)
               ON CONFLICT (note_id, question_index, chosen) DO UPDATE SET
                 text = excluded.text, created_at = excluded.created_at""",
            (note_id, question_index, chosen, text, now()),
        )


# ---------- Token usage ----------

def log_usage(feature, model, usage):
    """Save one Gemini call: token counts, which try it was and how many seconds it took (study_ai.log_usage)."""
    with connect() as conn:
        conn.execute(
            """INSERT INTO ai_usage
               (feature, model, prompt_tokens, output_tokens, thinking_tokens, total_tokens, created_at, attempt, seconds)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (feature, model, usage["prompt_tokens"], usage["output_tokens"],
             usage["thinking_tokens"], usage["total_tokens"], now(), usage.get("attempt"), usage.get("seconds")),
        )


def usage_summary():
    """Per feature: calls and tokens today and in total, the average tokens per call and seconds per call.

    Added up in Python so "today" (local time) works the same on SQLite and Postgres.
    """
    with connect() as conn:
        rows = conn.execute(
            "SELECT feature, prompt_tokens, output_tokens, thinking_tokens, total_tokens, created_at, seconds FROM ai_usage"
        ).fetchall()
    day = today()
    features = {}
    for r in rows:
        f = features.setdefault(r["feature"], {
            "feature": r["feature"], "calls_today": 0, "tokens_today": 0, "calls": 0, "tokens": 0,
            "prompt": 0, "output": 0, "thinking": 0, "seconds": 0.0, "timed": 0,
        })
        if r["seconds"] is not None:  # older rows have no time
            f["seconds"] += r["seconds"]
            f["timed"] += 1
        f["calls"] += 1
        f["tokens"] += r["total_tokens"] or 0
        f["prompt"] += r["prompt_tokens"] or 0
        f["output"] += r["output_tokens"] or 0
        f["thinking"] += r["thinking_tokens"] or 0
        if local_day(r["created_at"]) == day:
            f["calls_today"] += 1
            f["tokens_today"] += r["total_tokens"] or 0
    result = []
    for f in features.values():
        n = f["calls"]
        result.append({
            "feature": f["feature"], "calls_today": f["calls_today"], "tokens_today": f["tokens_today"],
            "calls": n, "tokens": f["tokens"],
            "avg_prompt": round(f.pop("prompt") / n), "avg_output": round(f.pop("output") / n),
            "avg_thinking": round(f.pop("thinking") / n), "avg_total": round(f["tokens"] / n),
            "avg_seconds": round(f["seconds"] / f["timed"], 1) if f["timed"] else None,
        })
    return sorted(result, key=lambda f: f["tokens"], reverse=True)


# ---------- Answer cache (shared) ----------

def cache_get(key):
    with connect() as conn:
        row = conn.execute("SELECT data FROM ai_cache WHERE key = ?", (key,)).fetchone()
    return json.loads(row["data"]) if row else None


def cache_put(key, feature, data):
    with connect() as conn:
        conn.execute(
            """INSERT INTO ai_cache (key, feature, data, created_at) VALUES (?, ?, ?, ?)
               ON CONFLICT (key) DO UPDATE SET feature = excluded.feature, data = excluded.data,
                 created_at = excluded.created_at""",
            (key, feature, json.dumps(data, ensure_ascii=False), now()),
        )


# ---------- Daily AI limits (per user) ----------

def utc_day():
    return datetime.now(timezone.utc).date().isoformat()


def used_today(kind, user_id=None):
    """How many times this kind of action was counted today (UTC): by one user, or by everyone (user_id None)."""
    sql, params = "SELECT COALESCE(SUM(n), 0) AS n FROM quota WHERE day = ? AND kind = ?", [utc_day(), kind]
    if user_id is not None:
        sql += " AND user_id = ?"
        params.append(user_id)
    with connect() as conn:
        return int(conn.execute(sql, params).fetchone()["n"])


def count_use(user_id, kind):
    with connect() as conn:
        conn.execute(
            """INSERT INTO quota (user_id, day, kind, n) VALUES (?, ?, ?, 1)
               ON CONFLICT (user_id, day, kind) DO UPDATE SET n = quota.n + 1""",
            (user_id, utc_day(), kind),
        )


# ---------- Users (Google accounts) ----------

def get_user(user_id):
    with connect() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (int(user_id),)).fetchone()
    return dict(row) if row else None


def login_user(google_sub, email, name):
    """Find or create the user for this Google account. Returns (user, created)."""
    with connect() as conn:
        row = conn.execute("SELECT id FROM users WHERE google_sub = ?", (google_sub,)).fetchone()
        if row:
            conn.execute("UPDATE users SET email = ?, name = ? WHERE id = ?", (email, name, row["id"]))
            user_id, created = row["id"], False
        else:
            user_id = conn.insert("INSERT INTO users (google_sub, email, name, created_at) VALUES (?, ?, ?, ?)",
                                  (google_sub, email, name, now()))
            created = True
    return get_user(user_id), created


def move_progress(from_user, to_user):
    """Give from_user's quiz answers, card schedules and own practice MCQs to to_user (a guest who just
    signed in). The practice MCQs join the user's copy of the demo note on "Load demo subjects"."""
    with connect() as conn:
        conn.execute("UPDATE attempts SET user_id = ? WHERE user_id = ?", (to_user, from_user))
        conn.execute(
            """INSERT INTO extra_mcqs (user_id, note_id, mcqs) SELECT ?, note_id, mcqs FROM extra_mcqs
               WHERE user_id = ? ON CONFLICT DO NOTHING""",
            (to_user, from_user),
        )
        conn.execute("DELETE FROM extra_mcqs WHERE user_id = ?", (from_user,))
        conn.execute(
            """INSERT INTO card_state (user_id, card_id, ease, interval_days, repetitions, due_date, last_reviewed)
               SELECT ?, card_id, ease, interval_days, repetitions, due_date, last_reviewed
               FROM card_state WHERE user_id = ? ON CONFLICT DO NOTHING""",
            (to_user, from_user),
        )
        conn.execute("DELETE FROM card_state WHERE user_id = ?", (from_user,))


def move_subject(name, from_owner, to_owner):
    """Give one subject (with its notes and explanations) to another owner (None = the demo).

    Returns False, changing nothing, if the new owner already has a subject with that name.
    """
    with connect() as conn:
        taken = conn.execute("SELECT 1 FROM subjects WHERE COALESCE(user_id, '') = ? AND LOWER(name) = LOWER(?)",
                             (to_owner or "", name)).fetchone()
        if taken:
            return False
        for table, column in (("subjects", "name"), ("notes", "subject"), ("explanations", "subject")):
            conn.execute(f"UPDATE {table} SET user_id = ? WHERE COALESCE(user_id, '') = ? AND LOWER({column}) = LOWER(?)",
                         (to_owner, from_owner or "", name))
    return True


def copy_demo(owner):
    """Copy the demo subjects this user doesn't have yet (with notes, MCQs and flashcards) into their account.

    Their own quiz answers and card schedules on the demo copies move along (e.g. from before they signed in).
    Returns how many subjects were copied.
    """
    copied = 0
    with connect() as conn:
        have = {r["name"].casefold() for r in conn.execute("SELECT name FROM subjects WHERE user_id = ?", (owner,))}
        for subject in conn.execute("SELECT name FROM subjects WHERE user_id IS NULL ORDER BY id").fetchall():
            if subject["name"].casefold() in have:
                continue
            ensure_subject(conn, subject["name"], owner)
            copied += 1
            notes = conn.execute("SELECT id FROM notes WHERE user_id IS NULL AND LOWER(subject) = LOWER(?) ORDER BY id",
                                 (subject["name"],)).fetchall()
            for note in notes:
                new_note = conn.insert(
                    """INSERT INTO notes (user_id, subject, topic, notes, mcqs, created_at, filename, pdf_path, pdf_hash,
                                          source_text)
                       SELECT ?, ?, topic, notes, mcqs, ?, filename, pdf_path, pdf_hash, source_text
                       FROM notes WHERE id = ?""",
                    (owner, subject["name"], now(), note["id"]),
                )
                conn.execute("UPDATE attempts SET note_id = ? WHERE user_id = ? AND note_id = ?",
                             (new_note, owner, note["id"]))
                own = guest_mcqs(conn, owner, [note["id"]]).get(note["id"])
                if own:  # their practice MCQs from guest days: after the note's own, so indexes stay valid
                    mcqs = json.loads(conn.execute("SELECT mcqs FROM notes WHERE id = ?", (new_note,)).fetchone()["mcqs"])
                    conn.execute("UPDATE notes SET mcqs = ? WHERE id = ?",
                                 (json.dumps(mcqs + own, ensure_ascii=False), new_note))
                    conn.execute("DELETE FROM extra_mcqs WHERE user_id = ? AND note_id = ?", (owner, note["id"]))
                for card in conn.execute("SELECT id FROM cards WHERE note_id = ? ORDER BY id", (note["id"],)).fetchall():
                    new_card = conn.insert(
                        """INSERT INTO cards (note_id, front, back, subtopic, subject, due_date)
                           SELECT ?, front, back, subtopic, subject, due_date FROM cards WHERE id = ?""",
                        (new_note, card["id"]),
                    )
                    conn.execute("UPDATE card_state SET card_id = ? WHERE user_id = ? AND card_id = ?",
                                 (new_card, owner, card["id"]))
    return copied


def delete_user(user_id):
    """Delete a user with everything they own and their progress, in one transaction.

    Returns the PDF paths their notes used, so the caller can remove files nobody else uses.
    """
    theirs = "SELECT id FROM notes WHERE user_id = ?"
    with connect() as conn:
        paths = [r["pdf_path"] for r in conn.execute("SELECT pdf_path FROM notes WHERE user_id = ?", (user_id,))]
        conn.execute(f"DELETE FROM card_state WHERE user_id = ? OR card_id IN (SELECT id FROM cards WHERE note_id IN ({theirs}))",
                     (user_id, user_id))
        conn.execute(f"DELETE FROM attempts WHERE user_id = ? OR note_id IN ({theirs})", (user_id, user_id))
        conn.execute(f"DELETE FROM why_wrong WHERE note_id IN ({theirs})", (user_id,))
        conn.execute(f"DELETE FROM cards WHERE note_id IN ({theirs})", (user_id,))
        for table in ("notes", "subjects", "explanations", "quota", "extra_mcqs"):
            conn.execute(f"DELETE FROM {table} WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM users WHERE id = ?", (int(user_id),))
    return [p for p in paths if p]


if __name__ == "__main__":  # one-time schema setup, e.g. against the production DATABASE_URL
    init_db()
    print("Schema ready:", "postgres" if is_postgres() else DB_PATH)
