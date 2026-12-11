import configparser
import logging
import platform
import socket
from threading import Lock
import uuid
from datetime import datetime, timezone
from urllib.parse import urlsplit

from flask import Flask, jsonify, request

from elvis_nodes.auth import Credentials, Identity, Role
from elvis_nodes.order import JSONValue, Order, OrderType
from elvis_nodes.orderqueue import OrderQueue


class Node:
    """Common base for manager and worker nodes.

    Wraps a Flask app exposing the HTTP surface shared by every node type
    (health check, self-reported system info) and the bookkeeping every
    node needs regardless of role: a stable identity (``node_id``), a
    configured static IP for the peer table, and counters for commands
    received/completed. Subclasses (``Manager``, ``Worker``) add their own
    routes and peer-tracking state on top of this.
    """

    node_type = "node"

    def __init__(self, config: configparser.ConfigParser) -> None:
        self.config = config
        self.logger = logging.getLogger(__name__)
        self.hostname = socket.gethostname()
        self.static_ip = config["node"].get("ip", "")
        # Fall back to a freshly generated GUID if the config doesn't pin one down.
        self.node_id = config["node"].get("id") or str(uuid.uuid4())
        self.started_at = datetime.now(timezone.utc)
        self.commands_received = 0
        self.commands_completed = 0
        self.order_queue = OrderQueue()
        self._order_processing_lock = Lock()
        self.credentials = Credentials(config, self.node_type)

        self.app = Flask(__name__)
        self.register_routes()

    def process_pending_orders(self) -> int:
        """Drain pending orders by logging what would happen; perform no action."""
        with self._order_processing_lock:
            orders = self.order_queue.take_pending_batch()
            self.commands_received += len(orders)
        for order in orders:
            self.order_status_changed(order)
            self.logger.info("Order %s is processing", order.order_id)
            self.logger.info(
                "Dry run: would process order %s of kind %s from node %s",
                order.order_id,
                order.kind.value,
                order.origin_node_id,
            )
            with self._order_processing_lock:
                self.order_queue.mark_completed(order)
                self.commands_completed += 1
            self.order_status_changed(order)
            self.logger.info("Order %s completed (dry run)", order.order_id)
        return len(orders)

    def order_status_changed(self, order: Order) -> None:
        """Hook for subclasses that need to report order lifecycle changes."""

    def register_routes(self):
        self.app.add_url_rule(
            "/health",
            view_func=self.health,
            methods=["GET"]
        )
        self.app.add_url_rule(
            "/info",
            view_func=self.info,
            methods=["GET"]
        )
        self.app.add_url_rule(
            "/orders",
            view_func=self.receive_order,
            methods=["POST"]
        )
        self.app.add_url_rule(
            "/orders",
            view_func=self.list_orders,
            methods=["GET"]
        )

    def health(self):
        return jsonify({"status": "ok"})

    def info(self):
        return jsonify(self.node_info())

    def list_orders(self):
        _, auth_error = self._authorize("operator", "order listing unavailable")
        if auth_error is not None:
            return auth_error

        with self._order_processing_lock:
            orders = self.order_queue.active_orders()
            return jsonify({
                "orders": [
                    {
                        "order_id": order.order_id,
                        "origin_node_id": order.origin_node_id,
                        "kind": order.kind.value,
                        "payload": order.payload,
                        "created_at": order.created_at.isoformat(),
                        "status": order.status.value,
                    }
                    for order in orders
                ]
            })

    def receive_order(self):
        role: Role = "manager" if self.node_type == "worker" else "operator"
        identity, auth_error = self._authorize(role, "order submission unavailable")
        if auth_error is not None:
            return auth_error

        data = request.get_json(silent=True)
        try:
            order = self._parse_order(data)
        except ValueError:
            return jsonify({"error": "invalid order"}), 400

        if identity is None or not self._may_receive_order(identity, order):
            return jsonify({"error": "forbidden"}), 403

        try:
            order, inserted = self.order_queue.enqueue_idempotent(order)
        except ValueError:
            return jsonify({"error": "conflicting order"}), 409

        status_code = 202 if inserted else 200
        return jsonify({"order_id": order.order_id, "status": order.status.value}), status_code

    @staticmethod
    def _parse_order(data: object) -> Order:
        if not isinstance(data, dict):
            raise ValueError("Invalid order")
        if set(data) - {"origin_node_id", "kind", "payload", "order_id"}:
            raise ValueError("Invalid order")

        origin_node_id = data.get("origin_node_id")
        kind_value = data.get("kind")
        payload = data.get("payload")
        order_id = data.get("order_id")
        if (
            not isinstance(origin_node_id, str)
            or not origin_node_id.strip()
            or not isinstance(kind_value, str)
            or not isinstance(payload, dict)
            or (
                "order_id" in data
                and (not isinstance(order_id, str) or not order_id.strip())
            )
        ):
            raise ValueError("Invalid order")

        try:
            kind = OrderType(kind_value)
        except ValueError:
            raise ValueError("Invalid order") from None

        if not Node._valid_order_payload(kind, payload):
            raise ValueError("Invalid order")

        if "order_id" in data:
            return Order(
                origin_node_id=origin_node_id,
                kind=kind,
                payload=payload,
                order_id=order_id,
            )
        return Order(
            origin_node_id=origin_node_id,
            kind=kind,
            payload=payload,
        )

    def _authorize(self, role: Role, unavailable_message: str):
        if not self.credentials.enabled:
            return None, (jsonify({"error": unavailable_message}), 503)
        identity = self.credentials.authenticate(request.headers.get("Authorization", ""))
        if identity is None:
            return None, (jsonify({"error": "invalid authorization"}), 401)
        if identity.role != role:
            return None, (jsonify({"error": "forbidden"}), 403)
        return identity, None

    def _may_receive_order(self, identity: Identity, order: Order) -> bool:
        return identity.role == "operator"

    @staticmethod
    def _valid_order_payload(kind: OrderType, payload: dict[str, JSONValue]) -> bool:
        if kind is OrderType.EXECUTE:
            command = payload.get("command")
            arguments = payload.get("arguments", [])
            return (
                set(payload) <= {"command", "arguments"}
                and isinstance(command, str)
                and bool(command.strip())
                and isinstance(arguments, list)
                and all(isinstance(argument, str) for argument in arguments)
            )

        method = payload.get("method")
        url = payload.get("url")
        headers = payload.get("headers", {})
        try:
            parsed_url = urlsplit(url) if isinstance(url, str) else None
        except ValueError:
            return False
        return (
            set(payload) <= {"method", "url", "headers", "body"}
            and isinstance(method, str)
            and method in {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}
            and parsed_url is not None
            and parsed_url.scheme in {"http", "https"}
            and bool(parsed_url.netloc)
            and isinstance(headers, dict)
            and all(
                isinstance(name, str) and isinstance(value, str)
                for name, value in headers.items()
            )
        )

    def get_ip_address(self) -> str:
        # Route through a UDP socket (no packets sent) to find the outbound interface IP.
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.connect(("9.9.9.9", 80))
                return sock.getsockname()[0]
        except OSError:
            return socket.gethostbyname(self.hostname)

    def node_info(self) -> dict:
        return {
            "node_id": self.node_id,
            "node_type": self.node_type,
            "hostname": self.hostname,
            "ip_address": self.get_ip_address(),
            "static_ip": self.static_ip,
            "platform": platform.platform(),
            "python_version": platform.python_version(),
            "started_at": self.started_at.isoformat(),
            "commands_received": self.commands_received,
            "commands_completed": self.commands_completed,
        }

    def run(self, **kwargs):
        self.app.run(**kwargs)
