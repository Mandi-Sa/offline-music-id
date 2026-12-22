from dataclasses import dataclass, field
from threading import Event, Lock


@dataclass(frozen=True)
class TaskHandle:
    task_id: int
    kind: str
    cancel_event: Event = field(compare=False)


class TaskCoordinator:
    """Owns the single active long-running GUI task until its worker exits."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._next_task_id = 1
        self._active: TaskHandle | None = None

    def try_start(self, kind: str) -> TaskHandle | None:
        with self._lock:
            if self._active is not None:
                return None

            handle = TaskHandle(
                task_id=self._next_task_id,
                kind=kind,
                cancel_event=Event(),
            )
            self._next_task_id += 1
            self._active = handle
            return handle

    def cancel_active(self) -> TaskHandle | None:
        with self._lock:
            handle = self._active
            if handle is not None:
                handle.cancel_event.set()
            return handle

    def active_kind(self) -> str | None:
        with self._lock:
            return self._active.kind if self._active is not None else None

    def is_active(self, handle: TaskHandle) -> bool:
        with self._lock:
            return self._active == handle

    def finish(self, handle: TaskHandle) -> bool:
        with self._lock:
            if self._active != handle:
                return False
            self._active = None
            return True
