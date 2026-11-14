import configparser

import pytest

from elvis_nodes.dispatch import (
    OrderDispatchQueue,
    WorkerOrderStatus,
    WorkerSelection,
)
from elvis_nodes.manager import Manager
from elvis_nodes.order import Order, OrderType
from elvis_nodes.peer import Peer


WORKERS = tuple(
    Peer(f"worker-{index}", f"192.0.2.{index}", "worker")
    for index in range(1, 11)
)


def make_manager() -> Manager:
    config = configparser.ConfigParser()
    config["node"] = {"type": "manager", "id": "manager-1", "ip": "192.0.2.20"}
    return Manager(config)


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
