import json
import os
import sys
from datetime import datetime, timezone

import spacy
from bson import Binary, Decimal128, ObjectId
from fastapi.testclient import TestClient

backend_dir = os.path.dirname(os.path.abspath(__file__))
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)

import server
from server import app


class FakeCursor:
    def __init__(self, documents, on_limit=None):
        self.documents = list(documents)
        self.on_limit = on_limit

    def limit(self, size):
        if self.on_limit:
            self.on_limit(size)
        return FakeCursor(self.documents[:size])

    def sort(self, field, direction):
        return FakeCursor(
            sorted(self.documents, key=lambda document: document.get(field), reverse=direction < 0),
            self.on_limit,
        )

    def __iter__(self):
        return iter(self.documents)


class FakeCollection:
    def __init__(self, documents):
        self.documents = documents
        self.last_limit = None
        self.aggregate_pipelines = []

    def count_documents(self, _query):
        return len(self.documents)

    def find(self, _query):
        return FakeCursor(self.documents, lambda size: setattr(self, "last_limit", size))

    def aggregate(self, pipeline):
        self.aggregate_pipelines.append(pipeline)
        size = pipeline[0]["$sample"]["size"]
        return FakeCursor(self.documents[:size])


class FakeDatabase:
    def __init__(self, collection):
        self.collection = collection

    def __getitem__(self, _name):
        return self.collection


class FakeClient:
    def __init__(self, collection):
        self.database = FakeDatabase(collection)

    def __getitem__(self, _name):
        return self.database


def _pipeline_request(documents, stages=None):
    return {
        "documents": documents,
        "pipeline": {
            "stages": stages
            or [{"taskId": "ner", "enabled": True}, {"taskId": "sentiment_perception", "enabled": True}],
        },
    }


def test_pipeline_treats_missing_and_null_text_as_empty():
    response = TestClient(app).post(
        "/api/pipeline/run",
        json=_pipeline_request([{"_id": "missing"}, {"_id": "null", "text": None}]),
    )

    assert response.status_code == 200
    records = response.json()["output"]["records"]
    assert [record["cleanedText"] for record in records] == ["", ""]


def test_pipeline_rejects_non_string_text_with_structured_error_without_partial_results():
    response = TestClient(app, raise_server_exceptions=False).post(
        "/api/pipeline/run",
        json=_pipeline_request([
            {"_id": "valid", "text": "Valid text."},
            {"_id": "invalid", "text": {"nested": "not text"}},
        ]),
    )

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "invalid_document_text"
    assert detail["documentIndex"] == 1
    assert "nested" not in json.dumps(detail)


def test_pipeline_works_when_only_blank_spacy_pipeline_is_available(monkeypatch):
    fallback = spacy.blank("en")
    fallback.add_pipe("sentencizer")
    monkeypatch.setattr(server, "nlp", fallback)

    response = TestClient(app).post(
        "/api/pipeline/run",
        json=_pipeline_request([{"_id": "fallback", "text": "A sentence from the source document."}]),
    )

    assert response.status_code == 200
    record = response.json()["output"]["records"][0]
    assert record["summary"]["bulletsWithTraceability"][0]["text"] == "A sentence from the source document."


def test_spacy_failure_returns_actionable_error_without_partial_batch(monkeypatch):
    class FailedNlp:
        def __call__(self, _text):
            raise RuntimeError("model internals must not be sent to the client")

    monkeypatch.setattr(server, "nlp", FailedNlp())
    response = TestClient(app, raise_server_exceptions=False).post(
        "/api/pipeline/run",
        json=_pipeline_request([{"_id": "one", "text": "Source text."}]),
    )

    assert response.status_code == 503
    detail = response.json()["detail"]
    assert detail["code"] == "nlp_processing_failed"
    assert detail["documentIndex"] == 0
    assert "model internals" not in json.dumps(detail)


