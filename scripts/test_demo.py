#!/usr/bin/env python3
"""Exercise manager assignment, topology, dispatch, and worker feedback."""

import argparse
import configparser
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import NoReturn


TOKEN = ""
NODES = (
    ("manager-1", "ELVIS_MANAGER1_URL"),
    ("manager-2", "ELVIS_MANAGER2_URL"),
    ("manager-3", "ELVIS_MANAGER3_URL"),
    ("worker-1", "ELVIS_WORKER1_URL"),
    ("worker-2", "ELVIS_WORKER2_URL"),
    ("worker-3", "ELVIS_WORKER3_URL"),
)
CONFIG_NAMES = ("manager1", "manager2", "manager3", "worker1", "worker2", "worker3")


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, new_url):
        return None


def open_request(request: urllib.request.Request, timeout: int):
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), NoRedirectHandler()
    )
    return opener.open(request, timeout=timeout)


def fail(message: str) -> NoReturn:
    print(f"ERROR: {message}", file=sys.stderr)
    raise SystemExit(1)


def config_directory() -> Path:
    script_dir = Path(__file__).resolve().parent
    config_dirs = (
        script_dir.parent / ".elvis-lab",
        script_dir / "configs",
        script_dir.parent / "configs",
        script_dir,
    )
    config_dir = next(
        (
            candidate
            for candidate in config_dirs
            if (candidate / "operator.ini").is_file()
        ),
        None,
    )
    if config_dir is None:
        fail("Could not find operator.ini beside the script or in configs/")
    return config_dir


def load_token(config_dir: Path) -> str:
    config_path = config_dir / "operator.ini"
    config = configparser.ConfigParser()
    if not config.read(config_path):
        fail(f"Missing operator config: {config_path}")
    token = config.get("auth", "token", raw=True, fallback="").strip()
    if not token:
        fail(f"{config_path} has no [auth] token")
    return token


def request(
    base_url: str,
    method: str,
    path: str,
    body: dict | None = None,
    expected: tuple[int, ...] = (200,),
    verbose: bool = True,
    bearer_token: str | None = None,
) -> dict:
    url = f"{base_url.rstrip('/')}{path}"
    headers = {}
    if not (method == "GET" and path in {"/health", "/info", "/status"}):
        token = TOKEN if bearer_token is None else bearer_token
        headers["Authorization"] = f"Bearer {token}"
    encoded_body = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        encoded_body = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url, data=encoded_body, headers=headers, method=method
    )
    try:
        with open_request(req, timeout=10) as response:
            status = response.status
            raw = response.read()
    except urllib.error.HTTPError as error:
        status = error.code
        with error:
            raw = error.read()
    except (OSError, urllib.error.URLError) as error:
        fail(f"{method} {url} failed: {error}")

    try:
        result = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        fail(f"{method} {url} returned non-JSON data (HTTP {status})")
    if verbose:
        print(f">>> {method} {url}")
        if body is not None:
            print(json.dumps(body, sort_keys=True))
        print(f"<<< HTTP {status} {json.dumps(result, sort_keys=True)}")
    if status not in expected:
        fail(f"{method} {url} returned unexpected HTTP {status}: {result}")
    if not isinstance(result, dict):
        fail(f"{method} {url} returned an unexpected response shape")
    return result


def check_authentication(urls: dict[str, str]) -> None:
    print("\nChecking bearer authentication on all nodes...")
    invalid_token = f"invalid-{uuid.uuid4()}"
    for name, url in urls.items():
        request(
            url, "GET", "/orders", expected=(401,), verbose=False,
            bearer_token=invalid_token,
        )
        request(url, "GET", "/orders", expected=(200,), verbose=False)
        print(f"{name}: incorrect token rejected (HTTP 401); operator accepted (HTTP 200)")


def wait_for_nodes(urls: dict[str, str], timeout: int) -> None:
    print("\nChecking that all six nodes are reachable...")
    deadline = time.monotonic() + timeout
    pending = set(urls)
    while pending and time.monotonic() < deadline:
        for name in tuple(pending):
            req = urllib.request.Request(f"{urls[name]}/health")
            try:
                with open_request(req, timeout=3) as response:
                    if response.status != 200:
                        continue
            except (OSError, urllib.error.URLError):
                continue
            pending.remove(name)
            print(f"{name} is reachable")
        if pending:
            time.sleep(2)
    if pending:
        fail(f"Nodes did not become ready: {', '.join(sorted(pending))}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "phase", nargs="?", choices=("all", "ready"), default="all"
    )
    parser.add_argument(
        "--stu", action="store_true",
        help="Use loopback addresses and ports from the deployed Stu INI files",
    )
    args = parser.parse_args()
    global TOKEN
    config_dir = Path.home() / ".elvis-lab" if args.stu else config_directory()
    TOKEN = load_token(config_dir)
    if args.stu:
        urls = {}
        for (name, _), config_name in zip(NODES, CONFIG_NAMES):
            config = configparser.ConfigParser()
            config.read(config_dir / f"{config_name}.ini")
            port = config.getint("node", "port")
            address = config.get("node", "ip")
            urls[name] = f"http://{address}:{port}"
    else:
        urls = {name: os.environ.get(variable, "").rstrip("/") for name, variable in NODES}
        missing = [variable for name, variable in NODES if not urls[name]]
        if missing:
            fail(f"Missing endpoint variables: {', '.join(missing)}")

    timeout = int(os.environ.get("ELVIS_TEST_TIMEOUT", "90"))
    if timeout < 1:
        fail("ELVIS_TEST_TIMEOUT must be a positive number of seconds")
    wait_for_nodes(urls, min(timeout, 90))
    if args.phase == "ready":
        return
    check_authentication(urls)

    managers: dict[str, dict[str, str]] = {}
    workers: dict[str, dict[str, str]] = {}
    for name, _ in NODES:
        info = request(urls[name], "GET", "/info")
        if (
            info.get("node_type") not in {"manager", "worker"}
            or not isinstance(info.get("node_id"), str)
            or not isinstance(info.get("static_ip"), str)
            or not info["static_ip"]
        ):
            fail(f"{name} returned incomplete node identity information")
        record = {"node_id": info["node_id"], "ip_address": info["static_ip"]}
        if info["node_type"] == "manager":
            managers[name] = record
        else:
            workers[name] = record

    if len(managers) != 3 or len(workers) != 3:
        fail(
            "Expected exactly three managers and three workers; "
            f"found {len(managers)} managers and {len(workers)} workers"
        )

    manager_names = tuple(managers)
    worker_names = tuple(workers)
    initialize_topology(urls, managers, workers, manager_names, worker_names)
    dispatch_orders(urls, manager_names, timeout)


