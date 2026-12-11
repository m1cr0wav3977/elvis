import configparser

import pytest

from elvis_nodes.manager import Manager
from elvis_nodes.peer import Peer
from elvis_nodes.worker import Worker
from tests.auth_helpers import MANAGER_HEADERS, configure_auth


MANAGER = {"node_id": "manager-1", "ip_address": "192.0.2.1", "node_type": "manager"}
HEADERS = MANAGER_HEADERS


@pytest.fixture
def worker(monkeypatch):
    monkeypatch.delenv("ELVIS_ORDER_TOKEN", raising=False)
    config = configparser.ConfigParser()
    config["node"] = {"type": "worker"}
    configure_auth(config)
    return Worker(config)


def test_claim_accepts_retries_and_refuses_other_managers(worker):
    client = worker.app.test_client()
    response = client.post("/manager/claim", json=MANAGER, headers=HEADERS)
    assert response.status_code == 200
    assert response.get_json() == {"status": "accepted"}
    assert worker.peer_list.get_manager() == Peer(**MANAGER)
    assert client.get("/status").get_json()["manager"] == MANAGER["ip_address"]

    response = client.post("/manager/claim", json=MANAGER, headers=HEADERS)
    assert response.status_code == 200
    assert response.get_json() == {"status": "already_assigned"}
    response = client.post(
        "/manager/claim",
        json={**MANAGER, "node_id": "manager-2", "ip_address": "192.0.2.2"},
        headers=HEADERS,
    )
    assert response.status_code == 403
    assert response.get_json() == {"error": "forbidden"}
    assert worker.peer_list.get_manager() == Peer(**MANAGER)


def test_claim_rejects_conflicting_record_for_same_id(worker):
    client = worker.app.test_client()
    client.post("/manager/claim", json=MANAGER, headers=HEADERS)
    response = client.post(
        "/manager/claim",
        json={**MANAGER, "ip_address": "192.0.2.2"},
        headers=HEADERS,
    )
    assert response.status_code == 409
    assert response.get_json() == {"error": "conflicting manager peer"}
    assert worker.peer_list.get_manager() == Peer(**MANAGER)


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        {},
        {"node_id": "m", "ip_address": "192.0.2.1"},
        {**MANAGER, "unexpected": True},
        {**MANAGER, "node_type": "worker"},
        {**MANAGER, "node_id": ""},
        {**MANAGER, "node_id": 1},
        {**MANAGER, "ip_address": "not-an-ip"},
        {**MANAGER, "ip_address": None},
    ],
)
def test_claim_rejects_invalid_requests(worker, payload):
    response = worker.app.test_client().post(
        "/manager/claim", json=payload, headers=HEADERS
    )
    assert response.status_code == 400
    assert response.get_json() == {"error": "invalid manager peer"}
    assert worker.peer_list.get_manager() is None


def test_claim_requires_shared_token(worker):
    client = worker.app.test_client()
    for headers in ({}, {"Authorization": "Bearer wrong"}):
        response = client.post("/manager/claim", json=MANAGER, headers=headers)
        assert response.status_code == 401
        assert response.get_json() == {"error": "invalid authorization"}
    assert worker.peer_list.get_manager() is None


def test_claim_is_unavailable_without_token(monkeypatch):
    monkeypatch.delenv("ELVIS_ORDER_TOKEN", raising=False)
    config = configparser.ConfigParser()
    config["node"] = {"type": "worker"}
    worker = Worker(config)
    response = worker.app.test_client().post("/manager/claim", json=MANAGER, headers=HEADERS)
    assert response.status_code == 503
    assert response.get_json() == {"error": "manager claim unavailable"}
    assert worker.peer_list.get_manager() is None


def test_claim_route_is_not_registered_on_manager():
    config = configparser.ConfigParser()
    config["node"] = {"type": "manager"}
    response = Manager(config).app.test_client().post("/manager/claim", json=MANAGER)
    assert response.status_code == 404
