"""Skeletons for the project 3 local peer-list classes.

The methods are not implemented or connected to nodes yet.
"""

from typing import Literal


class PeerList:
    """Common interface for inspecting a node's local peer list."""

    def get_peers(self) -> tuple[str, ...]:
        """Return a snapshot of all locally known peer addresses."""
        raise NotImplementedError

    def contains(self, address: str) -> bool:
        """Check whether an address is locally known."""
        raise NotImplementedError

    def __len__(self) -> int:
        """Return the number of locally known peers."""
        raise NotImplementedError


class ManagerPeerList(PeerList):
    """Track up to three peer managers and the manager's own workers."""

    MAX_MANAGERS = 3

    def __init__(self, own_address: str) -> None:
        self._own_address = own_address
        self._managers: list[str] = []
        self._workers: list[str] = []

    def add_manager(self, address: str) -> None:
        """Add a different manager, subject to the manager limit."""
        raise NotImplementedError

    def remove_manager(self, address: str) -> None:
        """Remove a known manager."""
        raise NotImplementedError

    def get_managers(self) -> tuple[str, ...]:
        """Return a snapshot of known managers."""
        raise NotImplementedError

    def add_worker(self, address: str) -> None:
        """Add a worker whose assignment has been confirmed."""
        raise NotImplementedError

    def remove_worker(self, address: str) -> None:
        """Remove an overseen worker."""
        raise NotImplementedError

    def get_workers(self) -> tuple[str, ...]:
        """Return a snapshot of overseen workers."""
        raise NotImplementedError


class WorkerPeerList(PeerList):
    """Track at most one overseeing manager."""

    def __init__(self) -> None:
        self._manager: str | None = None

    def get_manager(self) -> str | None:
        """Return the manager address, or None if unassigned."""
        raise NotImplementedError

    def set_manager(self, address: str) -> None:
        """Explicitly set or replace the local manager."""
        raise NotImplementedError

    def clear_manager(self) -> None:
        """Clear the local manager assignment."""
        raise NotImplementedError

    def claim_manager(
        self, address: str
    ) -> Literal["accepted", "already_assigned", "refused"]:
        """Atomically claim an unassigned worker without replacing its manager."""
        raise NotImplementedError
