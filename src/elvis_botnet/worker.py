import configparser

from flask import jsonify

from elvis_botnet.node import Node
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

    def status(self):
        return jsonify({
            **self.node_info(),
            "manager": self.manager_ip,
        })