import configparser
from threading import Thread

import pytest
from werkzeug.serving import make_server

from elvis_nodes.dispatch import (
    OrderDispatchQueue,
    WorkerOrderStatus,
    WorkerSelection,
)
from elvis_nodes.manager import Manager
from elvis_nodes.order import Order, OrderType
from elvis_nodes.peer import Peer
from elvis_nodes.worker import Worker
from tests.auth_helpers import WORKER_HEADERS, configure_auth


WORKERS = tuple(
    Peer(f"worker-{index}", f"192.0.2.{index}", "worker")
    for index in range(1, 11)
)


def make_manager() -> Manager:
    config = configparser.ConfigParser()
    config["node"] = {"type": "manager", "id": "manager-1", "ip": "192.0.2.20"}
    configure_auth(config)
    return Manager(config)


HEADERS = {"Authorization": "Bearer test-secret"}


@pytest.mark.parametrize(
    ("percentage", "expected_count"),
    [(0, 0), (1, 1), (10, 1), (11, 2), (50, 5), (100, 10)],
)
def test_percentage_selection_rounds_up(percentage, expected_count):
    selection = WorkerSelection.percentage_of(percentage)
    selected = selection.select(WORKERS)

    assert len(selected) == expected_count
    assert set(selected).issubset(WORKERS)


def test_all_selection_keeps_the_complete_worker_snapshot():
    selection = WorkerSelection.all_workers()
    assert selection.select(WORKERS) == WORKERS


@pytest.mark.parametrize("percentage", [-1, 101, True, 50.5, "50", None])
def test_percentage_selection_rejects_invalid_values(percentage):
    with pytest.raises(ValueError):
        WorkerSelection.percentage_of(percentage)


@pytest.mark.parametrize(
    "data",
    [
        None,
        [],
        {},
        {"type": "all", "value": 20},
        {"type": "percentage"},
        {"type": "percentage", "value": 20, "extra": True},
        {"type": "unknown"},
    ],
)
def test_worker_selection_rejects_invalid_data(data):
    with pytest.raises(ValueError):
        WorkerSelection.from_data(data)


def test_worker_selection_serializes_contract():
    assert WorkerSelection.from_data({"type": "all"}).to_data() == {
        "type": "all"
    }
    assert WorkerSelection.from_data(
        {"type": "percentage", "value": 35}
    ).to_data() == {"type": "percentage", "value": 35}


def test_dispatch_queue_snapshots_recipients_and_initial_statuses():
    queue = OrderDispatchQueue()
    selection = WorkerSelection.percentage_of(20)

    dispatch = queue.create_dispatch("order-1", selection, WORKERS)

    assert dispatch == queue.get("order-1")
    assert len(dispatch.recipients) == 2
    assert all(
        recipient.status is WorkerOrderStatus.PENDING
        for recipient in dispatch.recipients
    )
    assert len({recipient.worker.node_id for recipient in dispatch.recipients}) == 2
    assert dispatch.selection == selection
    assert len(queue) == 1
    assert queue.get_dispatches() == (dispatch,)
    with pytest.raises(ValueError, match="already exists"):
        queue.create_dispatch("order-1", selection, WORKERS)


def test_dispatch_status_transitions_are_idempotent_and_cannot_regress():
    queue = OrderDispatchQueue()
    queue.create_dispatch("order-1", WorkerSelection.all_workers(), WORKERS[:1])

    assert queue.update_worker_status(
        "order-1", "worker-1", WorkerOrderStatus.ACCEPTED
    ) is WorkerOrderStatus.ACCEPTED
    assert queue.update_worker_status(
        "order-1", "worker-1", WorkerOrderStatus.PROCESSING
    ) is WorkerOrderStatus.PROCESSING
    assert queue.update_worker_status(
        "order-1", "worker-1", WorkerOrderStatus.COMPLETED
    ) is WorkerOrderStatus.COMPLETED
    assert queue.update_worker_status(
        "order-1", "worker-1", WorkerOrderStatus.ACCEPTED
    ) is WorkerOrderStatus.COMPLETED
    with pytest.raises(ValueError, match="Cannot change"):
        queue.update_worker_status(
            "order-1", "worker-1", WorkerOrderStatus.FAILED
        )


def test_dispatch_with_no_workers_records_an_empty_recipient_snapshot():
    dispatch = OrderDispatchQueue().create_dispatch(
        "order-empty", WorkerSelection.all_workers(), ()
    )
    assert dispatch.recipients == ()


def test_manager_plans_dispatch_for_its_own_queued_order():
    manager = make_manager()
    for worker in WORKERS[:4]:
        manager.peer_list.add_worker(worker)
    order = Order(
        origin_node_id=manager.node_id,
        kind=OrderType.EXECUTE,
        payload={"command": "echo"},
    )
    manager.order_queue.enqueue(order)

    dispatch = manager.plan_dispatch(
        order, WorkerSelection.percentage_of(50)
    )

    assert len(dispatch.recipients) == 2
    assert len(manager.dispatch_queue) == 1
    assert manager.order_queue.get(order.order_id) is order
    assert manager.order_queue.get(order.order_id).status.value == "pending"