def initialize_topology(
    urls: dict[str, str],
    managers: dict[str, dict[str, str]],
    workers: dict[str, dict[str, str]],
    manager_names: tuple[str, ...],
    worker_names: tuple[str, ...],
) -> None:
    print("\nAssigning one worker to each manager:")
    for index, manager_name in enumerate(manager_names):
        worker_name = worker_names[index]
        print(f"Joining {worker_name} to {manager_name}...")
        result = request(
            urls[manager_name],
            "POST",
            "/workers/assign",
            {"workers": [workers[worker_name]["ip_address"]]},
            expected=(200,),
        )
        assignments = result.get("results")
        if (
            not isinstance(assignments, list)
            or len(assignments) != 1
            or not isinstance(assignments[0], dict)
            or assignments[0].get("status")
            not in {"accepted", "already_assigned"}
        ):
            fail(f"{manager_name} did not confirm assignment of {worker_name}")
        manager_status = request(urls[manager_name], "GET", "/status")
        if workers[worker_name]["ip_address"] not in manager_status.get("workers", []):
            fail(f"{manager_name} does not list {worker_name} after assignment")

    print("\nLinking each manager with the other two:")
    for manager_name in manager_names:
        for peer_name in manager_names:
            if peer_name == manager_name:
                continue
            print(f"Linking {manager_name} with peer {peer_name}...")
            peer = managers[peer_name]
            result = request(
                urls[manager_name],
                "POST",
                "/peers/managers",
                {
                    **peer,
                    "node_type": "manager",
                },
                expected=(200,),
            )
            if result.get("status") != "registered":
                fail(f"{manager_name} did not register {peer_name}")


def dispatch_orders(
    urls: dict[str, str], manager_names: tuple[str, ...], timeout: int
) -> None:
    print("\nDispatching one dry-run order from each manager:")
    dispatch_ids: dict[str, str] = {}
    for manager_name in manager_names:
        order_id = f"elvis-demo-{uuid.uuid4()}"
        print(f"Sending a dry-run order from {manager_name} to its worker...")
        result = request(
            urls[manager_name],
            "POST",
            "/orders/dispatch",
            {
                "order_id": order_id,
                "kind": "execute",
                "payload": {
                    "command": "echo",
                    "arguments": [f"dry-run from {manager_name}"],
                },
                "target": {"type": "all"},
            },
            expected=(202,),
        )
        dispatched_workers = result.get("workers")
        if (
            result.get("order_id") != order_id
            or not isinstance(dispatched_workers, list)
            or len(dispatched_workers) != 1
            or not isinstance(dispatched_workers[0], dict)
            or dispatched_workers[0].get("status")
            not in {"accepted", "processing", "completed"}
        ):
            fail(f"{manager_name} did not confirm its worker order dispatch")
        dispatch_ids[manager_name] = order_id

    deadline = time.monotonic() + timeout
    remaining = set(manager_names)
    print("\nWaiting for worker processing and completion feedback...")
    while remaining and time.monotonic() < deadline:
        for manager_name in tuple(remaining):
            order_id = dispatch_ids[manager_name]
            result = request(
                urls[manager_name],
                "GET",
                f"/orders/{order_id}/dispatch",
                verbose=False,
            )
            statuses = [worker.get("status") for worker in result.get("workers", [])]
            if statuses == ["completed"]:
                print(
                    f"{manager_name} reports worker order {order_id} completed"
                )
                remaining.remove(manager_name)
        if remaining:
            time.sleep(2)
    if remaining:
        for manager_name in sorted(remaining):
            request(
                urls[manager_name],
                "GET",
                f"/orders/{dispatch_ids[manager_name]}/dispatch",
            )
        fail(
            "Worker completion was not reported before timeout; inspect node logs "
            "and check ELVIS_TEST_TIMEOUT."
        )
    print("\nAll three workers completed their dry-run orders and reported status.")


if __name__ == "__main__":
    main()
