from dataclasses import FrozenInstanceError
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from elvis_botnet.peer import Peer
from elvis_botnet.peer_list import ManagerPeerList, PeerList, WorkerPeerList


MANAGER = Peer("manager-2", "192.0.2.2", "manager")
WORKER = Peer("worker-1", "192.0.2.3", "worker")


def test_peer_is_immutable_and_normalizes_ip():
    peer = Peer("manager-2", "2001:0db8::1", "manager")
    assert peer.ip_address == "2001:db8::1"
    with pytest.raises(FrozenInstanceError):
        peer.node_id = "other"


@pytest.mark.parametrize("node_id", ["", " ", " padded "])
def test_peer_rejects_invalid_node_ids(node_id):
    with pytest.raises(ValueError, match="node ID"):
        Peer(node_id, "192.0.2.2", "manager")


@pytest.mark.parametrize("address", ["", " ", "invalid"])
def test_peer_rejects_invalid_ip_addresses(address):
    with pytest.raises(ValueError, match="IP address"):
        Peer("manager-2", address, "manager")


def test_peer_rejects_invalid_role():
    with pytest.raises(ValueError, match="type"):
        Peer("other", "192.0.2.2", "other")  # type: ignore[arg-type]


def test_peer_list_classes_share_base_interface():
    manager_peers = ManagerPeerList("192.0.2.1")
    worker_peers = WorkerPeerList()

    assert isinstance(manager_peers, PeerList)
    assert isinstance(worker_peers, PeerList)
    assert manager_peers.MAX_MANAGERS == 3
    with pytest.raises(TypeError):
        PeerList()


def test_manager_peer_list_reads_deduplicated_snapshots():
    peers = ManagerPeerList("192.0.2.1", [MANAGER, MANAGER], [WORKER])
    assert peers.get_managers() == (MANAGER,)
    assert peers.get_workers() == (WORKER,)
    assert peers.get_peers() == (MANAGER, WORKER)
    assert peers.contains("worker-1")
    assert not peers.contains("missing")
    assert len(peers) == 2


def test_manager_peer_list_enforces_initial_capacity_and_self_exclusion():
    managers = [Peer(str(i), f"192.0.2.{i}", "manager") for i in range(2, 6)]
    assert len(ManagerPeerList("192.0.2.1", managers[:3]).get_managers()) == 3
    with pytest.raises(ValueError, match="at most three"):
        ManagerPeerList("192.0.2.1", managers)
    with pytest.raises(ValueError, match="itself"):
        ManagerPeerList("192.0.2.2", [MANAGER])
    with pytest.raises(ValueError, match="itself"):
        ManagerPeerList("2001:0db8::1", [Peer("self", "2001:db8::1", "manager")])
    with pytest.raises(ValueError):
        ManagerPeerList("not-an-ip")


def test_peer_list_rejects_wrong_roles_and_conflicting_ids():
    with pytest.raises(ValueError, match="manager peer"):
        ManagerPeerList("192.0.2.1", [WORKER])
    with pytest.raises(ValueError, match="worker peer"):
        ManagerPeerList("192.0.2.1", workers=[MANAGER])
    with pytest.raises(ValueError, match="manager peer"):
        WorkerPeerList(WORKER)
    with pytest.raises(ValueError, match="Conflicting"):
        ManagerPeerList(
            "192.0.2.1",
            [MANAGER, Peer(MANAGER.node_id, "192.0.2.4", "manager")],
        )
    with pytest.raises(ValueError, match="Conflicting"):
        ManagerPeerList(
            "192.0.2.1", [MANAGER], [Peer(MANAGER.node_id, "192.0.2.5", "worker")]
        )


def test_distinct_peers_can_share_an_ip():
    other = Peer("manager-3", MANAGER.ip_address, "manager")
    peers = ManagerPeerList("192.0.2.1", [MANAGER, other])
    assert peers.get_peers() == (MANAGER, other)
    assert len(peers) == 2


def test_worker_peer_list_reads_assigned_and_empty_manager():
    assigned = WorkerPeerList(MANAGER)
    unassigned = WorkerPeerList()
    assert assigned.get_manager() == MANAGER
    assert assigned.get_peers() == (MANAGER,)
    assert assigned.contains("manager-2")
    assert not assigned.contains("missing")
    assert len(assigned) == 1
    assert unassigned.get_peers() == ()
    assert unassigned.get_manager() is None
    assert not unassigned.contains("manager-2")
    assert len(unassigned) == 0


