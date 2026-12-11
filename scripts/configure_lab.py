#!/usr/bin/env python3
"""Provision credentials for the six-node isolated lab."""

import argparse
import configparser
import os
import secrets
import stat
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
NAMES = tuple(f"{role}{number}" for role in ("manager", "worker") for number in range(1, 4))
CONFIG_DIRECTORY = ROOT / ".elvis-lab"


def ensure(directory: Path) -> None:
    if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
        raise ValueError(f"Invalid lab configuration directory: {directory}")
    if directory.exists() and stat.S_IMODE(directory.stat().st_mode) & 0o077:
        raise ValueError(f"Lab configuration directory must be private: {directory}")
    paths = [directory / f"{name}.ini" for name in (*NAMES, "operator")]
    existing = [path for path in paths if path.exists() or path.is_symlink()]
    if not existing:
        provision(directory)
        return
    if len(existing) != len(paths):
        raise ValueError(f"Incomplete lab configuration in {directory}; existing files were not changed")

    configs = {}
    for path in paths:
        if path.is_symlink() or not path.is_file() or stat.S_IMODE(path.stat().st_mode) & 0o077:
            raise ValueError(f"Lab configuration must be a private regular file: {path}")
        config = configparser.ConfigParser(interpolation=None)
        if not config.read(path):
            raise ValueError(f"Could not read lab configuration: {path}")
        configs[path.stem] = config

    tokens = {}
    for name in NAMES:
        config = configs[name]
        role = "manager" if name.startswith("manager") else "worker"
        identity = f"{role}-{name[-1]}"
        token = config.get("auth", "node_token", fallback="")
        if (
            config.get("node", "type", fallback="") != role
            or config.get("node", "id", fallback="") != identity
            or not token
            or any(ord(char) < 33 or ord(char) > 126 for char in token)
        ):
            raise ValueError(f"Invalid node identity or token in {directory / (name + '.ini')}")
        tokens[identity] = token
    operator = configs["operator"].get("auth", "token", fallback="")
    if not operator or any(ord(char) < 33 or ord(char) > 126 for char in operator):
        raise ValueError(f"Invalid operator token in {directory / 'operator.ini'}")
    if len(set(tokens.values()) | {operator}) != len(tokens) + 1:
        raise ValueError("Lab configuration contains duplicate tokens")
    for name in NAMES:
        config = configs[name]
        role = config.get("node", "type")
        node_id = config.get("node", "id")
        trusted_tokens = {tokens[node_id]}
        for section in config.sections():
            if not section.startswith("trusted:"):
                continue
            identity = section.removeprefix("trusted:")
            trusted_role = config.get(section, "role", fallback="")
            token = config.get(section, "token", fallback="")
            if (
                not identity
                or identity != identity.strip()
                or identity == node_id
                or trusted_role not in {"operator", "manager", "worker"}
                or not token
                or any(ord(char) < 33 or ord(char) > 126 for char in token)
                or token in trusted_tokens
            ):
                raise ValueError(f"Invalid trust configuration in {directory / (name + '.ini')}")
            trusted_tokens.add(token)
        counterpart_role = "worker" if role == "manager" else "manager"
        counterpart_id = f"{counterpart_role}-{name[-1]}"
        if (
            config.get("trusted:operator", "role", fallback="") != "operator"
            or config.get("trusted:operator", "token", fallback="") != operator
            or config.get(f"trusted:{counterpart_id}", "role", fallback="") != counterpart_role
            or config.get(f"trusted:{counterpart_id}", "token", fallback="") != tokens[counterpart_id]
            or (
                role == "worker"
                and config.get("auth", "approved_manager", fallback="") != counterpart_id
            )
        ):
            raise ValueError(f"Invalid trust configuration in {directory / (name + '.ini')}")


def provision(directory: Path, force: bool = False) -> None:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    paths = [directory / f"{name}.ini" for name in (*NAMES, "operator")]
    if not force and any(path.exists() or path.is_symlink() for path in paths):
        raise FileExistsError("Config already exists; use --force to replace all lab credentials")

    identities = [f"{role}-{number}" for role in ("manager", "worker") for number in range(1, 4)]
    tokens = {identity: secrets.token_urlsafe(32) for identity in (*identities, "operator")}
    if len(set(tokens.values())) != len(tokens):
        raise RuntimeError("Credential generation produced duplicate tokens; retry")

    configs = []
    for index, identity in enumerate(identities):
        role, number = identity.split("-")
        counterpart = f"{'worker' if role == 'manager' else 'manager'}-{number}"
        config = configparser.ConfigParser()
        config["node"] = {
            "type": role, "id": identity, "ip": f"172.28.0.{11 + index}",
            "host": "0.0.0.0", "port": "8080", "peer_port": "8080",
        }
        config["auth"] = {"node_token": tokens[identity]}
        if role == "worker":
            config["auth"]["approved_manager"] = counterpart
        config["trusted:operator"] = {"role": "operator", "token": tokens["operator"]}
        config[f"trusted:{counterpart}"] = {
            "role": counterpart.split("-")[0], "token": tokens[counterpart],
        }
        configs.append(config)
    operator = configparser.ConfigParser()
    operator["auth"] = {"token": tokens["operator"]}
    configs.append(operator)

    created = []
    try:
        for path, config in zip(paths, configs):
            flags = os.O_WRONLY | os.O_CREAT | (os.O_TRUNC if force else os.O_EXCL)
            flags |= os.O_NOFOLLOW
            fd = os.open(path, flags, 0o600)
            if not force:
                created.append(path)
            with os.fdopen(fd, "w") as output:
                os.fchmod(output.fileno(), 0o600)
                config.write(output)
    except Exception:
        for path in created:
            path.unlink()
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--force", action="store_true", help="Replace all existing lab credentials")
    mode.add_argument("--ensure", action="store_true", help="Create credentials if missing, otherwise validate them")
    args = parser.parse_args()
    try:
        if args.ensure:
            ensure(CONFIG_DIRECTORY)
        else:
            provision(CONFIG_DIRECTORY, args.force)
    except (OSError, RuntimeError, ValueError, configparser.Error) as error:
        parser.exit(1, f"ERROR: {error}\n")
    print("Lab configuration is ready (credentials not displayed).")


if __name__ == "__main__":
    main()
