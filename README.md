<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/banner-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="docs/banner-light.svg">
  <img alt="Lapse. Read it once. Fix what slips." src="docs/banner-light.svg" width="100%">
</picture>

<p>Upload a lecture PDF. Get notes, MCQs and flashcards. See what you keep getting wrong, and review it before you forget.</p>

<p>
  <a href="https://lapse-notes.vercel.app/demo"><strong>Live demo</strong></a> ·
  <a href="#features">Features</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#run-locally">Run locally</a>
</p>

<p>
  <a href="https://lapse-notes.vercel.app/demo"><img alt="Live demo" src="https://img.shields.io/badge/live_demo-lapse--notes.vercel.app-000000?style=flat-square"></a>
  <img alt="Python 3.12" src="https://img.shields.io/badge/python-3.12-333333?style=flat-square&logo=python&logoColor=white">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-0.165-333333?style=flat-square&logo=fastapi&logoColor=white">
  <img alt="PostgreSQL" src="https://img.shields.io/badge/PostgreSQL-Neon-333333?style=flat-square&logo=postgresql&logoColor=white">
  <img alt="Gemini API" src="https://img.shields.io/badge/Gemini-API-333333?style=flat-square&logo=googlegemini&logoColor=white">
  <img alt="KaTeX" src="https://img.shields.io/badge/KaTeX-0.19-333333?style=flat-square">
  <img alt="Tests" src="https://img.shields.io/badge/tests-247_passing-000000?style=flat-square">
</p>

<img src="docs/demo.gif" alt="Lapse demo: home, a subject, notes with math, a quiz answer, a flashcard flip, the Progress page" width="100%">

</div>

## Why I built it

During exam prep my lecture PDFs were scattered across folders, chats and downloads. I would read a chapter, feel fine, and a week later get the same questions wrong again. I wanted one place that turns each lecture into something I can test myself on, and that remembers which topics keep slipping so I don't have to.

## Features

| Feature | What it does |
|---|---|
| **Study** | |
| Notes from PDFs | Upload a lecture PDF (up to 4 MB). Gemini writes short, numbered study notes for it. |
| MCQs | Multiple-choice questions with the correct answer shuffled to a random slot, an explanation for each, and **Generate more** that skips questions you already have. |
| Flashcards | Front/back cards made from the same lecture, reviewed in **Daily Revision** with Space to flip and 1/2 to rate. |
| Photos of notes | Upload 1-10 photos (HEIC included) of handwritten or printed notes. Unreadable parts are marked `[unclear]` instead of guessed. |
| Math | Notes, questions and cards use LaTeX, rendered with self-hosted KaTeX. |
| **Learning that adapts** | |
| Weak topics | Every answer is saved. **Progress** lists topics weakest first, and the subject quiz picks weak topics more often. |
| Spaced repetition | Flashcards are scheduled with SM-2: a card you remember comes back after 1, 6, 15, 38, 95 days. A card you forget comes back tomorrow. |
| AI tutor | **Explain** a weak topic (short paragraphs, one worked example, 3 key points), **Why?** on a wrong answer, and **Practice**: new questions for your 3 weakest topics. |
| **Accounts** | |
| Google sign-in | Your own subjects, PDFs and progress. Guest progress moves to your account on first sign-in. |
| Demo mode | Try it without an account on a read-only set of demo subjects. Your answers and card schedule are still saved for you. |
| Data isolation | Every query is filtered by owner. Someone else's subject, PDF or card is simply "not found". |
| Daily limits | Per user per UTC day: 5 uploads, 10 "Generate more" runs, 20 new AI answers. Cached answers are free. |

## Screenshots

