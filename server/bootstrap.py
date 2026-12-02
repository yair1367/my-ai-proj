"""
First start on a new machine: create the initial account when (and only when) there are no users yet.

  * ADMIN_EMAIL / ADMIN_PASSWORD set (environment or .env)  -> that account is created; the password is never printed.
  * not set                                                  -> `admin@localhost` with a random password, printed ONCE
                                                                 in the server output so a fresh machine is never locked
                                                                 out and never has a guessable default.

Once any user exists this does nothing, so restarts and redeploys never create, change or reset an account.
It runs from server/asgi.py (the production entry point), not from create_app(), so tests and tools that build an
app on an empty database are not affected.
"""
import secrets
import sys

from .auth import hash_password
from .store import EmailTaken, Store

DEFAULT_ADMIN_EMAIL = "admin@localhost"
MIN_PASSWORD_CHARS, MAX_PASSWORD_CHARS = 10, 200          # same rules as `server.admin create-user`


def _say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)             # server logs (uvicorn) go to stderr as well


def _valid_email(email: str) -> bool:
    return email.count("@") == 1 and not any(c.isspace() for c in email) and 3 <= len(email) <= 320 \
        and not email.startswith("@") and not email.endswith("@")


def ensure_initial_admin(store: Store, settings, say=_say) -> str | None:
    """Create the first account if the users table is empty. Returns its email, or None if nothing was created."""
    if store.count_users() > 0:
        return None

    email = (settings.admin_email or DEFAULT_ADMIN_EMAIL).strip().lower()
    if not _valid_email(email):
        say(f"[first start] ADMIN_EMAIL {settings.admin_email!r} is not a valid email address, so no account was created. "
            "Fix it, or run: python -m server.admin create-user you@example.com")
        return None

    password, generated = settings.admin_password, False
    if password is None:
        password, generated = secrets.token_urlsafe(16), True
    elif not (MIN_PASSWORD_CHARS <= len(password) <= MAX_PASSWORD_CHARS):
        say(f"[first start] ADMIN_PASSWORD must be {MIN_PASSWORD_CHARS}-{MAX_PASSWORD_CHARS} characters, so no account "
            "was created. Fix it, or run: python -m server.admin create-user you@example.com")
        return None

    try:
        store.create_user(email, hash_password(password))
    except EmailTaken:                                    # another worker created it a moment ago
        return None

    if generated:
        say("\n" + "=" * 64 +
            "\n FIRST START: created the initial account (there were no users)\n"
            f"   email:    {email}\n"
            f"   password: {password}\n"
            " This password is shown only this once. Sign in and note it down; change it later with\n"
            f"   python -m server.admin reset-password {email}\n"
            " (Or set ADMIN_EMAIL and ADMIN_PASSWORD in .env before the first start to choose your own.)\n"
            + "=" * 64 + "\n")
    else:
        say(f"[first start] Created the initial account {email} from ADMIN_EMAIL / ADMIN_PASSWORD.")
    return email
