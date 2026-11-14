import pytest

from elvis_botnet.peer_list import ManagerPeerList, PeerList, WorkerPeerList


def test_peer_list_skeletons_are_not_connected_or_implemented():
    manager_peers = ManagerPeerList("192.0.2.1")
    worker_peers = WorkerPeerList()

    assert isinstance(manager_peers, PeerList)
    assert isinstance(worker_peers, PeerList)
    assert manager_peers.MAX_MANAGERS == 3
    with pytest.raises(NotImplementedError):
        manager_peers.add_manager("192.0.2.2")
    with pytest.raises(NotImplementedError):
        worker_peers.claim_manager("192.0.2.1")
