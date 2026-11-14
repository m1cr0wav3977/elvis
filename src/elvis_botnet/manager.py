import configparser

from flask import jsonify, request

from elvis_botnet.node import Node
from elvis_botnet.peer import Peer
from elvis_botnet.peer_list import ManagerPeerList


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
        super().__init__(config)
        self.logger.info("Manager node initialized.")

    @property
    def managers(self) -> list[str]:
        return [peer.ip_address for peer in self.peer_list.get_managers()]

    @property
    def workers(self) -> list[str]:
        return [peer.ip_address for peer in self.peer_list.get_workers()]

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