def test_mongo_query_serializes_nested_and_extended_bson_values(monkeypatch):
    object_id = ObjectId()
    collection = FakeCollection([{
        "_id": object_id,
        "text": "BSON serialization test.",
        "createdAt": datetime(2024, 1, 2, tzinfo=timezone.utc),
        "nested": {"objectId": ObjectId()},
        "decimal": Decimal128("12.50"),
        "binary": Binary(b"\x01\x02"),
        "language": Decimal128("1"),
        "notNumber": float("nan"),
    }])
    monkeypatch.setattr(
        server,
        "get_mongo_client",
        lambda _uri: FakeClient(collection),
    )

    response = TestClient(app).post(
        "/api/mongo/query",
        json={
            "uri": "mongodb://mocked.test",
            "database": "test",
            "collection": "items",
            "samplingMethod": "first_n",
            "textField": "text",
            "textFieldMode": "manual",
        },
    )

    assert response.status_code == 200
    document = response.json()["documents"][0]
    assert document["rawMongo"]["_id"] == str(object_id)
    assert document["rawMongo"]["nested"]["objectId"]
    assert document["rawMongo"]["decimal"]
    assert document["rawMongo"]["binary"]
    assert document["rawMongo"]["notNumber"]
    assert document["language"] == "1"
    json.dumps(document["rawMongo"])


def test_domain_model_failure_returns_actionable_structured_error(monkeypatch):
    def fail_domain_model(*_args, **_kwargs):
        raise RuntimeError("model details must not be sent to the client")

    monkeypatch.setattr(server, "classify_domain", fail_domain_model)
    response = TestClient(app, raise_server_exceptions=False).post(
        "/api/pipeline/run",
        json=_pipeline_request(
            [{"_id": "model-failure", "text": "A document for classification."}],
            [{"taskId": "domain_classification", "enabled": True}],
        ),
    )

    assert response.status_code == 503
    detail = response.json()["detail"]
    assert detail["code"] == "domain_model_unavailable"
    assert detail["message"]
    assert "model details" not in json.dumps(detail)


def test_query_supports_each_advertised_sampling_method_and_enforces_sample_cap(monkeypatch):
    collection = FakeCollection([
        {"_id": "a", "text": "First document."},
        {"_id": "b", "text": "Second document."},
        {"_id": "c", "text": "Third document."},
    ])
    monkeypatch.setattr(server, "get_mongo_client", lambda _uri: FakeClient(collection))
    client = TestClient(app)
    payload = {
        "uri": "mongodb://mocked.test",
        "database": "test",
        "collection": "items",
        "sampleSize": 2,
        "textField": "text",
        "textFieldMode": "manual",
    }

    first_n = client.post("/api/mongo/query", json={**payload, "samplingMethod": "first_n"})
    recent = client.post("/api/mongo/query", json={**payload, "samplingMethod": "recent"})
    random = client.post("/api/mongo/query", json={**payload, "samplingMethod": "random"})
    capped = client.post("/api/mongo/query", json={**payload, "sampleSize": 10_000, "samplingMethod": "first_n"})

    assert [doc["_id"] for doc in first_n.json()["documents"]] == ["a", "b"]
    assert [doc["_id"] for doc in recent.json()["documents"]] == ["c", "b"]
    assert random.status_code == 200
    assert collection.aggregate_pipelines == [[{"$sample": {"size": 2}}]]
    assert capped.status_code == 200
    assert collection.last_limit == 500


def test_query_rejects_unimplemented_stratified_sampling_explicitly(monkeypatch):
    collection = FakeCollection([{"_id": "a", "text": "A text value."}])
    monkeypatch.setattr(server, "get_mongo_client", lambda _uri: FakeClient(collection))

    response = TestClient(app).post(
        "/api/mongo/query",
        json={
            "uri": "mongodb://mocked.test",
            "database": "test",
            "collection": "items",
            "samplingMethod": "stratified",
        },
    )

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "unsupported_sampling_method"
