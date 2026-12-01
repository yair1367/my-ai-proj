"""
Administrator commands. Accounts exist only because you create them here (there is no public sign-up).

  Users (stored in the SQLite file, table "users"; DATABASE_PATH, default data/app.db):
    uv run python -m server.admin create-user person@example.com   # asks for a password (typing is hidden)
    uv run python -m server.admin list-users
    uv run python -m server.admin reset-password person@example.com
    uv run python -m server.admin delete-user person@example.com --yes
    uv run python -m server.admin hash-password                    # prints a hash for a manual SQL INSERT

  Atlas, one-time setup for the upload feature (per-user ownership of passages):
    uv run python -m server.admin index              # show whether the vector index has the owner filter
    uv run python -m server.admin index --apply     # update the index (Atlas rebuilds it, ~1 minute)
    uv run python -m server.admin migrate            # dry run: how many existing passages lack an owner
    uv run python -m server.admin migrate --yes     # tag them owner="shared" (searchable by everyone)

Atlas order: migrate, then index, then restart the app. Nothing changes without --apply / --yes.
"""
import argparse
import getpass
import json
import os
import re
import sys
from datetime import datetime

from dotenv import load_dotenv

from config import COLL_NAME, DB_NAME, INDEX_NAME

SHARED_OWNER = "shared"
INDEX_DEFINITION = {
    "fields": [
        {"type": "vector", "path": "embedding", "numDimensions": 384, "similarity": "cosine"},
        {"type": "filter", "path": "owner"},
    ]
}


def count_untagged(coll) -> int:
    return coll.count_documents({"owner": {"$exists": False}})


def tag_untagged_as_shared(coll) -> int:
    return coll.update_many({"owner": {"$exists": False}}, {"$set": {"owner": SHARED_OWNER}}).modified_count


def index_has_owner_filter(coll) -> bool | None:
    """True/False if the index exists and does/doesn't declare `owner` as a filter; None if there is no such index."""
    found = list(coll.list_search_indexes(INDEX_NAME))
    if not found:
        return None
    fields = (found[0].get("latestDefinition") or found[0].get("definition") or {}).get("fields", [])
    return any(f.get("type") == "filter" and f.get("path") == "owner" for f in fields)


def _collection():
    load_dotenv()
    uri = os.environ.get("MONGODB_URI")
    if not uri:
        raise SystemExit("MONGODB_URI is not set.")
    from pymongo import MongoClient
    client = MongoClient(uri, serverSelectionTimeoutMS=8000)
    client.admin.command("ping")
    return client[DB_NAME][COLL_NAME]


def cmd_migrate(yes: bool) -> None:
    coll = _collection()
    n = count_untagged(coll)
    print(f"{n} passage(s) in {DB_NAME}.{COLL_NAME} have no owner.")
    if n == 0:
        print("Nothing to do.")
    elif not yes:
        print('Dry run. Run again with --yes to tag them owner="shared" (every user can then search them).')
    else:
        print(f"Tagged {tag_untagged_as_shared(coll)} passage(s) as shared.")


def cmd_index(apply: bool) -> None:
    coll = _collection()
    state = index_has_owner_filter(coll)
    print("Wanted index definition:\n" + json.dumps(INDEX_DEFINITION, indent=2))
    if state is True:
        print(f'\nThe index "{INDEX_NAME}" already has the owner filter. Nothing to do.')
        return
    print(f'\nThe index "{INDEX_NAME}" ' + ("does not exist." if state is None else "has no owner filter yet."))
    if not apply:
        print("Run again with --apply, or edit the index by hand: Atlas -> your cluster -> Atlas Search -> "
              f'"{INDEX_NAME}" -> Edit -> JSON editor -> paste the definition above -> Save.')
        return
    try:
        if state is None:
            from pymongo.operations import SearchIndexModel
            coll.create_search_index(SearchIndexModel(name=INDEX_NAME, type="vectorSearch", definition=INDEX_DEFINITION))
        else:
            coll.update_search_index(INDEX_NAME, INDEX_DEFINITION)
        print("Index update requested. Atlas rebuilds it in about a minute; wait until it shows Active.")
    except Exception as e:
        print(f"Could not change the index with this database user ({e.__class__.__name__}). "
              "Edit it in the Atlas UI as described above.")


# ---------- users ----------
MIN_PASSWORD_CHARS, MAX_PASSWORD_CHARS = 10, 200      # the login form accepts at most 200 characters
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def normalize_email(raw: str) -> str:
    """Emails are stored lower-case: the login lower-cases what is typed, so a stored capital would never match."""
    email = (raw or "").strip().lower()
    if not _EMAIL.match(email) or len(email) > 320:
        raise SystemExit(f"{raw!r} is not a valid email address.")
    return email


