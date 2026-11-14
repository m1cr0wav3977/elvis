import configparser

from flask import jsonify, request

from elvis_botnet.node import Node
from elvis_botnet.peer import Peer
from elvis_botnet.peer_list import WorkerPeerList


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
        auth_error = self._order_authorization_error(
            "manager claim unavailable", "invalid authorization"
        )
        if auth_error is not None:
            return auth_error

        try:
            manager = Peer.manager_from_data(request.get_json(silent=True))
        except ValueError:
            return jsonify({"error": "invalid manager peer"}), 400

        try:
            result = self.peer_list.claim_manager(manager)
        except ValueError:
            return jsonify({"error": "conflicting manager peer"}), 409
        if result == "refused":
            return jsonify({"status": result}), 409
        return jsonify({"status": result}), 200