<table>
  <tr>
    <td width="50%"><img src="docs/screenshots/home.webp" alt="Home page with the Today box and subject cards"></td>
    <td width="50%"><img src="docs/screenshots/notes.webp" alt="Notes for a lecture with rendered math"></td>
  </tr>
  <tr>
    <td align="center"><sub><b>Home.</b> Cards due, weakest topic and last score at a glance.</sub></td>
    <td align="center"><sub><b>Notes.</b> Propositional logic rendered with KaTeX.</sub></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/quiz.webp" alt="Quiz session report with a Why? explanation"></td>
    <td><img src="docs/screenshots/revision.webp" alt="Daily Revision flashcard, flipped"></td>
  </tr>
  <tr>
    <td align="center"><sub><b>Quiz report.</b> Each wrong answer, with <b>Why?</b> explaining your mistake.</sub></td>
    <td align="center"><sub><b>Daily Revision.</b> One card at a time, Forgot or Remembered.</sub></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/progress.webp" alt="Progress page, topics weakest first"></td>
    <td align="center"><img src="docs/screenshots/mobile.webp" alt="Home page on a 375px phone screen" width="60%"></td>
  </tr>
  <tr>
    <td align="center"><sub><b>Progress.</b> Topics weakest first, with Explain and Practice.</sub></td>
    <td align="center"><sub><b>Mobile.</b> The same app at 375px.</sub></td>
  </tr>
</table>

## How it works

The frontend is one HTML page and plain JavaScript, with no build step. FastAPI serves it and the JSON API. Vercel runs the app in Singapore (`sin1`), next to the Neon database, and calls the Gemini API for everything the AI writes.

```mermaid
flowchart LR
    B["Browser<br/>vanilla JS + KaTeX"] -- "JSON over HTTPS" --> F["FastAPI on Vercel<br/>region sin1"]
    F -- "psycopg pool" --> N[("Neon Postgres<br/>Singapore")]
    F -- "google-genai" --> G["Gemini API<br/>main model + fallbacks"]
    F -- "OAuth code flow" --> O["Google sign-in"]
```

An upload is split into steps so no single request runs too long. The notes come first, then the browser asks for MCQs and flashcards in parallel:

```mermaid
sequenceDiagram
    participant B as Browser
    participant F as FastAPI
    participant G as Gemini
    participant D as Postgres
    B->>F: POST /generate with the PDF
    F->>F: extract text with pypdf
    F->>G: notes prompt, 90 s timeout
    G-->>F: notes JSON
    F->>D: save note and source text
    F-->>B: note id
    par MCQs
        B->>F: POST /notes/id/mcqs
        F->>G: MCQ prompt, 60 s timeout
        G-->>F: questions
        F-->>B: MCQs saved
    and Flashcards
        B->>F: POST /notes/id/flashcards
        F->>G: lite model, 60 s timeout
        G-->>F: cards
        F-->>B: cards saved
    end
    Note over F,G: Timeout or 503: one retry, then the next model.<br/>No new try starts if it could pass 240 s.
```

## Engineering notes

<details>
<summary><b>Ranking weak topics with Laplace smoothing</b></summary>

<br>

Raw accuracy is a bad way to sort topics with only a few answers. One right answer reads as 100% "mastered", and one wrong answer as 0%, the "worst topic ever". So the order uses a smoothed score, as if you had already answered two extra questions, one right and one wrong:

```
mastery = (correct + 1) / (attempts + 2)
```

| Answers | Raw accuracy | Smoothed |
|---|---:|---:|
| 1 right | 100% | 67% |
| 1 wrong | 0% | 33% |
| 10 right | 100% | 92% |
| 10 wrong | 0% | 8% |

With little evidence the score stays near 50%. With many answers it approaches the real rate. A topic with 0 of 1 right is not ranked below one with 0 of 10.

The smoothed number is used only for **sorting** and for weighting the quiz picker. What you **see** (bar length, colour, the % text) is raw accuracy. An earlier version showed the smoothed value, and "1 of 1 correct, 67%" was confusing. The smoothed value is not sent to the page at all, so it can't show up by accident.

The subject quiz gives each question the weight `1 - mastery` and draws without replacement using the Efraimidis-Spirakis key `random() ** (1 / weight)`. A test runs 500 quizzes and checks that weak questions appear more than 3 times as often as strong ones, and that strong ones still appear.

