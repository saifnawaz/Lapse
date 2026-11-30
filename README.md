# Lapse

Organise lecture PDFs by subject and get study notes, quizzes and flashcards, generated with Google Gemini.
Works as a web app (FastAPI) or from the command line.

## Setup

1. Create and activate a virtual environment (Windows):
   ```
   python -m venv venv
   venv\Scripts\activate
   ```
2. Install the packages (`requirements.txt` is what production needs; the dev file adds the test tools):
   ```
   pip install -r requirements-dev.txt
   ```
3. Copy `.env.example` to `.env` and put your Gemini API key in it:
   ```
   GEMINI_API_KEY=your_key_here
   ```
4. For Sign in with Google, set up a Google OAuth client (see [Google sign-in setup](#google-sign-in-setup))
   and fill in `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `SESSION_SECRET` and `ADMIN_EMAIL`.
   Without them the app still runs, but only as a guest (demo).

## Run the web app

```
uvicorn app:app --reload
```

Open http://127.0.0.1:8000. Results are saved in `notes.db` (SQLite) and uploaded PDFs in `uploads/`.
Sign in with Google to upload and edit; your existing local content becomes the demo content.

API docs are at http://127.0.0.1:8000/docs.

## How the app is organised

- **Home**: one card per subject (PDFs, cards due today, quiz accuracy) and **+ New subject**.
- **Subject page** with tabs:
  - **Overview**: accuracy, cards due today, your 3 weakest topics with a **Practice** button
  - **PDFs**: the PDFs in this subject and **Upload PDF** (the subject is filled in for you)
  - **Quiz**: 10 questions mixed from all PDFs in the subject; weak topics come up more often
  - **Daily Revision**: this subject's flashcards that are due today
  - **Progress**: an accuracy bar per topic, weakest first
- **Flashcards tab**: answers hidden until you click a card (or **Show all answers**), a label per card
  (New, Review today, Tomorrow, In X days) and **Study these cards** for this PDF's due cards.
  Text between backticks in notes, MCQs, cards and explanations shows as `inline code`.
- **Math**: Gemini writes formulas in LaTeX (`$...$` inline, `$$...$$` block), also for formulas that are
  images in the PDF. They are rendered with KaTeX, self-hosted in `static/vendor/katex` (no CDN). A formula
  that doesn't parse shows as raw text in mono; math inside backticks is never rendered. Old notes stay plain text.
- **PDF page** with tabs **Notes | Quiz | Flashcards**, plus **Generate more MCQs**,
  **Generate more flashcards** (new items are added, repeats skipped) and **Delete PDF**.
- A breadcrumb at the top (Home › Subject › PDF) takes you back up.

Uploading a PDF saves its notes first, so the page opens quickly; MCQs and flashcards are then made as two
steps side by side ("Notes ✓ · MCQs … · Flashcards …"), each saved on its own, with **Retry** if one fails.
That first batch doesn't count as "Generate more". While anything AI runs, a loader shows the pixel mark,
a timer and, after 45 s, a note that Gemini is busy.

**Photos**: the upload box also takes up to 10 photos (JPG, PNG, WEBP, HEIC) of handwritten notes, a
whiteboard or textbook pages; they become ONE note, in the order shown (reorder or remove them first).
Photos are shrunk in the browser (long side 2000 px, JPEG 80 %) to stay under 4 MB; HEIC is converted to
JPEG on the server (Pillow + pillow-heif). Images aren't stored: only the text and the Gemini file ids.
On a phone the picker also offers the camera. A photo upload counts as one upload.

Uploading the same PDF twice into one subject asks first. After every quiz and every
Daily Revision session you get a report: score, the questions/cards you got wrong with the
right answers, topics to revise, and **Practice mistakes again** (practice rounds aren't saved).

In Daily Revision, click the card or press Space to flip it, then press **Forgot**
(key 1) or **Remembered** (key 2). Forgotten cards come back at the end of the
session. Cards are scheduled with the SM-2 spaced repetition algorithm (`srs.py`).
In quizzes, keys 1-4 pick an option and Enter goes to the next question.
See `explanations.md` for how everything works.

## Accounts: guests, signed-in users and the admin

First visit: a landing page with **Sign in with Google** and **Try the demo**. "Try the demo" (or the
direct link `/demo`) sets the `lapse_mode=demo` cookie, so later visits open Home right away; signing out
clears it and shows the landing page again. `/login` always shows the sign-in page (the header's
**Sign in** button in demo mode goes there; signed in, it says who you are). `/privacy` shows what is stored.

- **Guests** get a random id in an httpOnly cookie on their first visit. They see the read-only
  **demo content** (subjects with no owner) and keep their own quiz answers, flashcard schedule and
  progress. A banner says "Demo mode. Sign in to save your own subjects." Their **Practice weak topics**
  questions are saved for them only (`extra_mcqs`); the demo notes never change.
- **Signed-in users** (Sign in with Google, header) get their own subjects. A new account starts empty,
  with **Load demo subjects** to copy the demo into it. On the first sign-in the guest's progress moves
  to the account. Every query is filtered by owner: someone else's subject, PDF or card is "not found" (404).
- **The admin** is the signed-in user whose email equals `ADMIN_EMAIL`: no daily limits, an **Admin** badge
  in the header, and a **Demo subjects (public)** section on Home. Those pages (`#/demo/s/...`) send
  `X-Demo: 1`, so upload, generate more, rename and delete work on the demo; anyone else sending it gets 403.
  **+ New demo subject** adds one; **Make public demo** / **Move to my subjects** on a subject page moves it
  (`POST /subjects/{id}/move`, same id, progress kept; 409 if the name is taken there).
- The Today box, Progress and weakest topic count only answers on subjects you can see (guests: the demo).
- **Settings** (click your name): email, today's usage, and **Delete my account and data**.

Daily limits per user (UTC day; defaults, change them with the env vars below): 5 uploads (max 4 MB),
10 "Generate more" runs, 20 new AI answers (Explain, Why?, Practice; saved/cached answers are free).
Guests get 10 new AI answers each, 200 for all guests together. Over a limit you get a 429 saying
how many are left and when it resets.

Routes marked * need a signed-in user (401 for guests).

| Method | Route         | What it does                          |
|--------|---------------|---------------------------------------|
| GET    | `/auth/login` | Redirect to Google |
| GET    | `/auth/callback` | Google redirects back here; signs you in |
| POST   | `/auth/logout` | Sign out |
| GET    | `/me`         | `{user, admin, limits, resets_at}`: what the page should show |
| DELETE | `/account` *  | Delete the account with all its subjects, PDFs and progress |
| POST   | `/demo/copy` * | Copy the demo subjects into your account |
| PATCH  | `/subjects/{id}` * | Rename a subject (`name`); an existing name merges the two |
| GET    | `/subjects`   | Subject cards: PDFs, cards due today, accuracy |
| POST   | `/subjects` * | Create a subject (`name`); returns the existing one if the name is taken |
| GET    | `/subjects/{id}` | Subject overview, including the 3 weakest topics |
| GET    | `/subjects/{id}/quiz` | Mixed MCQs, weak topics more often (`?n=`, `?subtopic=`) |
| POST   | `/subjects/{id}/topics/{topic}/explain` | AI explanation, worked example, 3 key points (saved; `?regenerate=true` *) |
| POST   | `/subjects/{id}/practice` | 5-10 new AI MCQs for the weakest topics (`?n=`, default 8) |
| POST   | `/generate` * | Upload a PDF (max 4 MB; `file`, `subject`, `force`); 409 if it's already in that subject |
| GET    | `/notes`      | List PDFs/notes (optional `?subject=`) |
| GET    | `/notes/{id}` | One note with your accuracy and card count |
| DELETE | `/notes/{id}` * | Delete a note with its quiz answers, flashcards and saved PDF |
| POST   | `/notes/{id}/mcqs` * | Add new MCQs (from the saved PDF, or the notes text) |
| POST   | `/notes/{id}/flashcards` * | Add new flashcards (from the saved PDF, or the notes text) |
| GET    | `/notes/{id}/cards` | All flashcards of one note |
| POST   | `/attempts`   | Save one quiz answer (`note_id`, `question_index`, `chosen`) |
| POST   | `/why`        | Why a wrong answer is wrong (`note_id`, `question_index`, `chosen`; saved) |
| GET    | `/progress`   | Accuracy per subtopic, weakest first (optional `?subject=`) |
| GET    | `/usage`      | Gemini tokens per feature: today, total, average per call |
| GET    | `/today`      | Home "Today" box: cards due, weakest topic overall, score on the last quiz day |
| GET    | `/cards/due`  | Flashcards due today or earlier (optional `?subject=`) |
| POST   | `/cards/{id}/review` | Review one card (`quality` 0-5; the page sends 1 = Forgot, 4 = Remembered) |

## Google sign-in setup

1. Open https://console.cloud.google.com, create (or pick) a project.
2. **APIs & Services > OAuth consent screen**: choose **External**, fill in the app name and your email,
   add the scopes `openid`, `email` and `profile`. While it's in **Testing**, add yourself under **Test users**
   (or click **Publish app** so anyone with a Google account can sign in).
3. **APIs & Services > Credentials > Create credentials > OAuth client ID**, type **Web application**.
   Under **Authorized redirect URIs** add one per place the app runs:
   - `http://127.0.0.1:8000/auth/callback` (local; open the app at exactly this host)
   - `https://<your-project>.vercel.app/auth/callback` (production)
4. Copy the client ID and secret into the env vars:

   | Name | Value |
   |------|-------|
   | `GOOGLE_CLIENT_ID` | the OAuth client ID |
   | `GOOGLE_CLIENT_SECRET` | the OAuth client secret |
   | `SESSION_SECRET` | a long random string, e.g. `python -c "import secrets; print(secrets.token_hex(32))"` (required in production; signs the login cookie) |
   | `ADMIN_EMAIL` | your Google email: that account has no daily limits |
   | `DAILY_UPLOADS`, `DAILY_GENERATE_MORE`, `DAILY_AI_ANSWERS`, `MAX_UPLOAD_MB` | optional; defaults 5, 10, 20 and 4 |

Without `SESSION_SECRET` locally, a random one is used, so you are signed out when the server restarts.

## Renaming or merging subjects

Subjects are matched ignoring case, so "discrete mathematics" joins "Discrete Mathematics".
Signed-in users rename their own subjects on the subject page. To merge two demo subjects, use the
rename script (it updates notes, quiz answers and flashcards):

```
python rename_subject.py                                  # list subjects
python rename_subject.py "discrete" "Discrete Mathematics"
```

## Run the tests

```
pytest
```

The tests use a temporary SQLite database. `tests/test_postgres.py` is a smoke test that runs only
when `DATABASE_URL` is set; point it at a dev database or a Neon branch, not the live demo:

```
set DATABASE_URL=postgresql://...      (PowerShell: $env:DATABASE_URL="postgresql://...")
pytest tests/test_postgres.py
```

## Deploy (Neon + Vercel)

Locally the app uses SQLite. When `DATABASE_URL` is set it uses Postgres instead, and writes nothing
to disk: uploaded PDFs are read in memory and only their text is stored.

1. **Neon**: create a project at https://neon.tech. On the project dashboard click **Connect** and copy the
   connection string (it ends with `?sslmode=require`). The pooled one (host contains `-pooler`) works.
2. **Copy your local data** (optional) into the empty Neon database:
   ```
   set DATABASE_URL=postgresql://...      (PowerShell: $env:DATABASE_URL="postgresql://...")
   python migrate_to_postgres.py                  # subjects, notes, MCQs, cards, explanations
   python migrate_to_postgres.py --with-progress  # the same, plus your own quiz answers and card schedule
   ```
   Then remove `DATABASE_URL` from that terminal (or close it), so local runs use SQLite again.
3. **Vercel**: push the repo to GitHub, then on https://vercel.com click **Add New... > Project** and import
   the repo. Vercel detects FastAPI: keep **Framework Preset: FastAPI** and the default build settings.
   It serves the `app` from `app.py` at the root; FastAPI itself serves the frontend from `static/`.
   Python 3.12 comes from `.python-version`, the packages from `requirements.txt`. No `vercel.json` is needed.
4. In the project's **Settings > Environment Variables**, add (for Production):

   | Name | Value |
   |------|-------|
   | `GEMINI_API_KEY` | your Gemini API key |
   | `GEMINI_MODEL` | e.g. `gemini-3.6-flash` |
   | `GEMINI_FALLBACKS` | e.g. `gemini-3.5-flash,gemini-3.5-flash-lite` |
   | `DATABASE_URL` | the Neon connection string |
   | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `SESSION_SECRET`, `ADMIN_EMAIL` | see [Google sign-in setup](#google-sign-in-setup) |

5. **Deploy** (Deployments > Redeploy after adding the variables). The app does not create tables on Postgres
   (keeps cold starts fast): `migrate_to_postgres.py` creates them, or run `python db.py` once with
   `DATABASE_URL` set (also after adding a table). Without `DATABASE_URL` the app refuses to start on Vercel (its disk is read-only).
   **After an update that adds columns** (e.g. `seconds`/`attempt` on `ai_usage`, `gemini_file` on `notes`),
   run `python db.py` against Postgres again before deploying; every statement is safe to repeat.
   **Upgrading an existing database to accounts:** run `python db.py` with `DATABASE_URL` set *before*
   deploying the new code. It adds the `users` and `quota` tables and the owner columns; existing
   subjects and notes become the demo content. The app refuses to start without `SESSION_SECRET` on Postgres.
6. Open `https://<your-project>.vercel.app/health`. It should show `{"ok": true, "db": "postgres"}`;
   `"sqlite"` means `DATABASE_URL` is missing, and status 503 with `"ok": false` means the database can't be reached.
7. Open the site, click **Sign in with Google** (with the `ADMIN_EMAIL` account) and upload a PDF to check everything.

Limits to know: Vercel accepts request bodies up to 4.5 MB (hence the 4 MB PDF limit), and a request can
only run as long as your plan's function duration allows; first-time generation of a long PDF takes
up to a minute.

## Run from the command line

```
python main.py lecture.pdf
python main.py --models
```

## Files

- `study_ai.py`: Gemini logic (prompt, retries, fallback models)
- `app.py`: FastAPI server
- `db.py`: storage, SQLite locally or Postgres when `DATABASE_URL` is set
- `migrate_to_postgres.py`: copy the local `notes.db` into Postgres
- `.python-version`, `.vercelignore`: Vercel deployment (Vercel runs `app.py` with its FastAPI preset)
- `srs.py`: SM-2 spaced repetition math
- `quiz.py`: picks subject quiz questions, weak topics more often; plans AI practice
- `context.py`: picks the notes and PDF text about given topics (keeps prompts small)
- `measure_tokens.py`: runs every AI feature once on a PDF and prints the tokens used
- `rename_subject.py`: rename or merge a subject
- `static/`: frontend (HTML, CSS, JS)
- `main.py`: command-line version
- `tests/`: pytest tests
