# Running and deploying the app

One service: a FastAPI backend (accounts, chat, history) that also serves the built React app.

```
browser (React)  --/api, cookie session, SSE-->  FastAPI  -->  Gemini (the server's key)
                                                    |-->  SQLite file  (users, sessions, chat history)
                                                    |-->  MongoDB Atlas (document vector search only)
```

## What lives where

| Data | Where |
|---|---|
| Accounts (argon2id password hashes), sessions, chat history | local **SQLite** file (`DATABASE_PATH`) |
| Your documents (embedded chunks) | **Atlas** `rag.chunks` (written by `mongodb_rag.py`) |
| Gemini API key | **the server's own key** (`GEMINI_API_KEY`); users are never asked for one |
| Users' database connections | SQLite, **password encrypted** with `SECRET_KEY`; the SQL audit trail is in the same file |

Because every user spends your key, there is **no public sign-up**: only accounts you create can log in (see "User accounts" below), and each user is capped at `CHAT_LIMIT_PER_HOUR` messages (default 30).

## Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `GEMINI_API_KEY` | none | **Required.** Your Gemini API key (`GOOGLE_API_KEY` also works). Without it, chat returns a clear 503 error. |
| `MONGODB_URI` | none | Atlas connection string (document search). Required for search to work. |
| `CHAT_LIMIT_PER_HOUR` | `30` | Max chat messages per user per hour (protects your Gemini quota). |
| `ADMIN_EMAIL` / `ADMIN_PASSWORD` | empty | The first account, created automatically on the first start **only while there are no users**. Password 10-200 characters. If left empty, the first start creates `admin@localhost` with a random password printed once in the server output. See "First start on a new machine". |
| `SECRET_KEY` | dev: auto-generated `secret.key` next to the SQLite file | **Set this in production** (a long random string, kept as a secret and never changed). It encrypts saved database passwords; if it changes they must be re-entered. Generate one: `python -c "import secrets; print(secrets.token_urlsafe(48))"` |
| `DB_ALLOWED_HOSTS` | empty | Comma-separated host names / IPs / CIDRs that users may connect to even though they are private (e.g. `10.20.0.0/16,db.internal`). By default only public hosts are allowed. |
| `SQL_MAX_ROWS` / `SQL_TIMEOUT_SECONDS` | `200` / `30` | Rows returned to the model per query, and the statement timeout. |
| `APPROVAL_TIMEOUT_SECONDS` | `120` | How long a write waits for the user's Approve/Reject click. |
| `MAX_CONNECTIONS_PER_USER` | `5` | Saved database connections per user. |
| `MAX_UPLOAD_MB` | `10` | Largest file a user may upload. |
| `MAX_FILES_PER_USER` / `MAX_CHUNKS_PER_USER` | `20` / `3000` | Files and stored passages per user (Atlas free tier is only 512 MB: about 4-5 KB per passage). |
| `UPLOADS_PER_HOUR` | `20` | Uploads per user per hour. |
| `MAX_PDF_PAGES` | `300` | Longest PDF accepted. |
| `UPLOAD_QUEUE_MAX` | `5` | Files waiting to be processed; more gets a "server busy" answer. |
| `DATABASE_PATH` | `data/app.db` (Docker: `/data/app.db`) | SQLite file. **Must be on a persistent volume in production.** |
| `COOKIE_SECURE` | `0` (Docker image: `1`) | Send the session cookie over HTTPS only. Keep `1` in production. |
| `HISTORY_TURNS` | `10` | Past exchanges reloaded into the model's context. |
| `SESSION_DAYS` | `7` | Login lifetime. |
| `RETRIEVAL_K` / `MIN_SCORE` | `5` / `0.5` | Passages per search / minimum Atlas cosine score. |
| `ALLOWED_ORIGINS` | empty | Extra allowed browser origins (only for local front-end dev). |

## Run locally

Ingest documents once (separate from the app): `uv run python mongodb_rag.py`, with `MONGODB_URI` set and an Active Atlas Vector Search index named `vector_index` (384 dims, cosine).

