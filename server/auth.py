"""Password hashing, session cookies, login throttling and CSRF origin checks."""
import secrets
import threading
import time
from collections import defaultdict, deque

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import HTTPException, Request

COOKIE_NAME = "session"

_hasher = PasswordHasher()                       # argon2id with the library's safe defaults
_DUMMY_HASH = _hasher.hash("timing-equalisation-only")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(stored_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(stored_hash, password)
    except (VerificationError, InvalidHashError):    # mismatch or malformed hash
        return False


def burn_verify(password: str) -> None:
    """Spend the same time as a real check, so unknown emails can't be told apart by latency."""
    verify_password(_DUMMY_HASH, password)


def new_token() -> str:
    return secrets.token_urlsafe(32)                 # 256 bits; only its sha256 is stored


class LoginThrottle:
    """In-memory failed-login limiter (per process; fine for a single instance)."""

    def __init__(self, max_failures: int = 8, window_seconds: int = 300):
        self.max_failures, self.window = max_failures, window_seconds
        self._failures: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def _prune(self, key: str) -> deque:
        q = self._failures[key]
        cutoff = time.monotonic() - self.window
        while q and q[0] < cutoff:
            q.popleft()
        return q

    def blocked(self, key: str) -> bool:
        with self._lock:
            return len(self._prune(key)) >= self.max_failures

    def fail(self, key: str) -> None:
        with self._lock:
            self._prune(key).append(time.monotonic())

    def reset(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)


class UsageLimiter:
    """Sliding-window cap on how often a key (a user id) may do something, e.g. send chat messages.
    In memory, per process: fine for a single instance."""

    def __init__(self, max_events: int, window_seconds: int = 3600):
        self.max_events, self.window = max_events, window_seconds
        self._events: dict = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key) -> bool:
        """Record one event and return True, or return False if the key is over its limit."""
        now = time.monotonic()
        with self._lock:
            q = self._events[key]
            while q and q[0] < now - self.window:
                q.popleft()
            if len(q) >= self.max_events:
                return False
            q.append(now)
            return True


def check_origin(request: Request) -> None:
    """CSRF defence for state-changing requests: if the browser sent an Origin, it must be ours
    (or an explicitly allowed dev origin). Requests with no Origin (curl, tests) pass; cross-site
    browser requests are additionally blocked by the SameSite=Lax session cookie."""
    origin = request.headers.get("origin")
    if not origin:
        return
    host = request.headers.get("host", "")
    allowed = {f"http://{host}", f"https://{host}", *request.app.state.settings.allowed_origins}
    if origin not in allowed:
        raise HTTPException(status_code=403, detail="Cross-origin request blocked.")


def current_user(request: Request):
    """FastAPI dependency: the logged-in user row, or 401."""
    token = request.cookies.get(COOKIE_NAME)
    user = request.app.state.store.get_session_user(token) if token else None
    if user is None:
        raise HTTPException(status_code=401, detail="Not signed in.")
    return user