</details>

<details>
<summary><b>SM-2 spaced repetition</b></summary>

<br>

Each card stores `ease` (starts at 2.5), `interval_days` and `repetitions`. After a review:

- Forgot: repetitions reset, the card is due tomorrow.
- Remembered: the 1st interval is 1 day, the 2nd is 6, after that `interval × ease`.
- `ease += 0.1 - (5 - q) × (0.08 + (5 - q) × 0.02)`, never below 1.3.

A new card, remembered every time (ease stays 2.5):

| Review | Interval | Next review in |
|---:|---|---:|
| 1 | 1 | 1 day |
| 2 | 6 | 6 days |
| 3 | 6 × 2.5 = 15 | 15 days |
| 4 | 15 × 2.5 = 37.5 | 38 days |
| 5 | 38 × 2.5 = 95 | 95 days |

Five reviews cover about five months. Two details matter. Python's `round(37.5)` is 38 but `round(12.5)` is 12 (banker's rounding), so `srs.py` uses `floor(x + 0.5)`. And a card forgotten twice in one session only counts once: the repeat at the end of the session is practice and is not sent to the server, as in the original SM-2.

`sm2()` is a pure function of numbers in, numbers out, so `tests/test_srs.py` checks the 1, 6, 15, 38, 95 sequence directly.

</details>

<details>
<summary><b>Cutting Gemini tokens by about 50%</b></summary>

<br>

I logged `usage_metadata` from every call into an `ai_usage` table first, then wrote `measure_tokens.py` to run every feature once on a real 16-page PDF. Average tokens per call, gemini-3.6-flash, empty cache:

| Feature | Before | After | Change |
|---|---:|---:|---:|
| generate | 13,767 | 10,582 | −23% |
| more_mcqs | 12,594 | 4,281 | −66% |
| flashcards | 11,666 | 4,068 | −65% |
| explain | 2,255 | 1,356 | −40% |
| practice | 4,024 | 2,421 | −40% |
| why_wrong | 1,075 | 232 | −78% |

A full run went from about 45,400 to 22,900 tokens (−49%). What made the difference:

- **Thinking budget per task.** Thinking was 2,000-2,900 tokens per call. Why? and flashcards now use the lite model with `MINIMAL` thinking, the rest `LOW`.
- **Extract the PDF text once** with pypdf and store it. Later features send text, not the PDF.
- **Send only what's needed.** `context.py` splits the text into ~600-character chunks and scores them by shared word stems with the topic. "Generate more" sends at most 9,000 characters: the chunks the existing questions cover least.
- **Cache by hash.** `sha256(feature + input)` keys answers in `ai_cache`, so an identical generate, explain or Why? costs 0 tokens.

</details>

<details>
<summary><b>Making it fast</b></summary>

<br>

| Change | Effect |
|---|---|
| Vercel function region moved to `sin1`, next to Neon Singapore | `/today` went from 2.9 s to about 0.15 s |
| No schema setup on cold start for Postgres; `python db.py` runs it once | Cold starts skip a round of `CREATE TABLE IF NOT EXISTS` |
| Page skeleton drawn immediately, before the first data arrives | The page has its layout at once, not a blank screen |

The region fix was the big one. The function ran far from the database in Singapore, and one page makes several queries, so every page paid that distance several times. Moving the function next to the database sped up every page at once, without changing any code.

</details>

<details>
<summary><b>Reliability: timeouts, retries, fallbacks</b></summary>

<br>

Each feature has its own model choice, output limit, thinking level and timeout in one table:

```python
TASKS = {
    "generate":   {"lite": False, "max_tokens": 4096, "thinking": "LOW",     "timeout": 90},  # notes only
    "more_mcqs":  {"lite": False, "max_tokens": 4096, "thinking": "LOW",     "timeout": 60},
    "practice":   {"lite": False, "max_tokens": 6144, "thinking": "LOW",     "timeout": 60},
    "explain":    {"lite": False, "max_tokens": 4096, "thinking": "LOW",     "timeout": 30},
    "flashcards": {"lite": True,  "max_tokens": 3072, "thinking": "MINIMAL", "timeout": 60},
    "why_wrong":  {"lite": True,  "max_tokens": 1024, "thinking": "MINIMAL", "timeout": 30},
}
```

- **Bad answers are retried.** Broken JSON, a list-wrapped object (`[ {...} ]`) or a wrong shape is caught by a `validate_*` function and retried, up to 3 tries per model.
- **Timeouts and 503s** get one retry, then the next model in `GEMINI_FALLBACKS`.
- **A 240 s deadline.** Vercel stops a function at 300 s. No new try starts if it could pass 240 s, so the user gets a clear error instead of a killed request.
- **Generation is split.** One request used to make notes, MCQs and flashcards together. Now `/generate` makes the notes, and the page asks for MCQs and flashcards in parallel. For a PDF sent as a file, the Gemini file URI is kept for about 48 hours and reused by those steps.
- **Readable errors.** Any Gemini failure becomes a 502 with a message the page can show, never a bare 500.

</details>

<details>
<summary><b>Multi-user safety</b></summary>

<br>

- **Guests** get a random id in an httpOnly `lapse_uid` cookie. They see the demo subjects (rows with no owner) read-only, and their answers and card schedule are saved under that id.
- **Google sign-in** uses Authlib's code flow. A signed `lapse_session` cookie holds the user id. On first sign-in the guest's progress moves to the account.
- **Ownership checks return 404, not 403.** Every query on subjects, notes and explanations matches the owner:

  ```sql
  WHERE id = ? AND COALESCE(user_id, '') = ?
  ```

  Another user's row is simply not found, so the API doesn't even confirm it exists.
- **Isolation tests.** `tests/test_isolation.py` has 15 tests with two real users: other users' data is 404 on every route, the same subject name never mixes, the demo is read-only, deleting an account removes only that account's data.
- **Limits.** Per user per UTC day: 5 uploads, 10 "Generate more", 20 new AI answers. Guests get 10 each and 200 for all guests together. Over a limit returns 429 with what's left and when it resets.

</details>

<details>
<summary><b>Math: LaTeX in, KaTeX out</b></summary>

<br>

Every prompt asks for LaTeX in `$...$` and `$$...$$`, and says to double every backslash because the answer is JSON. Models forget. In JSON, `"\neg p"` loads as a newline followed by `eg p`, and `"\land"` doesn't load at all. So before `json.loads`, a small repair runs only inside math spans:

```python
def fix_latex_escapes(raw):
    """A lone backslash before a letter is doubled; "\\land" stays."""
    return MATH_SPAN.sub(lambda m: LONE_BACKSLASH.sub(r"\\\\", m.group()), raw)
```

On the page, `rich()` splits out backtick code first, then renders each math span with `katex.render`. If KaTeX can't parse a span, the raw text is shown in monospace instead of an error. KaTeX 0.19.1 is self-hosted in `static/vendor/katex/` (JS, CSS and woff2 fonts only), so math doesn't depend on a CDN.

</details>

<details>
<summary><b>Two real bugs and what they taught me</b></summary>

<br>

**1. `subjects.map(subjectCard)`**

```js
function subjectCard(s, root = S()) { ... href: `${root}/${s.id}` ... }

subjects.map(subjectCard)            // before: links went to "0/3", "1/5", ...
subjects.map((s) => subjectCard(s))  // after
```

`Array.map` calls its callback with `(item, index, array)`. `subjectCard` had an optional second parameter, so the index silently replaced `root` and every card linked to the wrong place. Lesson: don't pass a function straight to `map` unless it takes exactly one argument.

**2. `replaceChildren` printing "null"**

The home page was built with `replaceChildren(..., subjects.length ? null : el("p", ..., "Create your first subject..."))`. With subjects present, the page showed the word **null**: `replaceChildren` doesn't skip `null`, it turns any non-node into text. The first fix patched that one line. The real fix is one helper that every view now uses:

```js
function setChildren(node, ...kids) {
  node.replaceChildren(...kids.flat(Infinity).filter((k) => k !== null && k !== undefined && k !== false));
}
```

Lesson: native DOM methods stringify anything that isn't a node. Fix a class of bug in one shared place, not at each call site.

</details>

## Tech stack

| Layer | Tech | Why |
|---|---|---|
| Frontend | Vanilla JS, HTML, CSS | One page, hash routing, no build step. Small enough that a framework would add more than it saves. |
| Math | KaTeX 0.19 (self-hosted) | Fast, synchronous rendering. No CDN dependency. |
| Backend | FastAPI 0.165, Python 3.12 | Typed request models with validation for free, and `/docs` for testing routes. |
| Database | PostgreSQL on Neon, SQLite locally | One `db.py` layer for both. Postgres in production, zero setup locally. |
| AI | Gemini API via `google-genai` | Takes PDFs and images directly. A main model plus fallbacks and a lite model for small tasks. |
| PDFs and photos | pypdf, Pillow, pillow-heif | Extract text once. Accept phone photos, HEIC included. |
| Auth | Authlib (Google OAuth), itsdangerous | Google sign-in without storing passwords. Signed session cookies. |
| Hosting | Vercel (FastAPI preset, `sin1`) | Git push deploys, and a region next to the database. |
| Tests | pytest | 247 tests on a temporary SQLite database, with Gemini faked. |

## Project structure

```
app.py               FastAPI routes, auth, ownership, daily limits
db.py                one storage layer: SQLite locally, Postgres when DATABASE_URL is set
study_ai.py          prompts, Gemini calls, retries, fallbacks, validation, caching
srs.py               SM-2 spaced repetition (pure function)
quiz.py              weighted quiz picker, practice planning
context.py           picks the relevant text chunks for a topic (keeps prompts small)
static/
  index.html         the single page
  app.js             hash router, views, quiz, revision, KaTeX rendering
  style.css          monochrome design system
  vendor/katex/      self-hosted KaTeX
tests/               28 test files, pytest
measure_tokens.py    runs every AI feature on a PDF and prints the tokens used
migrate_to_postgres.py  copies local SQLite data into Postgres
main.py              the original command-line version
explanations.md      notes on every step of building it
```

<details>
<summary><b>API routes</b></summary>

<br>

Routes marked * need a signed-in user (401 for guests).

| Method | Route | What it does |
|---|---|---|
| GET | `/auth/login` | Redirect to Google |
| GET | `/auth/callback` | Google redirects back here and signs you in |
| POST | `/auth/logout` | Sign out |
| GET | `/me` | Current user, admin flag, limits, reset time |
| DELETE | `/account` * | Delete the account with all its subjects, PDFs and progress |
| POST | `/demo/copy` * | Copy the demo subjects into your account |
| GET | `/subjects` | Subject cards: PDFs, cards due today, accuracy |
| POST | `/subjects` * | Create a subject |
| PATCH | `/subjects/{id}` * | Rename a subject; an existing name merges the two |
| GET | `/subjects/{id}` | Subject overview, including the 3 weakest topics |
| GET | `/subjects/{id}/quiz` | Mixed MCQs, weak topics more often (`?n=`, `?subtopic=`) |
| POST | `/subjects/{id}/topics/{topic}/explain` | AI explanation, worked example, 3 key points (saved) |
| POST | `/subjects/{id}/practice` | New AI MCQs for the weakest topics |
| POST | `/generate` * | Upload a PDF; 409 if it's already in that subject |
| POST | `/generate/photos` * | Upload 1-10 photos as one note |
| GET | `/notes/{id}` | One note with your accuracy and card count |
| DELETE | `/notes/{id}` * | Delete a note with its answers, flashcards and PDF |
| POST | `/notes/{id}/mcqs` * | Add new MCQs |
| POST | `/notes/{id}/flashcards` * | Add new flashcards |
| POST | `/attempts` | Save one quiz answer |
| POST | `/why` | Why a wrong answer is wrong (saved) |
| GET | `/progress` | Accuracy per topic, weakest first |
| GET | `/today` | Home "Today" box |
| GET | `/cards/due` | Flashcards due today or earlier |
| POST | `/cards/{id}/review` | Review one card (`quality` 0-5) |
| GET | `/usage` | Gemini tokens per feature |
| GET | `/health` | Which database is in use |

