import os
import re
import sys
from copy import deepcopy

from fastapi.testclient import TestClient

backend_dir = os.path.dirname(os.path.abspath(__file__))
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)

from db.text_extraction import extract_text_field
from server import app


class FakeCursor:
    def __init__(self, documents):
        self.documents = list(documents)

    def limit(self, size):
        return FakeCursor(self.documents[:size])

    def sort(self, field, direction):
        return FakeCursor(sorted(
            self.documents,
            key=lambda document: document.get(field),
            reverse=direction < 0,
        ))

    def __iter__(self):
        return iter(self.documents)


class FakeCollection:
    def __init__(self, documents):
        self.documents = documents
        self.find_queries = []
        self.aggregate_pipelines = []

    def count_documents(self, query):
        assert query == {}
        return len(self.documents)

    def find(self, query):
        self.find_queries.append(deepcopy(query))
        documents = self.documents
        if query:
            path, condition = next(iter(query.items()))
            pattern = re.compile(condition["$regex"], re.IGNORECASE)
            documents = [
                document
                for document in documents
                if pattern.search(extract_text_field(document, path))
            ]
        return FakeCursor(documents)

    def aggregate(self, pipeline):
        self.aggregate_pipelines.append(deepcopy(pipeline))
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


def _query(monkeypatch, documents, **payload):
    import server

    collection = FakeCollection(documents)
    monkeypatch.setattr(
        server,
        "get_mongo_client",
        lambda _uri: FakeClient(collection),
    )
    request = {
        "uri": "mongodb://mocked.test",
        "database": "sample",
        "collection": "items",
        "sampleSize": 25,
        "samplingMethod": "first_n",
        "searchQuery": "",
        "textField": "",
        "textFieldMode": "manual",
    }
    request.update(payload)
    response = TestClient(app).post("/api/mongo/query", json=request)
    return response, collection


def test_extracts_selected_flat_text_field():
    assert extract_text_field(
        {"narrative": "  A selected flat text value.  "},
        "narrative",
    ) == "A selected flat text value."


def test_extracts_selected_nested_text_field():
    assert extract_text_field(
        {"payload": {"body": "Nested report text."}},
        "payload.body",
    ) == "Nested report text."


def test_extracts_array_nested_strings_in_order_without_stringifying_objects():
    document = {
        "article": [
            {"content": "First passage."},
            {"content": None},
            {"content": "Second passage."},
            {"content": {"value": "Do not stringify this object."}},
            {},
        ]
    }

    assert extract_text_field(document, "article.content") == "First passage.\nSecond passage."


def test_missing_selected_field_does_not_fall_back_to_other_text(monkeypatch):
    response, _ = _query(
        monkeypatch,
        [{"_id": "missing", "headline": "Unrelated headline."}],
        textField="payload.body",
    )

    assert response.status_code == 200
    document = response.json()["documents"][0]
    assert document["text"] == ""


def test_selected_flat_field_reaches_normalized_document(monkeypatch):
    response, _ = _query(
        monkeypatch,
        [{"_id": "flat-1", "narrative": "Selected flat-field content."}],
        textField="narrative",
    )

    assert response.status_code == 200
    assert response.json()["documents"][0]["text"] == "Selected flat-field content."


def test_null_empty_non_string_and_object_values_produce_empty_text():
    documents = [
        {"_id": "null", "chosen": None},
        {"_id": "empty", "chosen": "   "},
        {"_id": "number", "chosen": 42},
        {"_id": "object", "chosen": {"nested": "Not selected text."}},
    ]

    for document in documents:
        assert extract_text_field(document, "chosen") == ""


def test_selected_text_field_flows_into_normalized_document_and_preserves_raw_mongo(monkeypatch):
    source_document = {
        "_id": "nested-1",
        "article": {"content": "Selected article text reaches the NLP input."},
        "other": "Unselected field stays separate.",
    }
    original_document = deepcopy(source_document)
    response, _ = _query(
        monkeypatch,
        [source_document],
        textField="article.content",
    )

    assert response.status_code == 200
    document = response.json()["documents"][0]
    assert document["text"] == "Selected article text reaches the NLP input."
    assert document["rawMongo"] == original_document
    assert document["metadata"]["textField"] == "article.content"
    assert document["metadata"]["textFieldMode"] == "manual"
    assert source_document == original_document
    assert {"_id", "text", "rawMongo"}.issubset(document)


