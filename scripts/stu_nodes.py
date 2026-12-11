#!/usr/bin/env python3
"""Start or stop the six locally deployed Stu node processes."""

import argparse
import configparser
import os
import signal
import socket
import stat
import subprocess
import time
from pathlib import Path


NAMES = ("manager1", "manager2", "manager3", "worker1", "worker2", "worker3")
DIRECTORY = Path(__file__).resolve().parent
CONFIG_DIRECTORY = Path.home() / ".elvis-lab"
BINARY = DIRECTORY / "elvis-node"


def fail(message: str) -> None:
    raise SystemExit(f"ERROR: {message}")


def check_ports() -> None:
    for name in NAMES:
        config_path = CONFIG_DIRECTORY / f"{name}.ini"
        config = configparser.ConfigParser()
        if not config.read(config_path):
            fail(f"Missing node config: {config_path}")
        host = config.get("node", "host", fallback="0.0.0.0")
        port = config.getint("node", "port")
        try:
            with socket.socket() as sock:
                sock.bind((host, port))
        except OSError as error:
            fail(f"Cannot bind {name} to {host}:{port}: {error}; run stop-stu.sh, then redeploy")


def start() -> None:
    if not BINARY.is_file() or not os.access(BINARY, os.X_OK):
        fail(f"Missing executable: {BINARY}; deploy the Stu files first")
    for name in NAMES:
        if (DIRECTORY / f"{name}.pid").exists():
            fail(f"{name}.pid already exists; run stop-stu.sh, then redeploy")
    check_ports()

    env = os.environ.copy()
    env.pop("ELVIS_ORDER_TOKEN", None)
    for name in NAMES:
        config_path = CONFIG_DIRECTORY / f"{name}.ini"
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


def check_identity(name: str, pid: int, allow_legacy: bool = False) -> None:
    if pid <= 1:
        raise ValueError("invalid PID")
    if not is_running(pid):
        raise ValueError("process is not running")
    proc = Path(f"/proc/{pid}")
    executable = (proc / "exe").resolve(strict=True)
    command = (proc / "cmdline").read_bytes().split(b"\0")
    config_dirs = (CONFIG_DIRECTORY, DIRECTORY) if allow_legacy else (CONFIG_DIRECTORY,)
    commands = [
        [os.fsencode(BINARY), b"--config", os.fsencode(directory / f"{name}.ini"), b""]
        for directory in config_dirs
    ]
    if executable != BINARY or command not in commands:
        raise ValueError("PID does not belong to the expected node process")


def check_deployment_ports_free() -> None:
    for port in range(8081, 8087):
        try:
            with socket.socket() as sock:
                sock.bind(("0.0.0.0", port))
        except OSError as error:
            fail(f"Port {port} is still in use; no cleanup performed: {error}")


def stop() -> None:
    errors = []
    running = []
    for name in NAMES:
        pid_path = DIRECTORY / f"{name}.pid"
        if not pid_path.exists() and not pid_path.is_symlink():
            print(f"No PID file for {name}; skipping")
            continue
        try:
            if pid_path.is_symlink():
                raise ValueError("PID file is a symlink")
            pid = int(pid_path.read_text().strip())
            if pid <= 1:
                raise ValueError("invalid PID")
            if not is_running(pid):
                print(f"{name} is already stopped")
                continue
            check_identity(name, pid, allow_legacy=True)
            running.append((name, pid))
        except (OSError, ValueError, RuntimeError) as error:
            errors.append(f"{name}: {error}")
    if errors:
        fail("Could not verify all nodes; no cleanup performed:\n  " + "\n  ".join(errors))

    for name, pid in running:
        try:
            if not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"):
                raise RuntimeError("pidfd support is required for safe shutdown")
            pidfd = os.pidfd_open(pid)
            try:
                check_identity(name, pid, allow_legacy=True)
                signal.pidfd_send_signal(pidfd, signal.SIGTERM)
            finally:
                os.close(pidfd)
            deadline = time.monotonic() + 10
            while is_running(pid) and time.monotonic() < deadline:
                time.sleep(0.1)
            if is_running(pid):
                raise RuntimeError("process did not stop within 10 seconds")
            print(f"Stopped {name} (PID {pid})")
        except (OSError, ValueError, RuntimeError) as error:
            errors.append(f"{name}: {error}")
    if errors:
        fail("Could not stop all nodes; no cleanup performed:\n  " + "\n  ".join(errors))
    check_deployment_ports_free()
    cleanup()


def cleanup() -> None:
    if CONFIG_DIRECTORY.is_symlink():
        fail(f"Refusing symlinked config directory: {CONFIG_DIRECTORY}")
    web_files = [
        *(DIRECTORY / f"{name}.{suffix}" for name in NAMES for suffix in ("pid", "log", "ini")),
        DIRECTORY / "operator.ini",
        *(DIRECTORY / name for name in (
            "elvis-node", "init-stu.sh", "test-stu.sh", "stop-stu.sh",
            "stu_nodes.py", "test_demo.py",
        )),
    ]
    for path in web_files:
        if path.is_dir() and not path.is_symlink():
            fail(f"Refusing to remove directory: {path}")
    config_fd = None
    try:
        try:
            config_fd = os.open(CONFIG_DIRECTORY, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except FileNotFoundError:
            pass
        except OSError as error:
            fail(f"Cannot safely open config directory {CONFIG_DIRECTORY}: {error}")
        if config_fd is not None:
            for name in (*NAMES, "operator"):
                try:
                    mode = os.stat(f"{name}.ini", dir_fd=config_fd, follow_symlinks=False).st_mode
                except FileNotFoundError:
                    continue
                if stat.S_ISDIR(mode):
                    fail(f"Refusing to remove directory: {CONFIG_DIRECTORY / (name + '.ini')}")
        for path in web_files:
            path.unlink(missing_ok=True)
        if config_fd is not None:
            for name in (*NAMES, "operator"):
                try:
                    os.unlink(f"{name}.ini", dir_fd=config_fd)
                except FileNotFoundError:
                    pass
    finally:
        if config_fd is not None:
            os.close(config_fd)
    if CONFIG_DIRECTORY.is_dir() and not any(CONFIG_DIRECTORY.iterdir()):
        CONFIG_DIRECTORY.rmdir()
    print("Removed known Stu deployment files and credentials")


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