**Option A - one process (production-like):**
```powershell
cd frontend; npm ci; npm run build; cd ..
uv run uvicorn server.asgi:app --port 8000
```
The very first start creates your first account automatically (see "First start on a new machine" below). Open http://localhost:8000 and sign in. Make sure `GEMINI_API_KEY` and `MONGODB_URI` are set in the terminal that starts the server (or in a `.env` file). **Settings** only lets users pick the model id; nobody enters an API key.

**Option B - front-end development with hot reload:**
```powershell
$env:ALLOWED_ORIGINS = "http://localhost:5173"
uv run uvicorn server.asgi:app --port 8000 --reload     # terminal 1
cd frontend; npm run dev                                 # terminal 2 -> http://localhost:5173
```

Tests: `uv run pytest`.

## Docker

```powershell
docker build -t document-chat .
docker run -p 8000:8000 -v chatdata:/data -e GEMINI_API_KEY="..." -e MONGODB_URI="..." -e COOKIE_SECURE=0 document-chat
```
`COOKIE_SECURE=0` is only for trying it on plain `http://localhost`; the image defaults to `1` (HTTPS). The image bakes in the embedding model (ONNX Runtime, no PyTorch) under `/opt/fastembed` (`FASTEMBED_CACHE_DIR`). Outside Docker the model (~90 MB) is downloaded once on first use into `.fastembed_cache/` next to the project.
> This Dockerfile has not been built in the environment where it was written (no Docker there). Do a first local build before relying on it.

## Deploy (Render / Railway / Fly.io)

All three build the `Dockerfile` as-is. In every case:

1. **Environment variables (set as secrets):** `GEMINI_API_KEY`, `MONGODB_URI`, `SECRET_KEY`. Leave `COOKIE_SECURE=1` and `DATABASE_PATH=/data/app.db`.
2. **Persistent disk/volume mounted at `/data`** (otherwise users and history vanish on every redeploy).
3. **Run exactly one instance** - SQLite is a single-writer file.
4. **Memory: about 1 GB RAM is a safe starting point** (estimate, not yet measured on a host; the ONNX embedding model is small, but tiny 512 MB instances may still be tight).
5. **Atlas Network Access:** allow the host's outbound IPs (Render and Fly can provide static outbound IPs; the quick-and-less-safe option is `0.0.0.0/0` with a strong database password).
6. Health check path: `/api/health`.

- **Render:** New Web Service -> your repo -> Runtime *Docker* -> add a *Disk* with mount path `/data` -> set env vars -> instance type with ~1 GB or more.
- **Railway:** see the steps below.
- **Fly.io:** `fly launch` (use the Dockerfile) -> `fly volumes create data --size 1` -> mount it at `/data` in `fly.toml` -> `fly secrets set GEMINI_API_KEY=... MONGODB_URI=... SECRET_KEY=...` -> keep one machine.

### Railway, step by step

`railway.toml` in the repo already sets the Dockerfile build and the `/api/health` check. The image has not been built locally, so the first
Railway build is its first real test: read the build log if it fails.

1. railway.com -> **New project -> Deploy from GitHub repo** -> pick this repo (authorize the Railway GitHub app for it).
2. Service **Variables**:
   - `GEMINI_API_KEY`, `MONGODB_URI`, `SECRET_KEY` (a long random string; keep it forever, it encrypts saved database passwords)
   - `ADMIN_EMAIL`, `ADMIN_PASSWORD` (10-200 characters; used only while there are no users; delete `ADMIN_PASSWORD` after the first login)
   - `RAILWAY_RUN_UID=0` (Railway mounts volumes as root, so the app must run as root to write the SQLite file)
   - leave `COOKIE_SECURE`, `DATABASE_PATH` and `FASTEMBED_CACHE_DIR` as the image sets them
