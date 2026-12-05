"""Server-side video session store with unguessable IDs, expiry, and revocation."""

from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any


@dataclass
class VideoSession:
    session_id: str
    target_url: str
    created_at: float
    expires_at: float
    revoked: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)
    last_http_status: int | None = None
    range_supported: bool | None = None

    def is_expired(self) -> bool:
        return time.time() >= self.expires_at

    def is_active(self) -> bool:
        return not self.revoked and not self.is_expired()

    def public_summary(self) -> dict[str, Any]:
        remaining = max(0, int(self.expires_at - time.time()))
        return {
            "sessionId": self.session_id,
            "active": self.is_active(),
            "revoked": self.revoked,
            "expired": self.is_expired(),
            "expiresAt": self.expires_at,
            "remainingSeconds": remaining,
            "lastHttpStatus": self.last_http_status,
            "rangeSupported": self.range_supported,
            "metadata": self.metadata,
        }


class SessionStore:
    """Thread-safe in-memory store mapping unguessable session IDs to signed URLs."""

    def __init__(self, default_ttl_seconds: int = 3600, max_ttl_seconds: int = 86400) -> None:
        self.default_ttl_seconds = default_ttl_seconds
        self.max_ttl_seconds = max_ttl_seconds
        self._sessions: dict[str, VideoSession] = {}
        self._lock = threading.Lock()

    def create(
        self,
        target_url: str,
        ttl_seconds: int | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> VideoSession:
        ttl = ttl_seconds if ttl_seconds is not None else self.default_ttl_seconds
        ttl = max(60, min(ttl, self.max_ttl_seconds))
        now = time.time()
        session_id = secrets.token_urlsafe(32)
        session = VideoSession(
            session_id=session_id,
            target_url=target_url,
            created_at=now,
            expires_at=now + ttl,
            metadata=metadata or {},
        )
        with self._lock:
            self._purge_expired_locked(now)
            self._sessions[session_id] = session
        return session

    def get(self, session_id: str) -> VideoSession | None:
        with self._lock:
            return self._sessions.get(session_id)

    def revoke(self, session_id: str) -> bool:
        with self._lock:
            session = self._sessions.get(session_id)
            if not session:
                return False
            session.revoked = True
            return True

    def _purge_expired_locked(self, now: float) -> None:
        expired_ids = [
            sid for sid, sess in self._sessions.items() if now >= sess.expires_at + 300
        ]
        for sid in expired_ids:
            self._sessions.pop(sid, None)
