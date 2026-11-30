# Deploying Lapse

Production runs on **Vercel** (FastAPI preset) with a **Neon** Postgres database and the **Gemini API**.
Locally the app uses SQLite. When `DATABASE_URL` is set it uses Postgres instead and writes nothing
to disk: uploaded PDFs are read in memory and only their text is stored.

[Back to the README](../README.md)

## 1. Google sign-in

1. Open https://console.cloud.google.com and create (or pick) a project.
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
   | `SESSION_SECRET` | a long random string: `python -c "import secrets; print(secrets.token_hex(32))"` (required in production; signs the login cookie) |
   | `ADMIN_EMAIL` | your Google email: that account has no daily limits |
   | `DAILY_UPLOADS`, `DAILY_GENERATE_MORE`, `DAILY_AI_ANSWERS`, `MAX_UPLOAD_MB` | optional; defaults 5, 10, 20 and 4 |

Without `SESSION_SECRET` locally, a random one is used, so you are signed out when the server restarts.

## 2. Neon

Create a project at https://neon.tech, in the region closest to your users (the live demo uses **Singapore**).
On the project dashboard click **Connect** and copy the connection string (it ends with `?sslmode=require`).
The pooled one (host contains `-pooler`) works.

## 3. Create the tables (and copy local data)

The app does not create tables on Postgres, which keeps cold starts fast. Do it once from your machine:

```powershell
$env:DATABASE_URL="postgresql://..."          # macOS/Linux: export DATABASE_URL=postgresql://...
python db.py                                    # create or upgrade the schema; safe to repeat
python migrate_to_postgres.py                   # optional: copy subjects, notes, MCQs, cards, explanations
python migrate_to_postgres.py --with-progress   # optional: the same, plus your quiz answers and card schedule
```

Then remove `DATABASE_URL` from that terminal (or close it), so local runs use SQLite again.

- **After an update that adds columns** (e.g. `seconds`/`attempt` on `ai_usage`, `gemini_file` on `notes`),
  run `python db.py` against Postgres again *before* deploying.
- **Upgrading an existing database to accounts:** run `python db.py` before deploying the new code. It adds the
  `users` and `quota` tables and the owner columns; existing subjects and notes become the demo content.

## 4. Vercel

1. Push the repo to GitHub. On https://vercel.com click **Add New... > Project** and import it.
   Keep **Framework Preset: FastAPI** and the default build settings. Vercel serves `app` from `app.py`
   at the root, and FastAPI serves the frontend from `static/`. Python 3.12 comes from `.python-version`,
   the packages from `requirements.txt`. No `vercel.json` is needed.
2. **Settings > Functions > Function Region**: pick the region next to your database
   (the live demo uses `sin1`, Singapore, next to Neon Singapore). Every request makes several database
   round trips, so a function on another continent is slow on every page.
3. **Settings > Environment Variables** (Production):

   | Name | Value |
   |------|-------|
   | `GEMINI_API_KEY` | your Gemini API key |
   | `GEMINI_MODEL` | e.g. `gemini-3.6-flash` |
   | `GEMINI_FALLBACKS` | e.g. `gemini-3.5-flash,gemini-3.5-flash-lite` |
   | `GEMINI_LITE_MODEL` | e.g. `gemini-3.5-flash-lite` |
   | `DATABASE_URL` | the Neon connection string |
   | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `SESSION_SECRET`, `ADMIN_EMAIL` | see [Google sign-in](#1-google-sign-in) |

4. **Deploy** (Deployments > Redeploy after adding the variables). Without `DATABASE_URL` the app refuses to
   start on Vercel (its disk is read-only), and without `SESSION_SECRET` it refuses to start on Postgres.

## 5. Check it

1. Open `https://<your-project>.vercel.app/health`. It should show `{"ok": true, "db": "postgres"}`.
   `"sqlite"` means `DATABASE_URL` is missing; status 503 with `"ok": false` means the database can't be reached.
2. Open the site, **Sign in with Google** with the `ADMIN_EMAIL` account and upload a PDF.

## Limits to know

- Vercel accepts request bodies up to 4.5 MB, hence the 4 MB upload limit.
- A request runs at most 300 s. The Gemini code never starts a new try that could pass 240 s.
- First-time generation of a long PDF takes up to a minute.

## Renaming or merging demo subjects

Subjects are matched ignoring case, so "discrete mathematics" joins "Discrete Mathematics". Signed-in users rename
their own subjects on the subject page. To merge two demo subjects, use the script (it updates notes, quiz answers
and flashcards):

```
python rename_subject.py                                  # list subjects
python rename_subject.py "discrete" "Discrete Mathematics"
```
