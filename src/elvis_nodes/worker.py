import configparser
import json
from http.client import HTTPException, HTTPResponse
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from flask import jsonify, request

from elvis_nodes.auth import Identity
from elvis_nodes.node import Node
from elvis_nodes.order import Order
from elvis_nodes.peer import Peer
from elvis_nodes.peer_list import WorkerPeerList


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(
        self, req, fp, code, msg, headers, new_url
    ) -> None:
        return None


class Worker(Node):
    """Receives and acts on orders issued by a manager.

    A worker performs the actual tasks dispatched by its overseeing
    manager. It only tracks that single manager's IP rather than any broader
    view of the network.
    """

    node_type = "worker"

    def __init__(self, config: configparser.ConfigParser) -> None:
        self.peer_list = WorkerPeerList()
        super().__init__(config)
        self.logger.info("Worker node initialized.")

    @property
    def manager_ip(self) -> str:
        manager = self.peer_list.get_manager()
        return manager.ip_address if manager is not None else ""

    def register_routes(self):
        super().register_routes()
        self.app.add_url_rule(
            "/status",
            view_func=self.status,
            methods=["GET"]
        )
        self.app.add_url_rule(
            "/manager/claim",
            view_func=self.claim_manager,
            methods=["POST"]
        )

    def status(self):
        return jsonify({
            **self.node_info(),
            "manager": self.manager_ip,
        })

    def claim_manager(self):
        identity, auth_error = self._authorize("manager", "manager claim unavailable")
        if auth_error is not None:
            return auth_error

        try:
            manager = Peer.manager_from_data(request.get_json(silent=True))
        except ValueError:
            return jsonify({"error": "invalid manager peer"}), 400

        if (
            identity is None
            or identity.node_id != self.credentials.approved_manager
            or manager.node_id != identity.node_id
        ):
            return jsonify({"error": "forbidden"}), 403

        try:
            result = self.peer_list.claim_manager(manager)
        except ValueError:
            return jsonify({"error": "conflicting manager peer"}), 409
        if result == "refused":
            return jsonify({"status": result}), 409
        return jsonify({"status": result}), 200

    def _may_receive_order(self, identity: Identity, order: Order) -> bool:
        manager = self.peer_list.get_manager()
        return (
            identity.role == "manager"
            and manager is not None
            and identity.node_id == self.credentials.approved_manager
            and identity.node_id == manager.node_id == order.origin_node_id
        )

    def order_status_changed(self, order: Order) -> None:
        manager = self.peer_list.get_manager()
        if manager is None or order.origin_node_id != manager.node_id:
            return

        host = (
            f"[{manager.ip_address}]"
            if ":" in manager.ip_address
            else manager.ip_address
        )
        port = self.config["node"].getint(
            "peer_port", self.config["node"].getint("port", 8080)
        )
        url = (
            f"http://{host}:{port}/orders/"
            f"{quote(order.order_id, safe='')}/feedback"
        )
        payload = json.dumps(
            {
                "worker_id": self.node_id,
                "status": order.status.value,
            }
        ).encode("utf-8")
        feedback_request = Request(
            url,
            data=payload,
            headers={
                "Authorization": f"Bearer {self.credentials.node_token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        opener = build_opener(ProxyHandler({}), _NoRedirectHandler())
        try:
            with opener.open(feedback_request, timeout=5) as response:
                status, result = response.status, self._decode_feedback(response)
        except HTTPError as error:
            try:
                status, result = error.code, self._decode_feedback(error)
            finally:
                error.close()
        except (OSError, HTTPException, URLError) as error:
            self.logger.warning(
                "Could not report order %s status %s to manager %s: %s",
                order.order_id,
                order.status.value,
                manager.node_id,
                error,
            )
            return

        if status != 200 or not isinstance(result, dict):
            self.logger.warning(
                "Manager %s did not confirm order %s status %s (HTTP %s)",
                manager.node_id,
                order.order_id,
                order.status.value,
                status,
            )
            return
        if result.get("status") != order.status.value:
            self.logger.warning(
                "Manager %s reported unexpected status for order %s: %s",
                manager.node_id,
                order.order_id,
                result.get("status"),
            )

    @staticmethod
    def _decode_feedback(response: HTTPResponse | HTTPError) -> object | None:
        try:
            return json.loads(response.read())
        except (json.JSONDecodeError, UnicodeDecodeError):
            return None