def test_selected_nested_array_field_is_normalized_in_order(monkeypatch):
    response, _ = _query(
        monkeypatch,
        [{
            "_id": "array-1",
            "events": [
                {"summary": "First selected event."},
                {"summary": "Second selected event."},
            ],
        }],
        textField="events.summary",
    )

    assert response.status_code == 200
    assert response.json()["documents"][0]["text"] == "First selected event.\nSecond selected event."


def test_keyword_filter_uses_only_the_selected_nested_field(monkeypatch):
    documents = [
        {
            "_id": "selected-match",
            "article": {"content": "Dispatch teams reported a road closure."},
            "notes": "No additional details.",
        },
        {
            "_id": "other-field-match",
            "article": {"content": "The road remains open."},
            "notes": "Dispatch teams are reviewing the situation.",
        },
    ]
    response, collection = _query(
        monkeypatch,
        documents,
        textField="article.content",
        searchQuery="dispatch",
    )

    assert response.status_code == 200
    assert collection.find_queries == [
        {"article.content": {"$regex": "dispatch", "$options": "i"}}
    ]
    assert [doc["_id"] for doc in response.json()["documents"]] == ["selected-match"]


def test_missing_selected_field_across_mixed_document_shapes_is_empty(monkeypatch):
    documents = [
        {"_id": "present", "payload": {"body": "Selected nested content."}},
        {"_id": "missing", "headline": "Must not become text."},
        {"_id": "null", "payload": None},
    ]
    response, _ = _query(
        monkeypatch,
        documents,
        textField="payload.body",
    )

    assert response.status_code == 200
    assert [doc["text"] for doc in response.json()["documents"]] == [
        "Selected nested content.",
        "",
        "",
    ]


def test_automatic_detection_and_manual_selection_choose_their_requested_fields(monkeypatch):
    document = {
        "_id": "choice",
        "headline": "A sufficiently long headline about local transport changes.",
        "payload": {"body": "A separate nested passage about regional planning."},
    }
    automatic, collection = _query(
        monkeypatch,
        [document],
        textField="",
        textFieldMode="auto",
    )
    manual, _ = _query(
        monkeypatch,
        [document],
        textField="payload.body",
        textFieldMode="manual",
    )

    assert automatic.status_code == 200
    assert automatic.json()["documents"][0]["text"] == document["headline"]
    assert automatic.json()["documents"][0]["metadata"]["textField"] == "headline"
    assert automatic.json()["documents"][0]["metadata"]["textFieldMode"] == "auto"
    assert collection.aggregate_pipelines[0] == [{"$sample": {"size": 15}}]
    assert manual.status_code == 200
    assert manual.json()["documents"][0]["text"] == document["payload"]["body"]


def test_end_to_end_query_text_is_the_value_received_by_nlp_pipeline(monkeypatch):
    source_document = {
        "_id": "end-to-end",
        "metadata": {"description": "A selected field passed from MongoDB to NLP."},
        "other": "This unrelated field must not be joined.",
    }
    original_document = deepcopy(source_document)
    query_response, _ = _query(
        monkeypatch,
        [source_document],
        textField="metadata.description",
    )
    normalized_document = query_response.json()["documents"][0]

    pipeline_response = TestClient(app).post(
        "/api/pipeline/run",
        json={
            "documents": [normalized_document],
            "pipeline": {"stages": [{"taskId": "ner", "enabled": True}]},
        },
    )

    assert pipeline_response.status_code == 200
    pipeline_document = pipeline_response.json()["output"]["records"][0]["originalDoc"]
    assert pipeline_document["text"] == "A selected field passed from MongoDB to NLP."
    assert pipeline_document["rawMongo"] == original_document
    assert source_document == original_document
