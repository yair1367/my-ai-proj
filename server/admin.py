"""
One-time Atlas maintenance for the upload feature (per-user ownership of passages).

    uv run python -m server.admin index              # show whether the vector index has the owner filter
    uv run python -m server.admin index --apply     # update the index (Atlas rebuilds it, ~1 minute)
    uv run python -m server.admin migrate            # dry run: how many existing passages lack an owner
    uv run python -m server.admin migrate --yes     # tag them owner="shared" (searchable by everyone)

Order: migrate, then index, then restart the app. Nothing here runs unless you run it, and nothing changes
without --apply / --yes. The index can also be edited by hand in the Atlas UI (see DEPLOY.md).
"""
import argparse
import json
import os
import sys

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


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="python -m server.admin", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    m = sub.add_parser("migrate", help="tag passages that have no owner as shared")
    m.add_argument("--yes", action="store_true", help="actually make the change (default is a dry run)")
    i = sub.add_parser("index", help="check / update the vector index definition")
    i.add_argument("--apply", action="store_true", help="actually change the index (default only reports)")
    args = parser.parse_args(argv)
    cmd_migrate(args.yes) if args.command == "migrate" else cmd_index(args.apply)


if __name__ == "__main__":
    main(sys.argv[1:])
