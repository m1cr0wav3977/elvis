"""Worker selection and manager-side order dispatch tracking."""

from dataclasses import dataclass, replace
from enum import Enum
from secrets import SystemRandom
from threading import Lock
from typing import Literal

from elvis_nodes.peer import Peer


@dataclass(frozen=True, slots=True)
class WorkerSelection:
    """Choose all workers or a percentage from a worker snapshot."""

    selection_type: Literal["all", "percentage"]
    percentage: int | None = None

    def __post_init__(self) -> None:
        if self.selection_type == "all":
            if self.percentage is not None:
                raise ValueError("An all-workers selection has no percentage")
        elif self.selection_type == "percentage":
            if (
                isinstance(self.percentage, bool)
                or not isinstance(self.percentage, int)
                or not 0 <= self.percentage <= 100
            ):
                raise ValueError("Percentage must be an integer from 0 to 100")
        else:
            raise ValueError("Selection type must be all or percentage")

    @classmethod
    def all_workers(cls) -> "WorkerSelection":
        return cls("all")

    @classmethod
    def percentage_of(cls, percentage: int) -> "WorkerSelection":
        return cls("percentage", percentage)

    @classmethod
    def from_data(cls, data: object) -> "WorkerSelection":
        if not isinstance(data, dict):
            raise ValueError("Invalid worker selection")
        if data == {"type": "all"}:
            return cls.all_workers()
        if set(data) == {"type", "value"} and data["type"] == "percentage":
            return cls.percentage_of(data["value"])
        raise ValueError("Invalid worker selection")

    def to_data(self) -> dict[str, str | int]:
        if self.selection_type == "all":
            return {"type": "all"}
        if self.percentage is None:
            raise ValueError("Percentage selection requires a percentage")
        return {"type": "percentage", "value": self.percentage}

    def select(self, workers: tuple[Peer, ...]) -> tuple[Peer, ...]:
        if any(
            not isinstance(worker, Peer) or worker.node_type != "worker"
            for worker in workers
        ):
            raise ValueError("Worker selection requires worker peers")
        node_ids = [worker.node_id for worker in workers]
        if len(node_ids) != len(set(node_ids)):
            raise ValueError("Worker snapshot contains duplicate node IDs")
        if self.selection_type == "all":
            return tuple(workers)
        if self.percentage is None:
            raise ValueError("Percentage selection requires a percentage")
        count = (len(workers) * self.percentage + 99) // 100
        if count == 0 or count == len(workers):
            return tuple(workers[:count])
        return tuple(SystemRandom().sample(workers, count))


