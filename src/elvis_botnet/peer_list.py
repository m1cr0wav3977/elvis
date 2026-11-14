"""Local peer lists for manager and worker nodes.

Mutation and worker claim operations are not implemented yet.
"""

from collections.abc import Iterable
from typing import Literal

from elvis_botnet.peer import Peer


class PeerList:
    """Common interface for inspecting a node's local peer list."""

    def get_peers(self) -> tuple[Peer, ...]:
        """Return a snapshot of all locally known peers."""
        raise NotImplementedError

    def contains(self, node_id: str) -> bool:
        """Check whether a node ID is locally known."""
        raise NotImplementedError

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
        self._own_address = own_address
        peers_by_id: dict[str, Peer] = {}
        self._managers: list[Peer] = []
        self._workers: list[Peer] = []
        for expected_type, peers, destination in (
            ("manager", managers, self._managers),
            ("worker", workers, self._workers),
        ):
            for peer in peers:
                if not isinstance(peer, Peer) or peer.node_type != expected_type:
                    raise ValueError(f"Expected a {expected_type} peer")
                existing = peers_by_id.get(peer.node_id)
                if existing is not None:
                    if existing != peer:
                        raise ValueError(f"Conflicting peer data for node ID {peer.node_id}")
                    continue
                peers_by_id[peer.node_id] = peer
                destination.append(peer)
        if own_address and any(peer.ip_address == own_address for peer in self._managers):
            raise ValueError("A manager cannot list itself as a peer manager")
        if len(self._managers) > self.MAX_MANAGERS:
            raise ValueError("A manager may know at most three peer managers")

    def get_peers(self) -> tuple[Peer, ...]:
        return tuple(self._managers + self._workers)

    def contains(self, node_id: str) -> bool:
        return any(peer.node_id == node_id for peer in self.get_peers())

    def __len__(self) -> int:
        return len(self.get_peers())

    def add_manager(self, peer: Peer) -> None:
        """Add a different manager, subject to the manager limit."""
        raise NotImplementedError

    def remove_manager(self, node_id: str) -> None:
        """Remove a known manager."""
        raise NotImplementedError

    def get_managers(self) -> tuple[Peer, ...]:
        """Return a snapshot of known managers."""
        return tuple(self._managers)

    def add_worker(self, peer: Peer) -> None:
        """Add a worker whose assignment has been confirmed."""
        raise NotImplementedError

    def remove_worker(self, node_id: str) -> None:
        """Remove an overseen worker."""
        raise NotImplementedError

    def get_workers(self) -> tuple[Peer, ...]:
        """Return a snapshot of overseen workers."""
        return tuple(self._workers)


class WorkerPeerList(PeerList):
    """Track at most one overseeing manager."""

    def __init__(self, manager: Peer | None = None) -> None:
        if manager is not None and (
            not isinstance(manager, Peer) or manager.node_type != "manager"
        ):
            raise ValueError("Expected a manager peer")
        self._manager = manager

    def get_peers(self) -> tuple[Peer, ...]:
        return (self._manager,) if self._manager is not None else ()

    def contains(self, node_id: str) -> bool:
        return self._manager is not None and node_id == self._manager.node_id

    def __len__(self) -> int:
        return len(self.get_peers())

    def get_manager(self) -> Peer | None:
        """Return the manager peer, or None if unassigned."""
        return self._manager

    def set_manager(self, peer: Peer) -> None:
        """Explicitly set or replace the local manager."""
        raise NotImplementedError

    def clear_manager(self) -> None:
        """Clear the local manager assignment."""
        raise NotImplementedError

    def claim_manager(
        self, peer: Peer
    ) -> Literal["accepted", "already_assigned", "refused"]:
        """Atomically claim an unassigned worker without replacing its manager."""
        raise NotImplementedError
