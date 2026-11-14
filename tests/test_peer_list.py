from dataclasses import FrozenInstanceError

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


def test_peer_list_mutations_are_not_implemented():
    manager_peers = ManagerPeerList("192.0.2.1")
    worker_peers = WorkerPeerList()

    assert isinstance(manager_peers, PeerList)
    assert isinstance(worker_peers, PeerList)
    assert manager_peers.MAX_MANAGERS == 3
    with pytest.raises(NotImplementedError):
        manager_peers.add_manager(MANAGER)
    with pytest.raises(NotImplementedError):
        worker_peers.claim_manager(MANAGER)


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
