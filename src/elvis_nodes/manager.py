import configparser
import json
from http.client import HTTPException, HTTPResponse
from ipaddress import ip_address
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from flask import jsonify, request

from elvis_nodes.dispatch import OrderDispatch, OrderDispatchQueue, WorkerSelection
from elvis_nodes.node import Node
from elvis_nodes.order import Order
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

    def status(self):
        return jsonify({
            **self.node_info(),
            "managers": self.managers,
            "workers": self.workers,
        })

    def add_peer_manager(self):
        auth_error = self._order_authorization_error(
            "manager peer registration unavailable", "invalid authorization"
        )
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
        return jsonify({"status": "registered"}), 200

    def assign_workers(self):
        auth_error = self._order_authorization_error(
            "worker assignment unavailable", "invalid authorization"
        )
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

        if (
            status == 409
            and isinstance(response, dict)
            and response.get("status") == "refused"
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
        return result

    def _request_worker(
        self, address: str, path: str, payload: dict[str, str] | None = None
    ) -> tuple[int, object | None]:
        host = f"[{address}]" if ":" in address else address
        port = self.config["node"].getint("port", 8080)
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        worker_request = Request(
            f"http://{host}:{port}{path}",
            data=body,
            headers={
                "Authorization": f"Bearer {self.order_token}",
                "Content-Type": "application/json",
            },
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