def test_manager_cannot_plan_unqueued_order():
    manager = make_manager()
    order = Order(
        origin_node_id=manager.node_id,
        kind=OrderType.EXECUTE,
        payload={"command": "echo"},
    )

    with pytest.raises(ValueError, match="must be queued"):
        manager.plan_dispatch(order, WorkerSelection.all_workers())


def test_dispatch_route_forwards_order_and_receives_worker_lifecycle_feedback():
    manager = make_manager()
    worker_config = configparser.ConfigParser()
    worker_config["node"] = {"type": "worker", "id": "worker-1"}
    configure_auth(worker_config)
    worker = Worker(worker_config)
    worker.peer_list.set_manager(Peer(manager.node_id, "127.0.0.1", "manager"))
    worker_server = make_server("127.0.0.1", 0, worker.app)
    worker_thread = Thread(target=worker_server.serve_forever)
    worker_thread.start()
    manager.config["node"]["peer_port"] = str(worker_server.server_port)
    manager.peer_list.add_worker(Peer("worker-1", "127.0.0.1", "worker"))
    manager_server = make_server("127.0.0.1", 0, manager.app)
    manager_thread = Thread(target=manager_server.serve_forever)
    manager_thread.start()
    worker.config["node"]["peer_port"] = str(manager_server.server_port)

    try:
        client = manager.app.test_client()
        response = client.post(
            "/orders/dispatch",
            json={
                "order_id": "dispatch-1",
                "kind": "execute",
                "payload": {"command": "echo"},
                "target": {"type": "all"},
            },
            headers=HEADERS,
        )

        assert response.status_code == 202
        assert response.get_json()["workers"] == [
            {
                "node_id": "worker-1",
                "ip_address": "127.0.0.1",
                "status": "accepted",
            }
        ]
        received_order = worker.order_queue.get("dispatch-1")
        assert received_order is not None
        assert received_order.origin_node_id == manager.node_id

        assert worker.process_pending_orders() == 1
        status_response = client.get(
            "/orders/dispatch-1/dispatch", headers=HEADERS
        )
        assert status_response.status_code == 200
        assert status_response.get_json()["workers"][0]["status"] == "completed"
        assert manager.order_queue.get("dispatch-1").status.value == "pending"
    finally:
        manager_server.shutdown()
        manager_thread.join()
        manager_server.server_close()
        worker_server.shutdown()
        worker_thread.join()
        worker_server.server_close()


def test_dispatch_route_authentication_validation_and_empty_target():
    manager = make_manager()
    client = manager.app.test_client()

    unauthorized = client.post(
        "/orders/dispatch",
        json={
            "kind": "execute",
            "payload": {"command": "echo"},
            "target": {"type": "all"},
        },
    )
    assert unauthorized.status_code == 401

    invalid = client.post(
        "/orders/dispatch",
        json={
            "kind": "execute",
            "payload": {"command": "echo"},
            "target": {"type": "percentage", "value": True},
        },
        headers=HEADERS,
    )
    assert invalid.status_code == 400
    assert len(manager.order_queue) == 0
    assert len(manager.dispatch_queue) == 0

    response = client.post(
        "/orders/dispatch",
        json={
            "order_id": "empty-dispatch",
            "kind": "execute",
            "payload": {"command": "echo"},
            "target": {"type": "percentage", "value": 0},
        },
        headers=HEADERS,
    )
    assert response.status_code == 202
    assert response.get_json()["workers"] == []


def test_feedback_route_rejects_unknown_workers_and_unauthorized_requests():
    manager = make_manager()
    manager.peer_list.add_worker(WORKERS[0])
    order = Order(
        origin_node_id=manager.node_id,
        kind=OrderType.EXECUTE,
        payload={"command": "echo"},
        order_id="feedback-order",
    )
    manager.order_queue.enqueue(order)
    manager.plan_dispatch(order, WorkerSelection.all_workers())
    client = manager.app.test_client()

    unauthorized = client.post(
        "/orders/feedback-order/feedback",
        json={"worker_id": "worker-1", "status": "processing"},
    )
    assert unauthorized.status_code == 401

    unknown_worker = client.post(
        "/orders/feedback-order/feedback",
        json={"worker_id": "not-selected", "status": "processing"},
        headers=WORKER_HEADERS,
    )
    assert unknown_worker.status_code == 403

    accepted_feedback = client.post(
        "/orders/feedback-order/feedback",
        json={"worker_id": "worker-1", "status": "processing"},
        headers=WORKER_HEADERS,
    )
    assert accepted_feedback.status_code == 200
    completed_feedback = client.post(
        "/orders/feedback-order/feedback",
        json={"worker_id": "worker-1", "status": "completed"},
        headers=WORKER_HEADERS,
    )
    assert completed_feedback.status_code == 200
    stale_feedback = client.post(
        "/orders/feedback-order/feedback",
        json={"worker_id": "worker-1", "status": "processing"},
        headers=WORKER_HEADERS,
    )
    assert stale_feedback.status_code == 409
