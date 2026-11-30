"""Pending approvals for SQL writes.

A write waits here until the user clicks Approve or Reject in the chat. Approvals live in memory
(single app instance), are bound to the user who owns the chat, and expire. The SQL that runs after
approval is exactly the text stored here, which is the text the user saw.
"""
import threading
import time
import uuid
from dataclasses import dataclass, field


@dataclass
class Approval:
    id: str
    user_id: int
    connection: str
    sql: str
    event: threading.Event = field(default_factory=threading.Event)
    decision: bool | None = None
    closed: bool = False


class Approvals:
    def __init__(self):
        self._items: dict[str, Approval] = {}
        self._lock = threading.Lock()

    def create(self, user_id: int, connection: str, sql: str) -> Approval:
        approval = Approval(id=uuid.uuid4().hex, user_id=user_id, connection=connection, sql=sql)
        with self._lock:
            self._items[approval.id] = approval
        return approval

    def wait(self, approval: Approval, timeout: float, cancel: threading.Event | None = None) -> str:
        """Block until the user decides. Returns approved | rejected | timeout | cancelled."""
        deadline = time.monotonic() + timeout
        try:
            while True:
                if approval.event.wait(0.25):
                    return "approved" if approval.decision else "rejected"
                if cancel is not None and cancel.is_set():
                    return "cancelled"
                if time.monotonic() >= deadline:
                    return "timeout"
        finally:
            with self._lock:
                approval.closed = True
                self._items.pop(approval.id, None)

    def resolve(self, approval_id: str, user_id: int, approve: bool) -> str:
        """Record the user's click. Returns ok | missing | already.
        An id that belongs to someone else is reported as `missing`, so ids cannot be probed."""
        with self._lock:
            item = self._items.get(approval_id)
            if item is None or item.user_id != user_id or item.closed:
                return "missing"
            if item.decision is not None:
                return "already"
            item.decision = bool(approve)
        item.event.set()
        return "ok"
