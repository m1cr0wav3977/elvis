import configparser
from threading import Thread
from urllib.error import URLError

import pytest
from werkzeug.serving import make_server

from elvis_nodes.manager import Manager
from elvis_nodes.peer import Peer
from elvis_nodes.worker import Worker
from tests.auth_helpers import MANAGER_HEADERS, configure_auth


HEADERS = {"Authorization": "Bearer test-secret"}
MANAGER = {
    "node_id": "manager-1",
    "ip_address": "192.0.2.1",
    "node_type": "manager",
}


def make_node_config(
    node_type: str, node_id: str, address: str
) -> configparser.ConfigParser:
    config = configparser.ConfigParser()
    config["node"] = {"type": node_type, "id": node_id, "ip": address}
    configure_auth(config)
    return config


@pytest.fixture
def manager(monkeypatch):
    monkeypatch.delenv("ELVIS_ORDER_TOKEN", raising=False)
    return Manager(make_node_config("manager", "manager-1", "192.0.2.1"))


def connect_workers(manager, monkeypatch, workers):
    clients = {address: worker.app.test_client() for address, worker in workers.items()}

    def request_worker(address, path, payload=None):
        if address not in clients:
            raise URLError("worker is unavailable")
        client = clients[address]
        if payload is None:
            response = client.get(path)
        else:
            response = client.post(path, json=payload, headers=MANAGER_HEADERS)
        return response.status_code, response.get_json()

    monkeypatch.setattr(manager, "_request_worker", request_worker)


def test_assign_workers_records_only_confirmed_claims(manager, monkeypatch):
    accepted = Worker(make_node_config("worker", "worker-1", "192.0.2.2"))
    refused = Worker(make_node_config("worker", "worker-2", "192.0.2.3"))
    refused.peer_list.set_manager(Peer("manager-2", "192.0.2.4", "manager"))
    connect_workers(
        manager,
        monkeypatch,
        {
            "192.0.2.2": accepted,
            "192.0.2.3": refused,
        },
    )

    response = manager.app.test_client().post(
        "/workers/assign",
        json={"workers": ["192.0.2.2", "192.0.2.3", "192.0.2.9"]},
        headers=HEADERS,
    )

    assert response.status_code == 200
    assert response.get_json() == {
        "results": [
            {"ip_address": "192.0.2.2", "status": "accepted"},
            {"ip_address": "192.0.2.3", "status": "refused"},
            {"ip_address": "192.0.2.9", "status": "unconfirmed"},
        ]
    }
    assert accepted.peer_list.get_manager() == Peer(**MANAGER)
    assert refused.peer_list.get_manager() == Peer(
        "manager-2", "192.0.2.4", "manager"
    )
    assert manager.peer_list.get_workers() == (
        Peer("worker-1", "192.0.2.2", "worker"),
    )
    assert manager.app.test_client().get("/status").get_json()["workers"] == [
        "192.0.2.2"
    ]


def test_assign_workers_retry_is_idempotent(manager, monkeypatch):
    worker = Worker(make_node_config("worker", "worker-1", "192.0.2.2"))
    connect_workers(manager, monkeypatch, {"192.0.2.2": worker})
    client = manager.app.test_client()

    first = client.post(
        "/workers/assign", json={"workers": ["192.0.2.2"]}, headers=HEADERS
    )
    second = client.post(
        "/workers/assign", json={"workers": ["192.0.2.2"]}, headers=HEADERS
    )

    assert first.get_json()["results"][0]["status"] == "accepted"
    assert second.get_json()["results"][0]["status"] == "already_assigned"
    assert manager.peer_list.get_workers() == (
        Peer("worker-1", "192.0.2.2", "worker"),
    )


def test_assign_workers_communicates_with_worker_over_http(manager):
    worker = Worker(make_node_config("worker", "worker-1", "127.0.0.1"))
    server = make_server("127.0.0.1", 0, worker.app)
    thread = Thread(target=server.serve_forever)
    thread.start()
    manager.config["node"]["port"] = str(server.server_port)
    try:
        response = manager.app.test_client().post(
            "/workers/assign",
            json={"workers": ["127.0.0.1"]},
            headers=HEADERS,
        )
    finally:
        server.shutdown()
        thread.join()
        server.server_close()

    assert response.status_code == 200
    assert response.get_json()["results"] == [
        {"ip_address": "127.0.0.1", "status": "accepted"}
    ]
    assert worker.peer_list.get_manager() == Peer(**MANAGER)
    assert manager.peer_list.get_workers() == (
        Peer("worker-1", "127.0.0.1", "worker"),
    )


def test_worker_info_request_does_not_send_manager_token(manager, monkeypatch):
    requests = []

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b"{}"

    class Opener:
        def open(self, request, timeout):
            requests.append(request)
            return Response()

    monkeypatch.setattr("elvis_nodes.manager.build_opener", lambda *args: Opener())
    manager._request_worker("192.0.2.2", "/info")
    manager._request_worker("192.0.2.2", "/manager/claim", MANAGER)

    assert requests[0].get_header("Authorization") is None
    assert requests[1].get_header("Authorization") == "Bearer manager-secret"


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        {},
        {"workers": []},
        {"workers": ["not-an-ip"]},
        {"workers": ["192.0.2.2"], "extra": True},
        {"workers": [None]},
    ],
)
def test_assign_workers_rejects_invalid_input(manager, payload):
    response = manager.app.test_client().post(
        "/workers/assign", json=payload, headers=HEADERS
    )
    assert response.status_code == 400
    assert response.get_json() == {"error": "invalid worker list"}
    assert manager.peer_list.get_workers() == ()


def test_assign_workers_requires_authentication(manager):
    client = manager.app.test_client()
    for headers in ({}, {"Authorization": "******"}):
        response = client.post(
            "/workers/assign", json={"workers": ["192.0.2.2"]}, headers=headers
        )
        assert response.status_code == 401
        assert response.get_json() == {"error": "invalid authorization"}


def test_assign_workers_unavailable_without_token(monkeypatch):
    monkeypatch.delenv("ELVIS_ORDER_TOKEN", raising=False)
    config = configparser.ConfigParser()
    config["node"] = {"type": "manager", "id": "manager-1", "ip": "192.0.2.1"}
    manager = Manager(config)

    response = manager.app.test_client().post(
        "/workers/assign",
        json={"workers": ["192.0.2.2"]},
        headers=HEADERS,
    )

    assert response.status_code == 503
    assert response.get_json() == {"error": "worker assignment unavailable"}
    assert manager.peer_list.get_workers() == ()


def test_assignment_route_is_not_registered_on_worker():
    worker = Worker(make_node_config("worker", "worker-1", "192.0.2.2"))
    response = worker.app.test_client().post(
        "/workers/assign", json={"workers": ["192.0.2.3"]}
    )
    assert response.status_code == 404
