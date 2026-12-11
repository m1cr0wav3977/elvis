import configparser

import pytest

from elvis_nodes.dispatch import WorkerSelection
from elvis_nodes.manager import Manager
from elvis_nodes.order import Order, OrderType
from elvis_nodes.peer import Peer
from elvis_nodes.worker import Worker
from tests.auth_helpers import (
    MANAGER_HEADERS,
    OPERATOR_HEADERS,
    WORKER_HEADERS,
    configure_auth,
)


MANAGER = {"node_id": "manager-1", "ip_address": "192.0.2.1", "node_type": "manager"}
ORDER = {"origin_node_id": "manager-1", "kind": "execute", "payload": {"command": "echo"}}


def configured_node(node_type):
    config = configparser.ConfigParser()
    config["node"] = {"type": node_type, "id": f"{node_type}-1"}
    configure_auth(config)
    return config


def test_worker_claim_authenticates_identity_and_approved_manager():
    worker = Worker(configured_node("worker"))
    client = worker.app.test_client()
    other_manager = {"Authorization": "Bearer manager-2-secret"}
    assert client.post("/manager/claim", json=MANAGER, headers=other_manager).status_code == 403
    assert client.post(
        "/manager/claim", json={**MANAGER, "node_id": "manager-2"}, headers=MANAGER_HEADERS
    ).status_code == 403
    assert worker.peer_list.get_manager() is None
    assert client.post("/manager/claim", json=MANAGER, headers=MANAGER_HEADERS).status_code == 200
    assert client.post("/manager/claim", json=MANAGER, headers=MANAGER_HEADERS).status_code == 200

    restarted = Worker(configured_node("worker"))
    assert restarted.app.test_client().post(
        "/manager/claim", json=MANAGER, headers=other_manager
    ).status_code == 403
    assert restarted.app.test_client().post(
        "/manager/claim", json=MANAGER, headers=MANAGER_HEADERS
    ).status_code == 200


def test_worker_orders_require_assigned_manager_and_matching_origin():
    worker = Worker(configured_node("worker"))
    client = worker.app.test_client()
    assert client.post("/orders", json=ORDER, headers=MANAGER_HEADERS).status_code == 403
    assert client.post("/manager/claim", json=MANAGER, headers=MANAGER_HEADERS).status_code == 200
    assert client.post("/orders", json=ORDER, headers=OPERATOR_HEADERS).status_code == 403
    assert client.post(
        "/orders", json=ORDER, headers={"Authorization": "Bearer manager-2-secret"}
    ).status_code == 403
    assert client.post(
        "/orders", json={**ORDER, "origin_node_id": "manager-2"}, headers=MANAGER_HEADERS
    ).status_code == 403
    assert len(worker.order_queue) == 0
    assert client.post("/orders", json=ORDER, headers=MANAGER_HEADERS).status_code == 202
    assert client.get("/orders", headers=MANAGER_HEADERS).status_code == 403
    assert client.get("/orders", headers=OPERATOR_HEADERS).status_code == 200


def test_manager_requires_operator_for_admin_routes():
    manager = Manager(configured_node("manager"))
    client = manager.app.test_client()
    assert client.post("/workers/assign", json={"workers": ["192.0.2.2"]}).status_code == 401
    assert client.post(
        "/workers/assign", json={"workers": ["192.0.2.2"]}, headers=WORKER_HEADERS
    ).status_code == 403
    assert client.post("/orders", json=ORDER, headers=WORKER_HEADERS).status_code == 403
    assert client.post("/orders", json=ORDER, headers=OPERATOR_HEADERS).status_code == 202


def test_manager_refuses_to_claim_an_untrusted_worker(monkeypatch):
    manager = Manager(configured_node("manager"))
    calls = []

    def request_worker(address, path, payload=None):
        calls.append(path)
        return 200, {"node_id": "untrusted", "node_type": "worker"}

    monkeypatch.setattr(manager, "_request_worker", request_worker)
    response = manager.app.test_client().post(
        "/workers/assign", json={"workers": ["192.0.2.2"]}, headers=OPERATOR_HEADERS
    )
    assert response.get_json()["results"][0]["status"] == "refused"
    assert calls == ["/info"]
    assert manager.peer_list.get_workers() == ()


@pytest.mark.parametrize("authorization", ["Bearer \u00e9", "Basic test-secret", "Bearer "])
def test_malformed_authorization_is_rejected(authorization):
    manager = Manager(configured_node("manager"))
    response = manager.app.test_client().get(
        "/orders", headers={"Authorization": authorization}
    )
    assert response.status_code == 401


def test_feedback_requires_matching_assigned_selected_worker():
    manager = Manager(configured_node("manager"))
    manager.peer_list.add_worker(Peer("worker-1", "192.0.2.2", "worker"))
    order = Order("manager-1", OrderType.EXECUTE, {"command": "echo"}, order_id="order-1")
    manager.order_queue.enqueue(order)
    manager.plan_dispatch(order, WorkerSelection.all_workers())
    client = manager.app.test_client()
    feedback = {"worker_id": "worker-1", "status": "processing"}
    url = "/orders/order-1/feedback"
    assert client.post(url, json=feedback, headers=OPERATOR_HEADERS).status_code == 403
    assert client.post(
        url, json=feedback, headers={"Authorization": "Bearer worker-2-secret"}
    ).status_code == 403
    assert client.post(
        url, json={**feedback, "worker_id": "worker-2"}, headers=WORKER_HEADERS
    ).status_code == 403
    manager.peer_list.add_worker(Peer("worker-2", "192.0.2.3", "worker"))
    assert client.post(
        url, json={"worker_id": "worker-2", "status": "processing"},
        headers={"Authorization": "Bearer worker-2-secret"},
    ).status_code == 404
    assert client.post(url, json=feedback, headers=WORKER_HEADERS).status_code == 200


@pytest.mark.parametrize("problem", ["duplicate", "missing", "unknown-role", "untrusted-manager"])
def test_incomplete_or_ambiguous_credentials_fail_closed(problem):
    config = configured_node("worker")
    if problem == "duplicate":
        config["trusted:operator"]["token"] = config["trusted:manager-1"]["token"]
    elif problem == "missing":
        config["auth"]["node_token"] = ""
    elif problem == "unknown-role":
        config["trusted:operator"]["role"] = "admin"
    else:
        config["auth"]["approved_manager"] = "manager-unknown"
    with pytest.raises(ValueError):
        Worker(config)


def test_legacy_shared_token_configuration_is_not_accepted():
    config = configparser.ConfigParser()
    config["node"] = {"type": "manager", "id": "manager-1"}
    config["auth"] = {"order_token": "old-shared-token"}
    with pytest.raises(ValueError):
        Manager(config)


def test_tokens_containing_percent_are_not_interpolated():
    config = configured_node("manager")
    config.read_string("[trusted:operator]\nrole = operator\ntoken = operator%secret\n")
    manager = Manager(config)
    response = manager.app.test_client().get(
        "/orders", headers={"Authorization": "Bearer operator%secret"}
    )
    assert response.status_code == 200
