from copy import deepcopy
import os
import sys

from fastapi.testclient import TestClient

backend_dir = os.path.dirname(os.path.abspath(__file__))
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)

from db.schema_discovery import discover_schema
from server import app


def _field(metadata, path):
    return next(field for field in metadata if field["path"] == path)


def test_discovers_flat_fields_and_text_content():
    metadata = discover_schema([
        {
            "title": "The county council approved new housing plans after public review.",
            "views": 42,
            "published": True,
        }
    ])

    title = _field(metadata, "title")
    assert title["observedTypes"] == ["string"]
    assert title["documentsContainingField"] == 1
    assert title["isTextField"] is True
    assert title["sampleValue"].startswith("The county council")
    assert _field(metadata, "views")["observedTypes"] == ["integer"]
    assert _field(metadata, "published")["observedTypes"] == ["boolean"]


def test_discovers_nested_paths_and_does_not_classify_objects_as_text():
    metadata = discover_schema([
        {"payload": {"body": "Regional officials met today to discuss transport and housing."}},
        {"payload": {"body": "New measures were announced following a review of public services."}},
    ])

    assert _field(metadata, "payload")["observedTypes"] == ["object"]
    assert _field(metadata, "payload")["isTextField"] is False
    nested = _field(metadata, "payload.body")
    assert nested["observedTypes"] == ["string"]
    assert nested["documentsContainingField"] == 2
    assert nested["isTextField"] is True


def test_discovers_fields_across_different_document_shapes_and_missing_values():
    metadata = discover_schema([
        {"article": {"content": "The agency published a detailed report on its latest findings."}},
        {"metadata": {"source": "Daily Bulletin"}, "rating": 4},
        {"article": {"content": 12}, "rating": 3},
    ])

    assert _field(metadata, "article.content")["documentsContainingField"] == 2
    assert _field(metadata, "article.content")["observedTypes"] == ["integer", "string"]
    assert _field(metadata, "metadata.source")["documentsContainingField"] == 1
    assert _field(metadata, "rating")["documentsContainingField"] == 2


def test_discovers_nested_object_fields_in_arrays_once_per_document():
    metadata = discover_schema([
        {
            "events": [
                {"body": "Officials announced a multi-year infrastructure programme."},
                {"body": "The regional board approved its revised public transport strategy."},
                {"category": "infrastructure"},
            ]
        },
        {"events": [{"body": "Local representatives outlined plans for further consultation."}]},
    ])

    assert _field(metadata, "events")["observedTypes"] == ["array"]
    assert _field(metadata, "events")["isTextField"] is False
    assert _field(metadata, "events.body")["documentsContainingField"] == 2
    assert _field(metadata, "events.body")["isTextField"] is True
    assert _field(metadata, "events.category")["documentsContainingField"] == 1


def test_reports_mixed_types_and_safe_array_previews():
    metadata = discover_schema([
        {"value": "A useful description of the current service status.", "tags": ["north", "urgent"]},
        {"value": 7, "tags": []},
        {"value": None},
    ])

    assert _field(metadata, "value")["observedTypes"] == ["integer", "null", "string"]
    assert _field(metadata, "value")["documentsContainingField"] == 3
    assert _field(metadata, "tags")["observedTypes"] == ["array"]
    assert _field(metadata, "tags")["sampleValue"] == "Array (2 items)"
    assert _field(metadata, "tags")["isTextField"] is False


def test_empty_collection_has_no_discovered_fields():
    assert discover_schema([]) == []


def test_non_text_collection_does_not_mark_fields_as_plausible_text():
    metadata = discover_schema([
        {"code": "AB-19", "count": 8, "properties": {"enabled": True}},
        {"code": "CD-27", "count": 3, "properties": {"enabled": False}},
    ])

    assert metadata
    assert all(field["isTextField"] is False for field in metadata)