3. **Volume:** add one, mount path `/data`.
4. **Networking -> Generate domain** (HTTPS). Keep a single replica.
5. **Atlas -> Network Access:** Railway's outbound IP is not fixed. Allow `0.0.0.0/0` (use a strong database user password) or use Railway's static outbound IP and allow only that.
6. Open the domain, sign in with `ADMIN_EMAIL` / `ADMIN_PASSWORD`, ask a document question, upload a small file and ask about it.
7. Create more users from the Railway service shell (same volume): `python -m server.admin create-user person@example.com`.

## The database (SQL) tool

Users click **Databases** to add a PostgreSQL or Amazon Redshift connection. The assistant can then list the
connections, inspect the schema and run SQL.

How it is kept safe (details in `server/sqlguard.py`, `server/hostguard.py`, `server/dbtools.py`):
- **Reads run automatically; anything that changes data or structure waits for the user** to click *Approve and run* on
  the exact SQL. Rejecting, ignoring (timeout) or leaving the chat means it never runs.
- Exactly **one statement per call**, checked by two independent parsers. Transaction control, `SET`, `COPY`, `UNLOAD`,
  `DO`, `ALTER SYSTEM`, `CREATE EXTENSION` and file/other-server functions (`dblink`, `pg_read_file`, ...) are always blocked.
- Reads run in a **READ ONLY transaction** with a statement timeout and a row cap, on a connection that is closed afterwards.
- **Network rules:** users cannot point the server at `localhost`, private ranges, or cloud metadata addresses. The host is resolved
  and checked on every connection and the connection goes to the checked IP. Allow internal hosts explicitly with `DB_ALLOWED_HOSTS`.
- Passwords are encrypted at rest, never returned by any API, never shown to the model, and scrubbed from error messages.
- Every statement is recorded in the `sql_audit` table (who, connection, SQL, read/write/blocked, outcome).

**Advise users to connect with a dedicated read-only database user.** It is the strongest guard: whatever the model or a
prompt injection tries, that user cannot change anything. Query results are sent to the AI model (Google Gemini), so only connect
data you are allowed to share with it. Database contents can contain text aimed at the model; this is why writes always need a click.

Not covered by automated tests here: a real PostgreSQL/Redshift server (the driver is faked in tests). Try it once with a
read-only role on a real database before relying on it. Redshift notes: it uses the PostgreSQL protocol (default port 5439).

## First start on a new machine

Nothing to do by hand. When the server starts and the `users` table is empty (a new machine, or a brand-new volume on a host), it
creates the first account for you:

| What you set | What happens on that first start |
|---|---|
| `ADMIN_EMAIL` and `ADMIN_PASSWORD` | That account is created. The password is never printed. |
| Only `ADMIN_EMAIL` | That email gets a random password, printed once in the server output. |
| Only `ADMIN_PASSWORD` | `admin@localhost` gets that password. |
| Neither | `admin@localhost` gets a random password, printed once in the server output (look for the "FIRST START" box). |

It happens **only while there are no users**, so restarts and redeploys never create, change or reset an account. (If you ever delete
every user, the next start creates the first account again.) Nothing about the account is special: it is a normal user, and you add the
others with the commands below. Change a generated password later with
`uv run python -m server.admin reset-password admin@localhost`.

**Bringing the other settings along.** All settings are ordinary environment variables, and the app reads a `.env` file in the project
folder. `.env.example` lists every variable with comments:

```powershell
copy .env.example .env
```

Fill in `GEMINI_API_KEY`, `MONGODB_URI`, `SECRET_KEY` and, optionally, `ADMIN_EMAIL` / `ADMIN_PASSWORD`. `.env` is git-ignored and is never
committed, so on a new machine you copy your real `.env` over yourself (from a password manager, for example) and run
`.\start-server.ps1`. On a host such as Railway or Render, set the same names as the service's variables; the platform stores them as
secrets, so nothing is copied by hand. Keep `SECRET_KEY` the same on every machine that shares a database file, or saved database
passwords cannot be decrypted. Values that are already set in the environment win over `.env`.

> The first account is created from the server's own database file, so a new machine gets a **new, separate user list**: accounts,
> chat history and saved connections in `data/app.db` on one machine do not appear on another.

