"""Thread-safe local peer lists for manager and worker nodes."""

from abc import ABC, abstractmethod
from collections.abc import Iterable
from ipaddress import ip_address
from threading import Lock
from typing import Literal

from elvis_botnet.peer import Peer


class PeerList(ABC):
    """Common interface for inspecting a node's local peer list."""

    @abstractmethod
    def get_peers(self) -> tuple[Peer, ...]:
        """Return a snapshot of all locally known peers."""
        raise NotImplementedError

    @abstractmethod
    def contains(self, node_id: str) -> bool:
        """Check whether a node ID is locally known."""
        raise NotImplementedError

    @abstractmethod
    def __len__(self) -> int:
        """Return the number of locally known peers."""
        raise NotImplementedError


class ManagerPeerList(PeerList):
    """Track up to three peer managers and the manager's own workers."""

    MAX_MANAGERS = 3

    def __init__(
        self,
        own_address: str,
        managers: Iterable[Peer] = (),
        workers: Iterable[Peer] = (),
    ) -> None:
        self._own_address = str(ip_address(own_address)) if own_address else ""
        self._lock = Lock()
        self._managers: list[Peer] = []
        self._workers: list[Peer] = []
        for peer in managers:
            self.add_manager(peer)
        for peer in workers:
            self.add_worker(peer)

    def get_peers(self) -> tuple[Peer, ...]:
        with self._lock:
            return tuple(self._managers + self._workers)

    def contains(self, node_id: str) -> bool:
        with self._lock:
            return any(peer.node_id == node_id for peer in self._managers + self._workers)

    def __len__(self) -> int:
        with self._lock:
            return len(self._managers) + len(self._workers)

    def _add_peer(self, peer: Peer, expected_type: str, destination: list[Peer]) -> None:
        if not isinstance(peer, Peer) or peer.node_type != expected_type:
            raise ValueError(f"Expected a {expected_type} peer")
        with self._lock:
            if expected_type == "manager" and self._own_address == peer.ip_address:
                raise ValueError("A manager cannot list itself as a peer manager")
            for existing in self._managers + self._workers:
                if existing.node_id == peer.node_id:
                    if existing != peer:
                        raise ValueError(f"Conflicting peer data for node ID {peer.node_id}")
                    return
            if expected_type == "manager" and len(self._managers) >= self.MAX_MANAGERS:
                raise ValueError("A manager may know at most three peer managers")
            destination.append(peer)

    def _remove_peer(self, node_id: str, peers: list[Peer]) -> None:
        with self._lock:
            for index, peer in enumerate(peers):
                if peer.node_id == node_id:
                    del peers[index]
                    return
            raise KeyError(node_id)

    def add_manager(self, peer: Peer) -> None:
        """Add a different manager; an identical existing peer is a no-op."""
        self._add_peer(peer, "manager", self._managers)

    def remove_manager(self, node_id: str) -> None:
        """Remove a known manager, raising KeyError when absent."""
        self._remove_peer(node_id, self._managers)

    def get_managers(self) -> tuple[Peer, ...]:
        """Return a snapshot of known managers."""
        with self._lock:
            return tuple(self._managers)

    def add_worker(self, peer: Peer) -> None:
        """Add a confirmed worker; an identical existing peer is a no-op."""
        self._add_peer(peer, "worker", self._workers)

    def remove_worker(self, node_id: str) -> None:
        """Remove an overseen worker, raising KeyError when absent."""
        self._remove_peer(node_id, self._workers)

    def get_workers(self) -> tuple[Peer, ...]:
        """Return a snapshot of overseen workers."""
        with self._lock:
            return tuple(self._workers)


class WorkerPeerList(PeerList):
    """Track at most one overseeing manager."""

    def __init__(self, manager: Peer | None = None) -> None:
        if manager is not None:
            self._validate_manager(manager)
        self._lock = Lock()
        self._manager = manager

    @staticmethod
    def _validate_manager(peer: Peer) -> None:
        if not isinstance(peer, Peer) or peer.node_type != "manager":
            raise ValueError("Expected a manager peer")

    def get_peers(self) -> tuple[Peer, ...]:
        with self._lock:
            return (self._manager,) if self._manager is not None else ()

    def contains(self, node_id: str) -> bool:
        with self._lock:
            return self._manager is not None and node_id == self._manager.node_id

    def __len__(self) -> int:
        with self._lock:
            return 1 if self._manager is not None else 0

    def get_manager(self) -> Peer | None:
        """Return the manager peer, or None if unassigned."""
        with self._lock:
            return self._manager

    def set_manager(self, peer: Peer) -> None:
        """Explicitly set or replace the local manager."""
        self._validate_manager(peer)
        with self._lock:
            self._manager = peer

    def clear_manager(self) -> None:
        """Clear the local manager assignment."""
        with self._lock:
            self._manager = None

    def claim_manager(
        self, peer: Peer
    ) -> Literal["accepted", "already_assigned", "refused"]:
        """Atomically claim an unassigned worker without replacing its manager."""
        self._validate_manager(peer)
        with self._lock:
            if self._manager is None:
                self._manager = peer
                return "accepted"
            if self._manager.node_id == peer.node_id:
                if self._manager != peer:
                    raise ValueError(f"Conflicting peer data for node ID {peer.node_id}")
                return "already_assigned"
            return "refused"