class WorkerOrderStatus(str, Enum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    REFUSED = "refused"
    UNCONFIRMED = "unconfirmed"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass(frozen=True, slots=True)
class WorkerDispatch:
    worker: Peer
    status: WorkerOrderStatus = WorkerOrderStatus.PENDING

    def __post_init__(self) -> None:
        if not isinstance(self.worker, Peer) or self.worker.node_type != "worker":
            raise ValueError("Dispatch recipient must be a worker peer")
        if not isinstance(self.status, WorkerOrderStatus):
            raise ValueError("Invalid worker order status")


@dataclass(frozen=True, slots=True)
class OrderDispatch:
    order_id: str
    selection: WorkerSelection
    recipients: tuple[WorkerDispatch, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.order_id, str) or not self.order_id.strip():
            raise ValueError("Dispatch order ID must not be empty")
        if not isinstance(self.selection, WorkerSelection):
            raise ValueError("Dispatch requires a worker selection")
        if any(not isinstance(recipient, WorkerDispatch) for recipient in self.recipients):
            raise ValueError("Dispatch recipients must be worker dispatch records")
        recipient_ids = [recipient.worker.node_id for recipient in self.recipients]
        if len(recipient_ids) != len(set(recipient_ids)):
            raise ValueError("Dispatch recipients must have unique node IDs")


class OrderDispatchQueue:
    """Thread-safe dispatch records keyed by the manager's queued order ID."""

    def __init__(self) -> None:
        self._dispatches: dict[str, OrderDispatch] = {}
        self._lock = Lock()

    def create_dispatch(
        self,
        order_id: str,
        selection: WorkerSelection,
        workers: tuple[Peer, ...],
    ) -> OrderDispatch:
        recipients = tuple(
            WorkerDispatch(worker) for worker in selection.select(workers)
        )
        dispatch = OrderDispatch(order_id, selection, recipients)
        with self._lock:
            if order_id in self._dispatches:
                raise ValueError(f"Dispatch {order_id} already exists")
            self._dispatches[order_id] = dispatch
            return dispatch

    def get_or_create_dispatch(
        self,
        order_id: str,
        selection: WorkerSelection,
        workers: tuple[Peer, ...],
    ) -> OrderDispatch:
        """Return the existing dispatch for a retry or create its snapshot once."""
        with self._lock:
            existing = self._dispatches.get(order_id)
            if existing is not None:
                if existing.selection != selection:
                    raise ValueError(f"Dispatch {order_id} has a different target")
                return existing
            recipients = tuple(
                WorkerDispatch(worker) for worker in selection.select(workers)
            )
            dispatch = OrderDispatch(order_id, selection, recipients)
            self._dispatches[order_id] = dispatch
            return dispatch

    def get(self, order_id: str) -> OrderDispatch | None:
        with self._lock:
            return self._dispatches.get(order_id)

    def get_dispatches(self) -> tuple[OrderDispatch, ...]:
        with self._lock:
            return tuple(self._dispatches.values())

    def update_worker_status(
        self,
        order_id: str,
        worker_id: str,
        status: WorkerOrderStatus,
    ) -> WorkerOrderStatus:
        """Apply a valid per-worker state transition and return the current state."""
        transitions = {
            WorkerOrderStatus.PENDING: {
                WorkerOrderStatus.ACCEPTED,
                WorkerOrderStatus.REFUSED,
                WorkerOrderStatus.UNCONFIRMED,
                WorkerOrderStatus.PROCESSING,
                WorkerOrderStatus.COMPLETED,
                WorkerOrderStatus.FAILED,
            },
            WorkerOrderStatus.UNCONFIRMED: {
                WorkerOrderStatus.ACCEPTED,
                WorkerOrderStatus.REFUSED,
                WorkerOrderStatus.UNCONFIRMED,
                WorkerOrderStatus.PROCESSING,
                WorkerOrderStatus.COMPLETED,
                WorkerOrderStatus.FAILED,
            },
            WorkerOrderStatus.ACCEPTED: {
                WorkerOrderStatus.PROCESSING,
                WorkerOrderStatus.COMPLETED,
                WorkerOrderStatus.FAILED,
            },
            WorkerOrderStatus.PROCESSING: {
                WorkerOrderStatus.COMPLETED,
                WorkerOrderStatus.FAILED,
            },
            WorkerOrderStatus.REFUSED: set(),
            WorkerOrderStatus.COMPLETED: set(),
            WorkerOrderStatus.FAILED: set(),
        }
        with self._lock:
            dispatch = self._dispatches.get(order_id)
            if dispatch is None:
                raise KeyError(order_id)
            recipients = list(dispatch.recipients)
            for index, recipient in enumerate(recipients):
                if recipient.worker.node_id != worker_id:
                    continue
                current = recipient.status
                if status is current:
                    return current
                if (
                    current
                    in {
                        WorkerOrderStatus.PROCESSING,
                        WorkerOrderStatus.COMPLETED,
                        WorkerOrderStatus.FAILED,
                    }
                    and status
                    in {
                        WorkerOrderStatus.ACCEPTED,
                        WorkerOrderStatus.UNCONFIRMED,
                    }
                ):
                    return current
                if status not in transitions[current]:
                    raise ValueError(
                        f"Cannot change worker order status from "
                        f"{current.value} to {status.value}"
                    )
                recipients[index] = replace(recipient, status=status)
                self._dispatches[order_id] = replace(
                    dispatch, recipients=tuple(recipients)
                )
                return status
            raise KeyError(worker_id)

    def __len__(self) -> int:
        with self._lock:
            return len(self._dispatches)
