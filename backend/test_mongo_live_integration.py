"""Read-only live integration checks for an explicitly authorized test database."""

import os
import re
import sys
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient

backend_dir = os.path.dirname(os.path.abspath(__file__))
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)

from db.text_extraction import extract_text_field
from server import app, sia


def _authorized_scope():
    if os.environ.get("MONGO_TEST_AUTHORIZED") != "1":
        pytest.skip("Live MongoDB tests require explicit MONGO_TEST_AUTHORIZED=1.")
    uri = os.environ.get("MONGODB_URL")
    database = os.environ.get("MONGO_TEST_DATABASE")
    if not uri or not database:
        pytest.skip("Set MONGODB_URL and MONGO_TEST_DATABASE for live MongoDB tests.")
    return uri, database


def _post(client, path, payload, expected_status=200):
    response = client.post(path, json=payload)
    assert response.status_code == expected_status, (
        f"{path} returned HTTP {response.status_code}; response body omitted."
    )
    return response.json()


def _query_payload(uri, database, collection, **overrides):
    payload = {
        "uri": uri,
        "database": database,
        "collection": collection,
        "sampleSize": 5,
        "samplingMethod": "first_n",
        "searchQuery": "",
        "textField": "",
        "textFieldMode": "auto",
    }
    payload.update(overrides)
    return payload


def _category_flags(collections):
    found = {
        "flat_text": False,
        "nested_text": False,
        "message_style": False,
        "array_of_objects": False,
        "heterogeneous_schema": False,
        "no_plausible_text": False,
        "empty_collection": False,
        "database_has_no_collections": not bool(collections),
    }
    message_field = re.compile(r"(message|chat|channel|sender|telegram)", re.IGNORECASE)

    for collection in collections:
        fields = collection.get("fieldMetadata", [])
        sampled_count = collection.get("sampledDocumentCount", 0)
        if collection.get("documentCount", 0) == 0:
            found["empty_collection"] = True
        if fields and not any(field.get("isTextField") for field in fields):
            found["no_plausible_text"] = True
        if sampled_count and any(
            field.get("documentsContainingField", sampled_count) < sampled_count
            for field in fields
        ):
            found["heterogeneous_schema"] = True

        by_path = {field["path"]: field for field in fields}
        for field in fields:
            path = field["path"]
            if not field.get("isTextField"):
                continue
            if "." in path:
                found["nested_text"] = True
                parent_path = path.rsplit(".", 1)[0]
                parent = by_path.get(parent_path, {})
                if "array" in parent.get("observedTypes", []):
                    found["array_of_objects"] = True
            else:
                found["flat_text"] = True
            if message_field.search(path):
                found["message_style"] = True

    return found


def test_authorized_test_database_read_only_workflow():
    uri, database = _authorized_scope()
    scheme = urlsplit(uri).scheme
    endpoint_type = (
        "atlas"
        if scheme == "mongodb+srv"
        else "local"
        if scheme == "mongodb" and urlsplit(uri).hostname in {"localhost", "127.0.0.1", "::1"}
        else "mongodb"
    )

    with TestClient(app) as client:
        collection_response = _post(
            client,
            "/api/mongo/collections",
            {"uri": uri, "database": database},
        )
        collections = collection_response.get("collections", [])
        assert isinstance(collections, list)
        categories = _category_flags(collections)

        populated = [item for item in collections if item.get("documentCount", 0) > 0]
        text_collections = [
            (item, next((field for field in item.get("fieldMetadata", []) if field.get("isTextField")), None))
            for item in populated
        ]
        text_collections = [(item, field) for item, field in text_collections if field]

        if populated:
            collection = populated[0]
            name = collection["name"]
            empty_result = _post(
                client,
                "/api/mongo/query",
                _query_payload(uri, database, name, sampleSize=10_000),
            )
            assert len(empty_result["documents"]) <= 500

        tested_text_flow = False
        query_modes = {"first_n": 0, "random": 0, "recent": 0}
        pipeline_checked = False

        if text_collections:
            collection, candidate = text_collections[0]
            collection_name = collection["name"]
            field_path = candidate["path"]
            manual_result = _post(
                client,
                "/api/mongo/query",
                _query_payload(
                    uri,
                    database,
                    collection_name,
                    textField=field_path,
                    textFieldMode="manual",
                    samplingMethod="first_n",
                ),
            )
            for document in manual_result["documents"]:
                assert document["text"] == extract_text_field(document["rawMongo"], field_path)
                assert {"_id", "text", "rawMongo"}.issubset(document)
            tested_text_flow = True

            for method in query_modes:
                result = _post(
                    client,
                    "/api/mongo/query",
                    _query_payload(
                        uri,
                        database,
                        collection_name,
                        textField=field_path,
                        textFieldMode="manual",
                        samplingMethod=method,
                        sampleSize=3,
                    ),
                )
                assert len(result["documents"]) <= 3
                query_modes[method] = len(result["documents"])
                for document in result["documents"]:
                    assert document["text"] == extract_text_field(document["rawMongo"], field_path)

            automatic_result = _post(
                client,
                "/api/mongo/query",
                _query_payload(uri, database, collection_name, textFieldMode="auto"),
            )
            assert all(isinstance(document["text"], str) for document in automatic_result["documents"])

            search_document = next(
                (document for document in manual_result["documents"] if document["text"].strip()),
                None,
            )
            if search_document:
                term = next(
                    (word for word in re.findall(r"[A-Za-z]{4,}", search_document["text"])[:5]),
                    None,
                )
                if term:
                    search_result = _post(
                        client,
                        "/api/mongo/query",
                        _query_payload(
                            uri,
                            database,
                            collection_name,
                            textField=field_path,
                            textFieldMode="manual",
                            searchQuery=term,
                        ),
                    )
                    assert all(term.casefold() in item["text"].casefold() for item in search_result["documents"])

                    pipeline = _post(
                        client,
                        "/api/pipeline/run",
                        {
                            "documents": [search_document],
                            "pipeline": {
                                "stages": [
                                    {"taskId": "ner", "enabled": True},
                                    {"taskId": "sentiment_perception", "enabled": True},
                                    {"taskId": "summarization", "enabled": True},
                                    {"taskId": "domain_classification", "enabled": True},
                                ]
                            },
                        },
                    )
                    record = pipeline["output"]["records"][0]
                    source_text = search_document["text"]
                    assert record["originalDoc"]["text"] == source_text
                    assert record["originalDoc"]["rawMongo"] == search_document["rawMongo"]
                    assert all(
                        source_text[entity["start"]:entity["end"]] == entity["text"]
                        for entity in record["entities"]
                    )
                    expected_vader = sia.polarity_scores(source_text)
                    for score in ("pos", "neg", "neu", "compound"):
                        assert record["perception"]["vader"][score] == round(expected_vader[score], 4)
                    for bullet in record["summary"]["bulletsWithTraceability"]:
                        assert source_text[bullet["start"]:bullet["end"]] == bullet["text"]
                    assert record["domain"]["method"] == "zero-shot"
                    assert record["domain"]["model"] not in {"", "none (empty input)"}
                    pipeline_checked = True

        print(
            "LIVE_MONGO_READ_ONLY "
            f"endpoint={endpoint_type} database={database} "
            f"collections={len(collections)} populated={len(populated)} "
            f"categories={categories} text_flow={tested_text_flow} "
            f"sampling_counts={query_modes} nlp_pipeline={pipeline_checked}"
        )
