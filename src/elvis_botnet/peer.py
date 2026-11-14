"""Value object describing a node known to another node."""

from dataclasses import dataclass
from ipaddress import ip_address
from typing import Literal


@dataclass(frozen=True)
class Peer:
    """A peer's claimed identity, network address, and role."""

    node_id: str
    ip_address: str
    node_type: Literal["manager", "worker"]

    def __post_init__(self) -> None:
        if not isinstance(self.node_id, str) or not self.node_id.strip():
            raise ValueError("Peer node ID must not be empty")
        if self.node_id != self.node_id.strip():
            raise ValueError("Peer node ID must not have surrounding whitespace")
        if not isinstance(self.ip_address, str):
            raise ValueError("Peer IP address must be a string")
        try:
            address = ip_address(self.ip_address)
        except ValueError as exc:
            raise ValueError("Peer IP address must be a valid IP address") from exc
        object.__setattr__(self, "ip_address", str(address))
        if self.node_type not in ("manager", "worker"):
            raise ValueError("Peer type must be manager or worker")
