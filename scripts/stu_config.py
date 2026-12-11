#!/usr/bin/env python3
"""Serialize local node configurations with Stu-specific network addresses."""

import configparser
import io
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
NAMES = ("manager1", "manager2", "manager3", "worker1", "worker2", "worker3")


def stu_configs(directory: Path) -> dict[str, str]:
    result = {}
    for index, name in enumerate(NAMES):
        path = directory / f"{name}.ini"
        config = configparser.ConfigParser()
        if not config.read(path):
            raise ValueError(f"Missing node config: {path}")
        role = "manager" if index < 3 else "worker"
        identity = f"{role}-{index % 3 + 1}"
        if config.get("node", "type", fallback="") != role or config.get("node", "id", fallback="") != identity:
            raise ValueError(f"Unexpected node identity in {path}")
        if not config.get("auth", "node_token", raw=True, fallback="").strip():
            raise ValueError(f"Missing node token in {path}")
        address = f"127.0.0.{11 + index}"
        config["node"].update({
            "ip": address, "host": address,
            "port": str(8081 + index), "peer_port": str(8084 + index if index < 3 else 8078 + index),
        })
        output = io.StringIO()
        config.write(output)
        result[f"{name}.ini"] = output.getvalue()
    path = directory / "operator.ini"
    operator = configparser.ConfigParser()
    if not operator.read(path) or not operator.get("auth", "token", raw=True, fallback="").strip():
        raise ValueError(f"Missing operator token in {path}")
    result["operator.ini"] = path.read_text()
    return result


if __name__ == "__main__":
    try:
        json.dump(stu_configs(ROOT / ".elvis-lab"), sys.stdout)
    except (OSError, ValueError, configparser.Error) as error:
        raise SystemExit(f"ERROR: {error}") from None
