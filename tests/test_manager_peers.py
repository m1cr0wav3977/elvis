import configparser

import pytest

from elvis_nodes.manager import Manager
from elvis_nodes.peer import Peer
from elvis_nodes.worker import Worker
from tests.auth_helpers import configure_auth


HEADERS = {"Authorization": "Bearer test-secret"}
PEER = {"node_id": "manager-2", "ip_address": "192.0.2.2", "node_type": "manager"}


@pytest.fixture
def manager(monkeypatch):
    monkeypatch.delenv("ELVIS_ORDER_TOKEN", raising=False)
    config = configparser.ConfigParser()
    config["node"] = {"type": "manager", "id": "manager-1", "ip": "192.0.2.1"}
    configure_auth(config)
    return Manager(config)


def test_add_manager_peer_and_repeat_are_idempotent(manager):
    client = manager.app.test_client()
    for _ in range(2):
        response = client.post("/peers/managers", json=PEER, headers=HEADERS)
        assert response.status_code == 200
        assert response.get_json() == {"status": "registered"}
    assert manager.peer_list.get_managers() == (Peer(**PEER),)
    assert client.get("/status").get_json()["managers"] == ["192.0.2.2"]


def test_manager_peer_limit_and_conflicts(manager):
    client = manager.app.test_client()
    for number in range(2, 5):
        response = client.post(
            "/peers/managers",
            json={**PEER, "node_id": f"manager-{number}", "ip_address": f"192.0.2.{number}"},
            headers=HEADERS,
        )
        assert response.status_code == 200
    snapshot = manager.peer_list.get_managers()
    for payload in [
        {**PEER, "node_id": "manager-5", "ip_address": "192.0.2.5"},
        {**PEER, "ip_address": "192.0.2.20"},
        {**PEER, "node_id": "manager-1"},
        {**PEER, "node_id": "other", "ip_address": "192.0.2.1"},
    ]:
        response = client.post("/peers/managers", json=payload, headers=HEADERS)
        assert response.status_code == 409
        assert response.get_json() == {"error": "manager peer conflict"}
        assert manager.peer_list.get_managers() == snapshot
    assert client.post("/peers/managers", json=PEER, headers=HEADERS).status_code == 200


@pytest.mark.parametrize(
    "payload",
    [None, [], {}, {**PEER, "node_type": "worker"}, {**PEER, "node_id": ""},
     {**PEER, "ip_address": "invalid"}, {**PEER, "extra": True}],
)
def test_manager_peer_rejects_invalid_input(manager, payload):
    response = manager.app.test_client().post("/peers/managers", json=payload, headers=HEADERS)
    assert response.status_code == 400
    assert response.get_json() == {"error": "invalid manager peer"}
    assert manager.peer_list.get_managers() == ()


def test_manager_peer_requires_authentication(manager):
    client = manager.app.test_client()
    for headers in ({}, {"Authorization": "Bearer wrong"}):
        response = client.post("/peers/managers", json=PEER, headers=headers)
        assert response.status_code == 401
        assert response.get_json() == {"error": "invalid authorization"}
    assert manager.peer_list.get_managers() == ()


def test_manager_peer_unavailable_without_token(monkeypatch):
    monkeypatch.delenv("ELVIS_ORDER_TOKEN", raising=False)
    config = configparser.ConfigParser()
    config["node"] = {"type": "manager"}
    manager = Manager(config)
    response = manager.app.test_client().post("/peers/managers", json=PEER, headers=HEADERS)
    assert response.status_code == 503
    assert response.get_json() == {"error": "manager peer registration unavailable"}
    assert manager.peer_list.get_managers() == ()


def test_manager_peer_route_is_not_registered_on_worker():
    config = configparser.ConfigParser()
    config["node"] = {"type": "worker"}
    response = Worker(config).app.test_client().post("/peers/managers", json=PEER)
    assert response.status_code == 404
