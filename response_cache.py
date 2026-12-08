"""
Pre-serialized JSON + Gzip Byte Cache with HTTP ETag / 304 Not Modified support.

Eliminates repeated multi-second JSON serialization and gzip compression on
multi-megabyte terminal analytics endpoints (Breadth, Atlas, RSI, Indices,
Results, Deals) and enables 0-byte 304 delta validation for browser IndexedDB
snapshot caches.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import math
import threading
import time
from typing import Any, Callable, Dict, Optional

from fastapi import Request, Response

logger = logging.getLogger("response_cache")


def _sanitize_json(obj: Any) -> Any:
    """Recursively replaces NaN/Inf floats with None for strict JSON encoding."""
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            return None
        return obj
    if isinstance(obj, dict):
        return {k: _sanitize_json(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_json(v) for v in obj]
    if isinstance(obj, tuple):
        return [_sanitize_json(v) for v in obj]
    return obj


def _encode_entry(payload: Any, version_token: Optional[str] = None) -> Dict[str, Any]:
    try:
        raw_str = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False, default=str)
    except ValueError:
        raw_str = json.dumps(_sanitize_json(payload), ensure_ascii=False, separators=(",", ":"), allow_nan=False, default=str)
    raw_bytes = raw_str.encode("utf-8")
    gzip_bytes = gzip.compress(raw_bytes, compresslevel=5)
    etag = f'"{hashlib.sha256(raw_bytes).hexdigest()[:20]}"'
    return {
        "etag": etag,
        "raw_bytes": raw_bytes,
        "gzip_bytes": gzip_bytes,
        "raw_size": len(raw_bytes),
        "gzip_size": len(gzip_bytes),
        "built_at": time.time(),
        "version_token": version_token,
    }


class PreSerializedResponseCache:
    """Thread-safe RAM cache storing pre-serialized JSON, pre-gzipped bytes, and ETags."""

    def __init__(self) -> None:
        self._entries: Dict[str, Dict[str, Any]] = {}
        self._locks: Dict[str, threading.Lock] = {}
        self._meta_lock = threading.Lock()

    def _get_key_lock(self, key: str) -> threading.Lock:
        with self._meta_lock:
            lock = self._locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._locks[key] = lock
            return lock

    def get_entry(
        self,
        key: str,
        ttl_seconds: float,
        version_token: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        entry = self._entries.get(key)
        if not entry:
            return None
        if version_token is not None and entry.get("version_token") != version_token:
            return None
        if ttl_seconds > 0 and (time.time() - entry["built_at"]) >= ttl_seconds:
            return None
        return entry

    def set_entry(self, key: str, payload: Any, version_token: Optional[str] = None) -> Dict[str, Any]:
        entry = _encode_entry(payload, version_token=version_token)
        self._entries[key] = entry
        return entry

    def warm_key(
        self,
        key: str,
        builder_fn: Callable[[], Any],
        version_token: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        key_lock = self._get_key_lock(key)
        with key_lock:
            try:
                t0 = time.time()
                payload = builder_fn()
                if payload is None:
                    return None
                entry = self.set_entry(key, payload, version_token=version_token)
                logger.info(
                    "Warmed byte cache '%s' in %.2fs (raw=%.1fKB, gzip=%.1fKB)",
                    key,
                    time.time() - t0,
                    entry["raw_size"] / 1024.0,
                    entry["gzip_size"] / 1024.0,
                )
                return entry
            except Exception as e:
                logger.warning("Warmup failed for '%s': %s", key, e)
                return None

    def invalidate(self, prefix: Optional[str] = None) -> int:
        with self._meta_lock:
            if not prefix:
                count = len(self._entries)
                self._entries.clear()
                return count
            keys = [k for k in list(self._entries.keys()) if k.startswith(prefix)]
            for k in keys:
                self._entries.pop(k, None)
            return len(keys)

    def stats(self) -> Dict[str, Any]:
        return {
            k: {
                "etag": v["etag"],
                "raw_kb": round(v["raw_size"] / 1024.0, 1),
                "gzip_kb": round(v["gzip_size"] / 1024.0, 1),
                "age_sec": round(time.time() - v["built_at"], 1),
            }
            for k, v in self._entries.items()
        }

    def serve(
        self,
        request: Optional[Request],
        key: str,
        builder_fn: Callable[[], Any],
        ttl_seconds: float = 120.0,
        force_refresh: bool = False,
        version_token: Optional[str] = None,
    ) -> Response:
        entry = None if force_refresh else self.get_entry(key, ttl_seconds, version_token=version_token)
        cache_state = "HIT"

        if entry is None:
            key_lock = self._get_key_lock(key)
            with key_lock:
                # Re-check after acquiring lock to coalesce concurrent cold misses
                if not force_refresh:
                    entry = self.get_entry(key, ttl_seconds, version_token=version_token)
                if entry is None:
                    payload = builder_fn()
                    entry = self.set_entry(key, payload, version_token=version_token)
                    cache_state = "MISS"

        etag = entry["etag"]
        if request is not None:
            client_etag = (request.headers.get("if-none-match") or "").strip()
            # Handle weak ETags or comma-separated ETag lists per RFC 9110
            if client_etag and (
                client_etag == etag
                or client_etag == f"W/{etag}"
                or etag in [t.strip().removeprefix("W/") for t in client_etag.split(",")]
            ):
                return Response(
                    status_code=304,
                    headers={
                        "ETag": etag,
                        "Cache-Control": "no-cache",
                        "Vary": "Accept-Encoding",
                        "X-Cache": f"{cache_state}-304",
                    },
                )

            accept_enc = (request.headers.get("accept-encoding") or "").lower()
            if "gzip" in accept_enc:
                return Response(
                    content=entry["gzip_bytes"],
                    media_type="application/json",
                    headers={
                        "Content-Encoding": "gzip",
                        "ETag": etag,
                        "Cache-Control": "no-cache",
                        "Vary": "Accept-Encoding",
                        "X-Cache": f"{cache_state}-GZIP",
                    },
                )

        return Response(
            content=entry["raw_bytes"],
            media_type="application/json",
            headers={
                "ETag": etag,
                "Cache-Control": "no-cache",
                "Vary": "Accept-Encoding",
                "X-Cache": f"{cache_state}-RAW",
            },
        )


response_cache = PreSerializedResponseCache()
