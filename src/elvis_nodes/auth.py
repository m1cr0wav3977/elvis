"""Local bearer-token identities for the isolated lab."""

import configparser
import hmac
from dataclasses import dataclass
from typing import Literal


Role = Literal["operator", "manager", "worker"]


@dataclass(frozen=True)
class Identity:
    node_id: str
    role: Role


def _valid_token(token: str) -> bool:
    return bool(token) and all(33 <= ord(char) <= 126 for char in token)


class Credentials:
    def __init__(self, config: configparser.ConfigParser, node_type: str) -> None:
        sections = [section for section in config.sections() if section.startswith("trusted:")]
        auth_present = config.has_section("auth")
        self.node_token = config.get("auth", "node_token", raw=True, fallback="")
        self.approved_manager = config.get("auth", "approved_manager", fallback="")
        self._trusted: list[tuple[Identity, str]] = []

        if not auth_present and not sections:
            return
        node_id = config.get("node", "id", fallback="")
        if not node_id or node_id != node_id.strip():
            raise ValueError("A stable node ID is required for authentication")
        if not _valid_token(self.node_token) or not sections:
            raise ValueError("A node token and trusted identities are required")
        tokens = {self.node_token}
        identities: set[str] = set()
        for section in sections:
            node_id = section.removeprefix("trusted:")
            role = config.get(section, "role", fallback="")
            token = config.get(section, "token", raw=True, fallback="")
            if (
                not node_id
                or node_id != node_id.strip()
                or node_id in identities
                or node_id == config.get("node", "id")
                or role not in ("operator", "manager", "worker")
                or not _valid_token(token)
                or token in tokens
            ):
                raise ValueError(f"Invalid or duplicate trusted identity in [{section}]")
            identities.add(node_id)
            tokens.add(token)
            self._trusted.append((Identity(node_id, role), token))
        if not any(identity.role == "operator" for identity, _ in self._trusted):
            raise ValueError("An operator identity is required")
        if node_type == "worker" and not self.trusts(self.approved_manager, "manager"):
            raise ValueError("A worker must trust its approved manager")

    @property
    def enabled(self) -> bool:
        return bool(self.node_token and self._trusted)

    def trusts(self, node_id: str, role: Role) -> bool:
        return any(identity.node_id == node_id and identity.role == role
                   for identity, _ in self._trusted)

    def authenticate(self, authorization: str) -> Identity | None:
        scheme, separator, token = authorization.partition(" ")
        if not separator or scheme.lower() != "bearer" or not _valid_token(token):
            return None
        for identity, expected in self._trusted:
            if hmac.compare_digest(token, expected):
                return identity
        return None
