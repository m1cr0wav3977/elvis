import configparser
import json
from http.client import HTTPException, HTTPResponse
from ipaddress import ip_address
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from flask import jsonify, request

from elvis_nodes.dispatch import (
    OrderDispatch,
    OrderDispatchQueue,
    WorkerOrderStatus,
    WorkerSelection,
)
from elvis_nodes.node import Node
from elvis_nodes.order import JSONValue, Order
from elvis_nodes.peer import Peer
from elvis_nodes.peer_list import ManagerPeerList


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(
        self, req, fp, code, msg, headers, new_url
    ) -> None:
        return None


class Manager(Node):
    """Issues orders and tracks worker/peer manager acknowledgement (herder-facing node).

    A manager is the herder's point of contact: it accepts commands from a
    human operator and coordinates a set of workers, but does not perform
    actions itself. It keeps two peer collections:

    - ``managers``: IPs of up to three other manager nodes.
    - ``workers``: IPs of the worker nodes this manager directly oversees.
    """

    node_type = "manager"

    def __init__(self, config: configparser.ConfigParser) -> None:
        self.peer_list = ManagerPeerList(
            own_address=config["node"].get("ip", ""),
        )
        self.dispatch_queue = OrderDispatchQueue()
        super().__init__(config)
        self.logger.info("Manager node initialized.")

    @property
    def managers(self) -> list[str]:
        return [peer.ip_address for peer in self.peer_list.get_managers()]

    @property
    def workers(self) -> list[str]:
        return [peer.ip_address for peer in self.peer_list.get_workers()]

    def plan_dispatch(
        self, order: Order, selection: WorkerSelection
    ) -> OrderDispatch:
        """Snapshot selected workers for an order already in the manager queue."""
        if self.order_queue.get(order.order_id) is not order:
            raise ValueError("Dispatch order must be queued on this manager")
        return self.dispatch_queue.create_dispatch(
            order.order_id,
            selection,
            self.peer_list.get_workers(),
        )

    def register_routes(self):
        super().register_routes()
        self.app.add_url_rule(
            "/status",
            view_func=self.status,
            methods=["GET"]
        )
        self.app.add_url_rule(
            "/peers/managers",
            view_func=self.add_peer_manager,
            methods=["POST"]
        )
        self.app.add_url_rule(
            "/workers/assign",
            view_func=self.assign_workers,
            methods=["POST"]
        )
        self.app.add_url_rule(
            "/orders/dispatch",
            view_func=self.dispatch_order,
            methods=["POST"]
        )
        self.app.add_url_rule(
            "/orders/<order_id>/dispatch",
            view_func=self.get_dispatch,
            methods=["GET"]
        )
        self.app.add_url_rule(
            "/orders/<order_id>/feedback",
            view_func=self.receive_order_feedback,
            methods=["POST"]
        )

    def status(self):
        return jsonify({
            **self.node_info(),
            "managers": self.managers,
            "workers": self.workers,
        })

    def add_peer_manager(self):
        _, auth_error = self._authorize("operator", "manager peer registration unavailable")
        if auth_error is not None:
            return auth_error

        try:
            manager = Peer.manager_from_data(request.get_json(silent=True))
        except ValueError:
            return jsonify({"error": "invalid manager peer"}), 400
        if manager.node_id == self.node_id:
            return jsonify({"error": "manager peer conflict"}), 409
        try:
            self.peer_list.add_manager(manager)
        except ValueError:
            return jsonify({"error": "manager peer conflict"}), 409
        self.logger.info(
            "Registered peer manager %s at %s",
            manager.node_id,
            manager.ip_address,
        )
        return jsonify({"status": "registered"}), 200

    def assign_workers(self):
        _, auth_error = self._authorize("operator", "worker assignment unavailable")
        if auth_error is not None:
            return auth_error

        data = request.get_json(silent=True)
        if (
            not isinstance(data, dict)
            or set(data) != {"workers"}
            or not isinstance(data["workers"], list)
            or not data["workers"]
        ):
            return jsonify({"error": "invalid worker list"}), 400

        addresses = []
        for address in data["workers"]:
            if not isinstance(address, str):
                return jsonify({"error": "invalid worker list"}), 400
            try:
                addresses.append(str(ip_address(address)))
            except ValueError:
                return jsonify({"error": "invalid worker list"}), 400

        results = [
            {"ip_address": address, "status": self._assign_worker(address)}
            for address in addresses
        ]
        return jsonify({"results": results}), 200

    def _assign_worker(self, address: str) -> str:
        try:
            info_status, info = self._request_worker(address, "/info")
            if (
                info_status != 200
                or not isinstance(info, dict)
                or info.get("node_type") != "worker"
                or not isinstance(info.get("node_id"), str)
                or not info["node_id"].strip()
                or info["node_id"] != info["node_id"].strip()
            ):
                return "unconfirmed"

            worker = Peer(info["node_id"], address, "worker")
            if not self.credentials.trusts(worker.node_id, "worker"):
                return "refused"
            if any(
                peer.node_id == worker.node_id and peer != worker
                for peer in self.peer_list.get_peers()
            ):
                return "unconfirmed"

            try:
                manager = Peer(
                    self.node_id,
                    self.static_ip or self.get_ip_address(),
                    "manager",
                )
            except ValueError:
                return "unconfirmed"
            status, response = self._request_worker(
                address,
                "/manager/claim",
                {
                    "node_id": manager.node_id,
                    "ip_address": manager.ip_address,
                    "node_type": manager.node_type,
                },
            )
        except (OSError, HTTPException):
            return "unconfirmed"

        if status == 403 or (
            status == 409 and isinstance(response, dict) and response.get("status") == "refused"
        ):
            return "refused"
        if status != 200 or not isinstance(response, dict):
            return "unconfirmed"
        result = response.get("status")
        if not isinstance(result, str) or result not in {
            "accepted",
            "already_assigned",
        }:
            return "unconfirmed"

        try:
            self.peer_list.add_worker(worker)
        except ValueError:
            return "unconfirmed"
        self.logger.info(
            "Worker %s at %s assigned to manager %s (%s)",
            worker.node_id,
            worker.ip_address,
            self.node_id,
            result,
        )
        return result

    def dispatch_order(self):
        _, auth_error = self._authorize("operator", "order dispatch unavailable")
        if auth_error is not None:
            return auth_error

        data = request.get_json(silent=True)
        if (
            not isinstance(data, dict)
            or set(data) - {
                "origin_node_id",
                "kind",
                "payload",
                "order_id",
                "target",
            }
            or not {"kind", "payload", "target"} <= set(data)
            or (
                "origin_node_id" in data
                and data["origin_node_id"] != self.node_id
            )
        ):
            return jsonify({"error": "invalid order dispatch"}), 400
        try:
            selection = WorkerSelection.from_data(data["target"])
            order_data = {
                "origin_node_id": self.node_id,
                "kind": data["kind"],
                "payload": data["payload"],
            }
            if "order_id" in data:
                order_data["order_id"] = data["order_id"]
            order = self._parse_order(order_data)
        except ValueError:
            return jsonify({"error": "invalid order dispatch"}), 400

        try:
            queued_order, _ = self.order_queue.enqueue_idempotent(order)
        except ValueError:
            return jsonify({"error": "conflicting order"}), 409

        try:
            dispatch = self.dispatch_queue.get_or_create_dispatch(
                queued_order.order_id,
                selection,
                self.peer_list.get_workers(),
            )
        except ValueError:
            return jsonify({"error": "conflicting dispatch"}), 409

        self._forward_order(queued_order, dispatch)
        return jsonify(self._dispatch_data(dispatch.order_id)), 202

    def _forward_order(self, order: Order, dispatch: OrderDispatch) -> None:
        for recipient in dispatch.recipients:
            if recipient.status not in {
                WorkerOrderStatus.PENDING,
                WorkerOrderStatus.UNCONFIRMED,
            }:
                continue
            try:
                status, response = self._request_worker(
                    recipient.worker.ip_address,
                    "/orders",
                    {
                        "origin_node_id": order.origin_node_id,
                        "order_id": order.order_id,
                        "kind": order.kind.value,
                        "payload": order.payload,
                    },
                )
            except (OSError, HTTPException):
                self.dispatch_queue.update_worker_status(
                    order.order_id,
                    recipient.worker.node_id,
                    WorkerOrderStatus.UNCONFIRMED,
                )
                continue

            if (
                status in {200, 202}
                and isinstance(response, dict)
                and response.get("order_id") == order.order_id
                and isinstance(response.get("status"), str)
                and response.get("status") in {"pending", "processing", "completed"}
            ):
                worker_status = {
                    "pending": WorkerOrderStatus.ACCEPTED,
                    "processing": WorkerOrderStatus.PROCESSING,
                    "completed": WorkerOrderStatus.COMPLETED,
                }[response["status"]]
            elif 400 <= status < 500 and status != 503:
                worker_status = WorkerOrderStatus.REFUSED
            else:
                worker_status = WorkerOrderStatus.UNCONFIRMED
            self.dispatch_queue.update_worker_status(
                order.order_id,
                recipient.worker.node_id,
                worker_status,
            )
            self.logger.info(
                "Order %s dispatch to worker %s at %s: %s",
                order.order_id,
                recipient.worker.node_id,
                recipient.worker.ip_address,
                worker_status.value,
            )

    def get_dispatch(self, order_id: str):
        _, auth_error = self._authorize("operator", "dispatch listing unavailable")
        if auth_error is not None:
            return auth_error
        dispatch = self.dispatch_queue.get(order_id)
        if dispatch is None:
            return jsonify({"error": "dispatch not found"}), 404
        return jsonify(self._dispatch_data(order_id)), 200

    def receive_order_feedback(self, order_id: str):
        identity, auth_error = self._authorize("worker", "order feedback unavailable")
        if auth_error is not None:
            return auth_error

        data = request.get_json(silent=True)
        if (
            not isinstance(data, dict)
            or set(data) != {"worker_id", "status"}
            or not isinstance(data["worker_id"], str)
            or not data["worker_id"].strip()
            or not isinstance(data["status"], str)
            or data["status"] not in {"processing", "completed", "failed"}
        ):
            return jsonify({"error": "invalid order feedback"}), 400
        if (
            identity is None
            or identity.node_id != data["worker_id"]
            or not any(peer.node_id == identity.node_id for peer in self.peer_list.get_workers())
        ):
            return jsonify({"error": "forbidden"}), 403
        try:
            status = WorkerOrderStatus(data["status"])
            current = self.dispatch_queue.update_worker_status(
                order_id, data["worker_id"], status
            )
        except KeyError:
            return jsonify({"error": "dispatch recipient not found"}), 404
        except ValueError:
            return jsonify({"error": "invalid order status transition"}), 409
        self.logger.info(
            "Worker %s reported order %s status %s",
            data["worker_id"],
            order_id,
            current.value,
        )
        return jsonify({"status": current.value}), 200

    def _dispatch_data(self, order_id: str) -> dict:
        dispatch = self.dispatch_queue.get(order_id)
        if dispatch is None:
            raise RuntimeError(f"Dispatch {order_id} disappeared during response")
        return {
            "order_id": dispatch.order_id,
            "target": dispatch.selection.to_data(),
            "workers": [
                {
                    "node_id": recipient.worker.node_id,
                    "ip_address": recipient.worker.ip_address,
                    "status": recipient.status.value,
                }
                for recipient in dispatch.recipients
            ],
        }

    def _request_worker(
        self, address: str, path: str, payload: dict[str, JSONValue] | None = None
    ) -> tuple[int, object | None]:
        host = f"[{address}]" if ":" in address else address
        port = self.config["node"].getint(
            "peer_port", self.config["node"].getint("port", 8080)
        )
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Content-Type": "application/json"}
        if payload is not None:
            headers["Authorization"] = f"Bearer {self.credentials.node_token}"
        worker_request = Request(
            f"http://{host}:{port}{path}",
            data=body,
            headers=headers,
            method="POST" if payload is not None else "GET",
        )
        opener = build_opener(ProxyHandler({}), _NoRedirectHandler())
        try:
            with opener.open(worker_request, timeout=5) as response:
                return response.status, self._decode_worker_response(response)
        except HTTPError as error:
            try:
                return error.code, self._decode_worker_response(error)
            finally:
                error.close()

    @staticmethod
    def _decode_worker_response(
        response: HTTPResponse | HTTPError,
    ) -> object | None:
        try:
            return json.loads(response.read())
        except (json.JSONDecodeError, UnicodeDecodeError):
            return None