def test_manager_mutations_enforce_limits_and_preserve_snapshots():
    peers = ManagerPeerList("192.0.2.1")
    managers = [Peer(str(i), f"192.0.2.{i}", "manager") for i in range(2, 6)]
    for peer in managers[:3]:
        peers.add_manager(peer)
    snapshot = peers.get_managers()
    peers.add_manager(managers[0])
    with pytest.raises(ValueError, match="at most three"):
        peers.add_manager(managers[3])
    assert peers.get_managers() == snapshot

    workers = [Peer(f"worker-{i}", f"198.51.100.{i}", "worker") for i in range(1, 21)]
    for worker in workers:
        peers.add_worker(worker)
    peers.add_worker(workers[0])
    assert peers.get_workers() == tuple(workers)
    assert len(peers) == 23

    peers.remove_manager(managers[1].node_id)
    peers.add_manager(managers[3])
    peers.remove_worker(workers[0].node_id)
    assert snapshot == tuple(managers[:3])
    assert peers.get_managers() == (managers[0], managers[2], managers[3])
    assert not peers.contains(workers[0].node_id)
    with pytest.raises(KeyError):
        peers.remove_worker(workers[0].node_id)
    with pytest.raises(KeyError):
        peers.remove_manager(workers[1].node_id)
    assert len(peers) == 22


def test_manager_mutations_reject_invalid_peers_without_changing_state():
    peers = ManagerPeerList("192.0.2.1", [MANAGER], [WORKER])
    snapshot = peers.get_peers()
    with pytest.raises(ValueError, match="manager peer"):
        peers.add_manager(WORKER)
    with pytest.raises(ValueError, match="worker peer"):
        peers.add_worker(MANAGER)
    with pytest.raises(ValueError, match="itself"):
        peers.add_manager(Peer("self", "192.0.2.1", "manager"))
    with pytest.raises(ValueError, match="Conflicting"):
        peers.add_manager(Peer(MANAGER.node_id, "192.0.2.4", "manager"))
    with pytest.raises(ValueError, match="Conflicting"):
        peers.add_worker(Peer(MANAGER.node_id, "192.0.2.4", "worker"))
    assert peers.get_peers() == snapshot


def test_worker_claim_and_explicit_replacement():
    peers = WorkerPeerList()
    other = Peer("manager-3", "192.0.2.4", "manager")
    assert peers.claim_manager(MANAGER) == "accepted"
    snapshot = peers.get_peers()
    assert peers.claim_manager(MANAGER) == "already_assigned"
    assert peers.claim_manager(other) == "refused"
    with pytest.raises(ValueError, match="Conflicting"):
        peers.claim_manager(Peer(MANAGER.node_id, "192.0.2.5", "manager"))
    assert peers.get_manager() == MANAGER
    with pytest.raises(ValueError, match="manager peer"):
        peers.set_manager(WORKER)
    with pytest.raises(ValueError, match="manager peer"):
        peers.claim_manager(WORKER)
    assert peers.get_manager() == MANAGER
    peers.set_manager(other)
    assert peers.get_manager() == other
    assert snapshot == (MANAGER,)
    peers.clear_manager()
    peers.clear_manager()
    assert peers.get_manager() is None
    assert peers.claim_manager(MANAGER) == "accepted"


def test_concurrent_worker_claims_have_one_winner():
    peers = WorkerPeerList()
    managers = [Peer(f"manager-{i}", f"192.0.2.{i}", "manager") for i in range(1, 21)]
    barrier = Barrier(len(managers))

    def claim(peer):
        barrier.wait()
        return peer, peers.claim_manager(peer)

    with ThreadPoolExecutor(max_workers=len(managers)) as executor:
        results = list(executor.map(claim, managers))
    winners = [peer for peer, result in results if result == "accepted"]
    assert len(winners) == 1
    assert sum(result == "refused" for _, result in results) == len(managers) - 1
    assert peers.get_manager() == winners[0]


def test_concurrent_manager_additions_respect_limit():
    peers = ManagerPeerList("192.0.2.1")
    managers = [Peer(str(i), f"192.0.2.{i}", "manager") for i in range(2, 12)]
    barrier = Barrier(len(managers))

    def add(peer):
        barrier.wait()
        try:
            peers.add_manager(peer)
        except ValueError as exc:
            assert "at most three" in str(exc)
            return False
        return True

    with ThreadPoolExecutor(max_workers=len(managers)) as executor:
        results = list(executor.map(add, managers))
    assert sum(results) == 3
    assert len(peers.get_managers()) == 3
