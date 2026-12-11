import configparser
import sys
import uuid

import pytest

from elvis_nodes.manager import Manager
from elvis_nodes import main
from elvis_nodes.peer import Peer
from elvis_nodes.peer_list import ManagerPeerList, WorkerPeerList
from elvis_nodes.worker import Worker


@pytest.mark.parametrize("contents", [None, "[other]\nvalue = 1\n"])
def test_main_reports_unreadable_or_missing_node_configuration(tmp_path, monkeypatch, contents):
    config = tmp_path / "node.ini"
    if contents is not None:
        config.write_text(contents)
    monkeypatch.setattr(sys, "argv", ["elvis-node", "--config", str(config)])
    message = "Could not read node configuration" if contents is None else "Missing \\[node\\] section"
    with pytest.raises(SystemExit, match=message):
        main.main()


def make_config(node_type: str) -> configparser.ConfigParser:
    config = configparser.ConfigParser()
    config["node"] = {"type": node_type}
    return config


@pytest.fixture
def manager_client():
    config = make_config("manager")
    manager = Manager(config)
    return manager, manager.app.test_client()


@pytest.fixture
def worker_client():
    config = make_config("worker")
    worker = Worker(config)
    return worker, worker.app.test_client()


def test_manager_health(manager_client):
    _, client = manager_client
    response = client.get("/health")
    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}


def test_worker_health(worker_client):
    _, client = worker_client
    response = client.get("/health")
    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}


def test_manager_info_reports_node_type_and_system_details(manager_client):
    _, client = manager_client
    body = client.get("/info").get_json()
    assert body["node_type"] == "manager"
    assert body["node_id"]
    assert body["hostname"]
    assert body["ip_address"]
    assert body["commands_received"] == 0
    assert body["commands_completed"] == 0


def test_worker_info_reports_node_type(worker_client):
    _, client = worker_client
    body = client.get("/info").get_json()
    assert body["node_type"] == "worker"


def test_node_id_is_generated_when_not_configured():
    worker = Worker(make_config("worker"))
    assert uuid.UUID(worker.node_id)


def test_node_id_honors_configured_value():
    config = make_config("worker")
    config["node"]["id"] = "fixed-node-id"
    worker = Worker(config)
    assert worker.node_id == "fixed-node-id"


def test_manager_status_includes_peer_lists(manager_client):
    _, client = manager_client
    body = client.get("/status").get_json()
    assert body["managers"] == []
    assert body["workers"] == []
    assert body["node_type"] == "manager"


def test_worker_status_includes_manager_ip(worker_client):
    _, client = worker_client
    body = client.get("/status").get_json()
    assert body["manager"] == ""
    assert body["node_type"] == "worker"


def test_nodes_own_empty_peer_lists(manager_client, worker_client):
    manager, _ = manager_client
    worker, _ = worker_client
    assert isinstance(manager.peer_list, ManagerPeerList)
    assert manager.peer_list.get_workers() == ()
    assert manager.workers == []
    manager.workers.append("192.0.2.4")
    assert manager.workers == []
    assert isinstance(worker.peer_list, WorkerPeerList)
    assert worker.peer_list.get_manager() is None
    assert worker.manager_ip == ""


def test_worker_status_preserves_empty_manager():
    worker = Worker(make_config("worker"))
    assert worker.peer_list.get_manager() is None
    assert worker.app.test_client().get("/status").get_json()["manager"] == ""


def test_status_reads_peer_list_objects(manager_client, worker_client):
    manager, manager_api = manager_client
    worker, worker_api = worker_client
    manager.peer_list = ManagerPeerList(
        "192.0.2.1",
        [Peer("manager-2", "192.0.2.2", "manager")],
        [Peer("worker-1", "192.0.2.3", "worker")],
    )
    worker.peer_list = WorkerPeerList(Peer("manager-1", "192.0.2.1", "manager"))

    manager_status = manager_api.get("/status").get_json()
    assert manager_status["managers"] == ["192.0.2.2"]
    assert manager_status["workers"] == ["192.0.2.3"]
    assert worker_api.get("/status").get_json()["manager"] == "192.0.2.1"


def test_peer_config_is_not_used():
    manager_config = make_config("manager")
    manager_config["peers"] = {"managers": "a,b,c,d", "workers": "worker"}
    worker_config = make_config("worker")
    worker_config["peers"] = {"manager": "manager"}
    assert Manager(manager_config).peer_list.get_peers() == ()
    assert Worker(worker_config).peer_list.get_manager() is None
