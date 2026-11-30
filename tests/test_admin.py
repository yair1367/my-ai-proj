"""server/admin.py helpers (no real Atlas): migration and index-definition checks."""
from types import SimpleNamespace

from server import admin


class Coll:
    def __init__(self, docs=None, indexes=None):
        self.docs, self.indexes, self.updated = docs or [], indexes or [], None

    def count_documents(self, flt):
        assert flt == {"owner": {"$exists": False}}
        return sum(1 for d in self.docs if "owner" not in d)

    def update_many(self, flt, update):
        assert flt == {"owner": {"$exists": False}} and update == {"$set": {"owner": "shared"}}
        n = 0
        for d in self.docs:
            if "owner" not in d:
                d["owner"], n = "shared", n + 1
        return SimpleNamespace(modified_count=n)

    def list_search_indexes(self, name):
        return [i for i in self.indexes if i["name"] == name]

    def update_search_index(self, name, definition):
        self.updated = (name, definition)


def test_migration_tags_only_untagged_passages():
    coll = Coll([{"text": "old"}, {"text": "older"}, {"text": "mine", "owner": "user:1"}])
    assert admin.count_untagged(coll) == 2
    assert admin.tag_untagged_as_shared(coll) == 2
    assert [d["owner"] for d in coll.docs] == ["shared", "shared", "user:1"]       # user data is not touched
    assert admin.count_untagged(coll) == 0


def test_index_owner_filter_detection():
    old = [{"name": "vector_index", "latestDefinition": {"fields": [
        {"type": "vector", "path": "embedding", "numDimensions": 384, "similarity": "cosine"}]}}]
    assert admin.index_has_owner_filter(Coll(indexes=old)) is False
    new = [{"name": "vector_index", "latestDefinition": admin.INDEX_DEFINITION}]
    assert admin.index_has_owner_filter(Coll(indexes=new)) is True
    assert admin.index_has_owner_filter(Coll()) is None                             # no such index


def test_wanted_definition_matches_what_search_expects():
    fields = {f["path"]: f for f in admin.INDEX_DEFINITION["fields"]}
    assert fields["embedding"]["numDimensions"] == 384 and fields["embedding"]["similarity"] == "cosine"
    assert fields["owner"]["type"] == "filter"