def check_password(password: str) -> str:
    if len(password) < MIN_PASSWORD_CHARS:
        raise SystemExit(f"The password must be at least {MIN_PASSWORD_CHARS} characters.")
    if len(password) > MAX_PASSWORD_CHARS:
        raise SystemExit(f"The password must be at most {MAX_PASSWORD_CHARS} characters.")
    return password


def ask_password(prompt: str = "Password") -> str:
    """Hidden prompt, asked twice. (Never taken from the command line, where it would land in shell history.)"""
    first = getpass.getpass(f"{prompt} (at least {MIN_PASSWORD_CHARS} characters, typing is hidden): ")
    check_password(first)
    if getpass.getpass("Repeat the password: ") != first:
        raise SystemExit("The two passwords differ. Nothing was changed.")
    return first


def _open_store():
    from server.settings import load_settings
    from server.store import Store
    load_dotenv()
    path = load_settings().database_path
    return Store(path), os.path.abspath(path)        # Store() creates the file and the tables if they are missing


def cmd_create_user(email_arg: str) -> None:
    from server.auth import hash_password
    from server.store import EmailTaken
    email = normalize_email(email_arg)
    store, path = _open_store()
    if store.get_user_by_email(email):
        raise SystemExit(f"A user with the email {email} already exists. Use reset-password to change the password.")
    password = ask_password()
    try:
        user_id = store.create_user(email, hash_password(password))
    except EmailTaken:
        raise SystemExit(f"A user with the email {email} already exists.")
    print(f"Created user {email} (id {user_id}) in {path}.")


def cmd_list_users() -> None:
    store, path = _open_store()
    rows = store.list_users()
    print(f"{len(rows)} user(s) in {path}")
    for r in rows:
        print(f"  {r['id']:>3}  {r['email']:<40} created {datetime.fromtimestamp(r['created_at']):%Y-%m-%d %H:%M}")


def cmd_reset_password(email_arg: str) -> None:
    from server.auth import hash_password
    email = normalize_email(email_arg)
    store, _ = _open_store()
    if not store.get_user_by_email(email):
        raise SystemExit(f"No user with the email {email}.")
    store.set_password(email, hash_password(ask_password("New password")))
    print(f"Password changed for {email}. Their current logins were signed out.")


def cmd_delete_user(email_arg: str, yes: bool) -> None:
    email = normalize_email(email_arg)
    store, _ = _open_store()
    user = store.get_user_by_email(email)
    if not user:
        raise SystemExit(f"No user with the email {email}.")
    uploads = store.count_uploads(user["id"])
    print(f"This deletes {email} and everything of theirs in the SQLite file: chat history, saved database "
          f"connections, {uploads} uploaded file record(s) and the audit trail.")
    if not yes:
        raise SystemExit("Dry run. Run again with --yes to delete.")
    store.delete_user(email)
    print(f"Deleted {email}.")
    owner = f"user:{user['id']}"
    if uploads and os.environ.get("MONGODB_URI"):
        removed = _collection().delete_many({"owner": owner}).deleted_count
        print(f"Removed {removed} uploaded passage(s) ({owner}) from Atlas.")
    elif uploads:
        print(f'MONGODB_URI is not set, so their uploaded passages stay in Atlas. Remove them later with owner "{owner}".')


def cmd_hash_password() -> None:
    from server.auth import hash_password
    print("\nPaste this into the password_hash column (email must be lower-case):\n")
    print(hash_password(ask_password()))
    print("\nINSERT INTO users (email, password_hash, created_at)\n"
          "VALUES ('person@example.com', '<the hash above>', strftime('%s', 'now'));")


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="python -m server.admin", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("create-user", help="create an account").add_argument("email")
    sub.add_parser("list-users", help="list accounts")
    sub.add_parser("reset-password", help="change a user's password").add_argument("email")
    d = sub.add_parser("delete-user", help="delete an account and its data")
    d.add_argument("email")
    d.add_argument("--yes", action="store_true", help="actually delete (default is a dry run)")
    sub.add_parser("hash-password", help="print a password hash for a manual SQL INSERT")
    m = sub.add_parser("migrate", help="tag passages that have no owner as shared")
    m.add_argument("--yes", action="store_true", help="actually make the change (default is a dry run)")
    i = sub.add_parser("index", help="check / update the vector index definition")
    i.add_argument("--apply", action="store_true", help="actually change the index (default only reports)")
    args = parser.parse_args(argv)
    {
        "create-user": lambda: cmd_create_user(args.email),
        "list-users": cmd_list_users,
        "reset-password": lambda: cmd_reset_password(args.email),
        "delete-user": lambda: cmd_delete_user(args.email, args.yes),
        "hash-password": cmd_hash_password,
        "migrate": lambda: cmd_migrate(args.yes),
        "index": lambda: cmd_index(args.apply),
    }[args.command]()


if __name__ == "__main__":
    main(sys.argv[1:])
