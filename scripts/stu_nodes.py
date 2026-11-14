#!/usr/bin/env python3
"""Start or stop the six locally deployed Stu node processes."""

import argparse
import configparser
import os
import signal
import socket
import subprocess
import time
from pathlib import Path


NAMES = ("manager1", "manager2", "manager3", "worker1", "worker2", "worker3")
DIRECTORY = Path(__file__).resolve().parent
BINARY = DIRECTORY / "elvis-node"


def fail(message: str) -> None:
    raise SystemExit(f"ERROR: {message}")


def check_ports() -> None:
    for name in NAMES:
        config_path = DIRECTORY / f"{name}.ini"
        config = configparser.ConfigParser()
        if not config.read(config_path):
            fail(f"Missing node config: {config_path}")
        host = config.get("node", "host", fallback="0.0.0.0")
        port = config.getint("node", "port")
        try:
            with socket.socket() as sock:
                sock.bind((host, port))
        except OSError as error:
            fail(f"Cannot bind {name} to {host}:{port}: {error}")


def start() -> None:
    if not BINARY.is_file() or not os.access(BINARY, os.X_OK):
        fail(f"Missing executable: {BINARY}; deploy the Stu files first")
    for name in NAMES:
        if (DIRECTORY / f"{name}.pid").exists():
            fail(f"{name}.pid already exists; run stop-stu.sh before starting")
    check_ports()

    env = os.environ.copy()
    env.pop("ELVIS_ORDER_TOKEN", None)
    for name in NAMES:
        config_path = DIRECTORY / f"{name}.ini"
        pid_path = DIRECTORY / f"{name}.pid"
        with (DIRECTORY / f"{name}.log").open("a") as log:
            process = subprocess.Popen(
                [str(BINARY), "--config", str(config_path)],
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                env=env,
            )
        try:
            with pid_path.open("x") as pid_file:
                pid_file.write(f"{process.pid}\n")
        except OSError:
            process.terminate()
            process.wait(timeout=10)
            raise
        print(f"Started {name} (PID {process.pid})")


def is_running(pid: int) -> bool:
    stat = Path(f"/proc/{pid}/stat")
    try:
        content = stat.read_text()
    except FileNotFoundError:
        return False
    return content.rsplit(")", 1)[1].split()[0] != "Z"


def stop() -> None:
    errors = []
    for name in NAMES:
        pid_path = DIRECTORY / f"{name}.pid"
        if not pid_path.exists():
            print(f"No PID file for {name}; skipping")
            continue
        try:
            pid = int(pid_path.read_text().strip())
            if pid <= 1:
                raise ValueError("invalid PID")
            if not is_running(pid):
                pid_path.unlink()
                print(f"{name} is already stopped")
                continue
            proc = Path(f"/proc/{pid}")
            executable = (proc / "exe").resolve(strict=True)
            command = (proc / "cmdline").read_bytes().split(b"\0")
            expected = [
                os.fsencode(BINARY),
                b"--config",
                os.fsencode(DIRECTORY / f"{name}.ini"),
                b"",
            ]
            if executable != BINARY or command != expected:
                raise ValueError("PID does not belong to the expected node process")
            os.kill(pid, signal.SIGTERM)
            deadline = time.monotonic() + 10
            while is_running(pid) and time.monotonic() < deadline:
                time.sleep(0.1)
            if is_running(pid):
                raise RuntimeError("process did not stop within 10 seconds")
            pid_path.unlink()
            print(f"Stopped {name} (PID {pid})")
        except (OSError, ValueError, RuntimeError) as error:
            errors.append(f"{name}: {error}")
    if errors:
        fail("Could not stop all nodes:\n  " + "\n  ".join(errors))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("start", "stop"))
    args = parser.parse_args()
    if args.action == "start":
        start()
    else:
        stop()


if __name__ == "__main__":
    main()
