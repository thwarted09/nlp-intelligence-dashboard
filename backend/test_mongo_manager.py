from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock
from time import sleep

import pytest
from fastapi.testclient import TestClient
from pymongo.errors import ConfigurationError, ServerSelectionTimeoutError

from db.mongo_manager import MongoClientManager, MongoManagerError, mask_uri
from server import app, mongo_manager


class FakeAdmin:
    def __init__(self, error=None):
        self.error = error
        self.ping_count = 0

    def command(self, name):
        assert name == "ping"
        self.ping_count += 1
        if self.error:
            raise self.error
        return {"ok": 1}


class FakeClient:
    def __init__(self, error=None):
        self.admin = FakeAdmin(error)
        self.closed = False

    def close(self):
        self.closed = True


def test_successful_connection_and_cache_reuse():
    clients = []

    def factory(uri, **kwargs):
        client = FakeClient()
        clients.append((uri, kwargs, client))
        return client

    manager = MongoClientManager(client_factory=factory)
    uri = "mongodb+srv://alice:secret@cluster.example.mongodb.net/app"

    first = manager.get_client(uri)
    second = manager.get_client(uri)

    assert first is second
    assert len(clients) == 1
    assert clients[0][2].admin.ping_count == 1
    assert clients[0][0] == uri
    assert clients[0][1]["serverSelectionTimeoutMS"] == 4000


def test_invalid_uri_returns_safe_structured_error():
    uri = "mongodb://alice:secret@invalid host/db"
    manager = MongoClientManager(
        client_factory=lambda value, **kwargs: (_ for _ in ()).throw(
            ConfigurationError(f"Invalid URI: {value}")
        )
    )

    with pytest.raises(MongoManagerError) as raised:
        manager.get_client(uri)

    assert raised.value.code == "invalid_mongo_uri"
    assert raised.value.status_code == 400
    assert "secret" not in raised.value.diagnostic
    assert "alice" not in raised.value.diagnostic
    assert "****@" in raised.value.diagnostic


def test_connection_failure_closes_new_client():
    uri = "mongodb://user:secret@db.example/test"
    client = FakeClient(ServerSelectionTimeoutError(f"Could not reach {uri}"))
    manager = MongoClientManager(client_factory=lambda value, **kwargs: client)

    with pytest.raises(MongoManagerError) as raised:
        manager.get_client(uri)

    assert raised.value.code == "mongo_connection_failed"
    assert raised.value.status_code == 503
    assert client.closed
    assert "secret" not in raised.value.diagnostic


def test_expiration_and_cleanup_close_stale_client():
    now = [100.0]
    clients = []

    def factory(uri, **kwargs):
        client = FakeClient()
        clients.append(client)
        return client

    manager = MongoClientManager(
        ttl_seconds=10,
        client_factory=factory,
        clock=lambda: now[0],
    )
    uri = "mongodb://localhost:27017"

    original = manager.get_client(uri)
    now[0] += 11

    assert manager.cleanup_expired() == 1
    assert original.closed
    assert manager.get_client(uri) is clients[1]


def test_lru_capacity_closes_evicted_client():
    clients = []
    manager = MongoClientManager(
        max_clients=1,
        client_factory=lambda uri, **kwargs: clients.append(FakeClient()) or clients[-1],
    )

    first = manager.get_client("mongodb://localhost:27017/one")
    second = manager.get_client("mongodb://localhost:27017/two")

    assert first is not second
    assert first.closed
    assert not second.closed


def test_concurrent_requests_share_one_new_client():
    factory_lock = Lock()
    created = []
    start = Barrier(8)

    def factory(uri, **kwargs):
        with factory_lock:
            created.append(FakeClient())
            client = created[-1]
        sleep(0.03)
        return client

    manager = MongoClientManager(client_factory=factory)

    def connect():
        start.wait()
        return manager.get_client("mongodb://localhost:27017/shared")

    with ThreadPoolExecutor(max_workers=8) as executor:
        clients = list(executor.map(lambda _: connect(), range(8)))

    assert len(created) == 1
    assert all(client is clients[0] for client in clients)


def test_uri_masking_redacts_username_and_password():
    uri = "mongodb+srv://alice:secret@cluster.example.mongodb.net/app?retryWrites=true"

    masked = mask_uri(uri)

    assert "alice" not in masked
    assert "secret" not in masked
    assert "****@cluster.example.mongodb.net" in masked
    assert "retryWrites=true" in masked


def test_api_returns_structured_safe_connection_error(monkeypatch):
    uri = "mongodb://alice:secret@invalid host/db"

    def fail(uri, **kwargs):
        raise ConfigurationError(f"Invalid URI: {uri}")

    monkeypatch.setattr(mongo_manager, "_client_factory", fail)
    response = TestClient(app).post("/api/mongo/connect", json={"uri": uri})

    assert response.status_code == 400
    detail = response.json()["detail"]
    assert detail["code"] == "invalid_mongo_uri"
    assert detail["message"]
    assert "secret" not in response.text
    assert "alice" not in response.text


def test_api_returns_structured_operation_error_and_closes_client(monkeypatch):
    uri = "mongodb://alice:secret@db.example/app"

    class BrokenClient(FakeClient):
        def __getitem__(self, _database):
            raise ServerSelectionTimeoutError(f"Operation failed for {uri}")

    client = BrokenClient()
    monkeypatch.setattr(mongo_manager, "_client_factory", lambda value, **kwargs: client)
    response = TestClient(app).post(
        "/api/mongo/collections",
        json={"uri": uri, "database": "app"},
    )

    assert response.status_code == 503
    detail = response.json()["detail"]
    assert detail["code"] == "mongo_operation_failed"
    assert detail["diagnostic"]
    assert "secret" not in response.text
    assert "alice" not in response.text
    assert client.closed