## User accounts (created only by you)

Users live in the `users` table of the project's SQLite file (`DATABASE_PATH`, default `data/app.db` relative to where you start the
server). The app has no sign-up page or endpoint, so someone can sign in only if you add them. Run these from the project folder
(on a host, run them in the same container/volume as the app, with the same `DATABASE_PATH`):

```powershell
uv run python -m server.admin create-user person@example.com
```
```powershell
uv run python -m server.admin list-users
```
```powershell
uv run python -m server.admin reset-password person@example.com
```
```powershell
uv run python -m server.admin delete-user person@example.com --yes
```

`create-user` and `reset-password` ask for the password with hidden typing (10 to 200 characters) and store only an argon2id hash.
`reset-password` also signs the user out everywhere. `delete-user` removes their chat history, saved database connections, file
records and audit trail from SQLite, and their uploaded passages from Atlas when `MONGODB_URI` is set; without `--yes` it only
shows what it would delete.

**Table layout** (`users`): `id` (integer, automatic), `email` (text, unique, must be lower-case), `password_hash` (argon2id hash, never
the password), `created_at` (seconds since 1970). If you prefer to insert a row yourself, get a valid hash first and paste it in:

```powershell
uv run python -m server.admin hash-password
```
```sql
INSERT INTO users (email, password_hash, created_at)
VALUES ('person@example.com', '<the hash printed above>', strftime('%s', 'now'));
```

An email with a capital letter is rejected by the table on purpose (the login lower-cases what is typed, so it could never match).

## File uploads (user documents in the vector database)

Users click **Files**, choose a PDF / TXT / MD / CSV file (up to 10 MB), and watch it go *Waiting -> Processing -> Ready*.
The server extracts the text in memory (nothing is written to disk), then runs `chunking`, `embed` and `store` from
`mongodb_rag.py` and saves the passages in Atlas with `owner = "user:<id>"` and the file's id. **A user's uploads can only be
searched by that user; the documents you ingest yourself are "shared" and searchable by everyone.** Deleting a file removes
its passages. One file is processed at a time (embedding is CPU heavy); files still waiting when the server restarts are marked
failed and must be uploaded again.

### One-time Atlas setup (required before uploads are searchable)

Per-user search needs `owner` declared as a filter field in the vector index, and your existing passages tagged as shared:

1. **Tag the existing passages** (they have no owner yet). First a dry run, then for real:
   ```powershell
   uv run python -m server.admin migrate
   uv run python -m server.admin migrate --yes
   ```
2. **Add the filter field to the index.** Either let the script try, or edit it by hand in the Atlas UI
   (*Atlas Search -> `vector_index` -> Edit -> JSON editor*):
   ```powershell
   uv run python -m server.admin index --apply
   ```
   ```json
   {
     "fields": [
       { "type": "vector", "path": "embedding", "numDimensions": 384, "similarity": "cosine" },
       { "type": "filter", "path": "owner" }
     ]
   }
   ```
   Wait until the index shows **Active** (about a minute), then restart the app.
3. **Adding shared documents later:** `uv run python mongodb_rag.py path/to/file.pdf` (accepts one or more file paths; tags them
   `shared` and replaces an earlier ingest of the same file).

Until step 1 and 2 are done, the command-line chat keeps working (it searches without a filter), but the web app's document
search will report an error because it filters by owner.

Safety notes: files are validated by type and content (not just the name), size-capped while being received, limited per user and
per hour, and parsed with page and text limits. Text inside uploaded documents is treated as data, never as instructions to the model.

## Known limits of this version

- No self-service sign-up, email verification or password reset: the administrator creates accounts and resets passwords.
- Everyone searches the same document set; only chat history is per user.
- Login throttling is in memory (per process, resets on restart).
- Backups: copy the SQLite file (`/data/app.db`) regularly, or add a volume snapshot schedule on your host.
- Chat history is exported on demand as markdown (**Download history (.md)** button or `GET /api/history.md`).