</details>

## Run locally

**Prerequisites:** Python 3.12 and a [Gemini API key](https://aistudio.google.com/apikey). Google sign-in is optional: without it the app runs in demo mode as a guest.

**Windows (PowerShell)**

```powershell
git clone https://github.com/saifnawaz/lecture-notes-ai.git
cd lecture-notes-ai
python -m venv venv
venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
copy .env.example .env      # then put your GEMINI_API_KEY in .env
uvicorn app:app --reload
```

**macOS / Linux**

```bash
git clone https://github.com/saifnawaz/lecture-notes-ai.git
cd lecture-notes-ai
python3 -m venv venv
source venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env        # then put your GEMINI_API_KEY in .env
uvicorn app:app --reload
```

Open http://127.0.0.1:8000. Data is stored in `notes.db` (SQLite). API docs are at http://127.0.0.1:8000/docs.

### Environment variables

| Name | Required | What it is |
|---|---|---|
| `GEMINI_API_KEY` | yes | Your Gemini API key |
| `GEMINI_MODEL` | no | Main model, default `gemini-3.6-flash` |
| `GEMINI_FALLBACKS` | no | Comma-separated models to try next, e.g. `gemini-3.5-flash,gemini-3.5-flash-lite` |
| `GEMINI_LITE_MODEL` | no | Model for small tasks (Why?, flashcards), default `gemini-3.5-flash-lite` |
| `GOOGLE_CLIENT_ID` | for sign-in | Google OAuth client ID |
| `GOOGLE_CLIENT_SECRET` | for sign-in | Google OAuth client secret |
| `SESSION_SECRET` | in production | Long random string that signs the login cookie |
| `ADMIN_EMAIL` | no | This Google account has no daily limits and can edit the demo |
| `DAILY_UPLOADS`, `DAILY_GENERATE_MORE`, `DAILY_AI_ANSWERS`, `MAX_UPLOAD_MB` | no | Daily limits, defaults 5, 10, 20 and 4 |
| `DATABASE_URL` | in production | Postgres connection string. Leave empty locally to use SQLite. |

Setting up Google sign-in is covered in [docs/DEPLOY.md](docs/DEPLOY.md#1-google-sign-in).

### Tests

```bash
pytest
```

The tests use a temporary SQLite database and a fake Gemini client, so they need no API key or internet. `tests/test_postgres.py` runs only when `DATABASE_URL` is set. Point it at a dev database or a Neon branch, not production.

## Deploy

Production is Vercel's FastAPI preset in region `sin1`, Neon Postgres in Singapore, and the Gemini API. In short: create the Neon database, run `python db.py` once against it, import the repo into Vercel, set the function region and the environment variables, and check `/health`. The full steps are in **[docs/DEPLOY.md](docs/DEPLOY.md)**.

## Roadmap

Ideas, not promises:

- **Files tab:** see and download the original PDFs and photos of a subject.
- **Exam mode:** a timed quiz across a whole subject, no hints, with a report at the end.
- **Ask your notes:** questions answered only from your own uploaded lectures, with the source shown.

## Author

**Saif Nawaz**, BS Artificial Intelligence student at the University of Karachi.

[Portfolio](https://saifnawaz.vercel.app) · [LinkedIn](https://www.linkedin.com/in/saif-nawaz-154891352) · [saifnawaz.dev@gmail.com](mailto:saifnawaz.dev@gmail.com)
