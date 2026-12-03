"""Bounded, expiring MongoDB client management for the FastAPI backend."""

import hashlib
import logging
import re
import time
from collections import OrderedDict
from concurrent.futures import Future
from dataclasses import dataclass
from threading import RLock
from typing import Callable, Optional
from urllib.parse import urlsplit, urlunsplit

from pymongo import MongoClient
from pymongo.errors import ConfigurationError, PyMongoError

logger = logging.getLogger(__name__)


def mask_uri(uri: str) -> str:
    """Redact MongoDB user information before a URI is shown diagnostically."""
    try:
        parsed = urlsplit(uri)
        netloc = parsed.netloc
        if "@" in netloc:
            _, host = netloc.rsplit("@", 1)
            netloc = f"****@{host}"
        return urlunsplit(
            (parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment)
        )
    except (TypeError, ValueError):
        return "[redacted MongoDB URI]"


def diagnostic_for_exception(exc: Exception, uri: Optional[str] = None) -> str:
    """Return bounded diagnostics with any embedded MongoDB credentials masked."""
    diagnostic = str(exc)
    if uri:
        diagnostic = diagnostic.replace(uri, mask_uri(uri))
    diagnostic = re.sub(
        r"mongodb(?:\+srv)?://[^\s\"'<>]+",
        lambda match: mask_uri(match.group(0)),
        diagnostic,
    )
    return f"{type(exc).__name__}: {diagnostic[:500]}"


class MongoManagerError(Exception):
    """Safe, structured error raised when a MongoDB client cannot be acquired."""

    def __init__(
        self,
        code: str,
        message: str,
        diagnostic: str,
        status_code: int,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.diagnostic = diagnostic
        self.status_code = status_code

    def as_dict(self) -> dict[str, str]:
        return {
            "code": self.code,
            "message": self.message,
            "diagnostic": self.diagnostic,
        }


@dataclass
class _ClientEntry:
    client: MongoClient
    expires_at: float


class MongoClientManager:
    """Thread-safe LRU cache with idle expiration and single-flight creation."""

    def __init__(
        self,
        max_clients: int = 32,
        ttl_seconds: float = 900,
        client_factory: Callable[..., MongoClient] = MongoClient,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_clients < 1:
            raise ValueError("max_clients must be at least 1")
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be greater than 0")

        self._max_clients = max_clients
        self._ttl_seconds = ttl_seconds
        self._client_factory = client_factory
        self._clock = clock
        self._clients: OrderedDict[str, _ClientEntry] = OrderedDict()
        self._inflight: dict[str, Future[MongoClient]] = {}
        self._lock = RLock()

    def get_client(self, uri: str) -> MongoClient:
        """Return a verified cached client or create exactly one for this URI."""
        if not isinstance(uri, str) or not uri.strip():
            raise MongoManagerError(
                "invalid_mongo_uri",
                "A non-empty MongoDB URI is required.",
                "The URI was empty or was not a string.",
                400,
            )

        clean_uri = uri.strip()
        cache_key = hashlib.sha256(clean_uri.encode("utf-8")).hexdigest()

        while True:
            with self._lock:
                now = self._clock()
                expired = self._expire_locked(now)
                entry = self._clients.get(cache_key)
                if entry is not None:
                    entry.expires_at = now + self._ttl_seconds
                    self._clients.move_to_end(cache_key)
                    future = None
                    owner = False
                else:
                    future = self._inflight.get(cache_key)
                    owner = future is None
                    if owner:
                        future = Future()
                        self._inflight[cache_key] = future

            self._close_clients(expired)
            if entry is not None:
                return entry.client

            if not owner:
                try:
                    future.result()
                except MongoManagerError:
                    raise
                continue

            client = None
            try:
                client = self._client_factory(
                    clean_uri,
                    serverSelectionTimeoutMS=4000,
                    connectTimeoutMS=4000,
                )
                client.admin.command("ping")
            except ConfigurationError as exc:
                if client is not None:
                    self._close_clients([client])
                error = MongoManagerError(
                    "invalid_mongo_uri",
                    "The MongoDB URI is invalid or unsupported by PyMongo.",
                    diagnostic_for_exception(exc, clean_uri),
                    400,
                )
                self._finish_flight(cache_key, future, error=error)
                raise error from None
            except PyMongoError as exc:
                if client is not None:
                    self._close_clients([client])
                error = MongoManagerError(
                    "mongo_connection_failed",
                    "Unable to connect to MongoDB. Verify the credentials, network access, and server availability.",
                    diagnostic_for_exception(exc, clean_uri),
                    503,
                )
                self._finish_flight(cache_key, future, error=error)
                raise error from None
            except Exception as exc:
                if client is not None:
                    self._close_clients([client])
                error = MongoManagerError(
                    "mongo_connection_failed",
                    "Unable to create a MongoDB connection.",
                    diagnostic_for_exception(exc, clean_uri),
                    503,
                )
                self._finish_flight(cache_key, future, error=error)
                raise error from None

            with self._lock:
                self._clients[cache_key] = _ClientEntry(
                    client=client,
                    expires_at=self._clock() + self._ttl_seconds,
                )
                self._clients.move_to_end(cache_key)
                evicted = []
                while len(self._clients) > self._max_clients:
                    _, old_entry = self._clients.popitem(last=False)
                    evicted.append(old_entry.client)
                future.set_result(client)
                self._inflight.pop(cache_key, None)

            self._close_clients(evicted)
            return client

    def invalidate(self, uri: str) -> None:
        """Remove and close the cached client associated with a URI."""
        if not isinstance(uri, str):
            return
        cache_key = hashlib.sha256(uri.strip().encode("utf-8")).hexdigest()
        with self._lock:
            entry = self._clients.pop(cache_key, None)
        if entry is not None:
            self._close_clients([entry.client])

    def cleanup_expired(self) -> int:
        """Close expired clients and return the number removed."""
        with self._lock:
            expired = self._expire_locked(self._clock())
        self._close_clients(expired)
        return len(expired)

    def close_all(self) -> None:
        """Close every cached client, for application shutdown and tests."""
        with self._lock:
            clients = [entry.client for entry in self._clients.values()]
            self._clients.clear()
        self._close_clients(clients)

    def _expire_locked(self, now: float) -> list[MongoClient]:
        expired_keys = [
            key for key, entry in self._clients.items() if entry.expires_at <= now
        ]
        return [
            self._clients.pop(key).client
            for key in expired_keys
        ]

    def _finish_flight(
        self,
        cache_key: str,
        future: Future[MongoClient],
        error: MongoManagerError,
    ) -> None:
        with self._lock:
            future.set_exception(error)
            self._inflight.pop(cache_key, None)

    @staticmethod
    def _close_clients(clients: list[MongoClient]) -> None:
        for client in clients:
            try:
                client.close()
            except Exception as exc:
                logger.warning(
                    "Failed to close MongoDB client (%s)",
                    type(exc).__name__,
                )