def test_text_detection_uses_content_not_only_known_field_names():
    metadata = discover_schema([
        {
            "signal_notes": (
                "Residents reported repeated water outages across several neighborhoods "
                "after maintenance work was delayed."
            )
        }
    ])

    assert _field(metadata, "signal_notes")["isTextField"] is True


class FakeCursor:
    def __init__(self, documents):
        self.documents = documents

    def limit(self, size):
        return FakeCursor(self.documents[:size])

    def __iter__(self):
        return iter(self.documents)


class FakeCollection:
    def __init__(self, documents):
        self.documents = documents

    def count_documents(self, query):
        assert query == {}
        return len(self.documents)

    def aggregate(self, pipeline):
        assert pipeline == [{"$sample": {"size": 15}}]
        return FakeCursor(self.documents[:15])

    def find(self, query):
        assert query == {}
        return FakeCursor(self.documents)


class FakeDatabase:
    def __init__(self, collections):
        self.collections = collections

    def list_collection_names(self):
        return list(self.collections)

    def __getitem__(self, name):
        return self.collections[name]


class FakeClient:
    def __init__(self, database):
        self.database = database

    def __getitem__(self, _name):
        return self.database


def test_collections_api_adds_schema_metadata_and_preserves_legacy_fields(monkeypatch):
    source_documents = [
        {"payload": {"body": "A regional report described ongoing transport changes."}},
        {"details": {"source": "Community Bulletin"}, "score": 6},
    ]
    original_documents = deepcopy(source_documents)
    collection = FakeCollection(source_documents)
    database = FakeDatabase({"updates": collection})

    import server
    monkeypatch.setattr(server, "get_mongo_client", lambda _uri: FakeClient(database))

    response = TestClient(app).post(
        "/api/mongo/collections",
        json={"uri": "mongodb://example.test", "database": "reports"},
    )

    assert response.status_code == 200
    summary = response.json()["collections"][0]
    assert summary["name"] == "updates"
    assert summary["documentCount"] == 2
    assert summary["fields"] == ["payload", "payload.body", "details", "score", "details.source"]
    assert summary["sampledDocumentCount"] == 2
    assert _field(summary["fieldMetadata"], "payload.body")["isTextField"] is True
    assert source_documents == original_documents


def test_collections_api_samples_at_most_fifteen_documents(monkeypatch):
    collection = FakeCollection([
        {"message": f"Community representatives discussed service changes in district {index}."}
        for index in range(20)
    ])
    database = FakeDatabase({"updates": collection})

    import server
    monkeypatch.setattr(server, "get_mongo_client", lambda _uri: FakeClient(database))

    response = TestClient(app).post(
        "/api/mongo/collections",
        json={"uri": "mongodb://example.test", "database": "reports"},
    )

    assert response.status_code == 200
    summary = response.json()["collections"][0]
    assert summary["documentCount"] == 20
    assert summary["sampledDocumentCount"] == 15
    assert _field(summary["fieldMetadata"], "message")["documentsContainingField"] == 15


def test_query_keeps_document_contract_without_concatenating_unrelated_fields(monkeypatch):
    source_document = {
        "_id": "sample-1",
        "headline": "A headline from one source.",
        "notes": "Independent notes from another source.",
    }
    collection = FakeCollection([source_document])
    database = FakeDatabase({"updates": collection})

    import server
    monkeypatch.setattr(server, "get_mongo_client", lambda _uri: FakeClient(database))

    response = TestClient(app).post(
        "/api/mongo/query",
        json={
            "uri": "mongodb://example.test",
            "database": "reports",
            "collection": "updates",
            "sampleSize": 10,
            "samplingMethod": "first_n",
            "searchQuery": "",
            "textField": "missing.path",
            "textFieldMode": "manual",
        },
    )

    assert response.status_code == 200
    document = response.json()["documents"][0]
    assert document["text"] == ""
    assert document["rawMongo"] == source_document
    assert {"_id", "text", "rawMongo"}.issubset(document)
