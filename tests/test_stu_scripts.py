import configparser
import io
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import signal
import subprocess
import sys
from threading import Thread

import pytest
from werkzeug.serving import make_server

from elvis_nodes.manager import Manager
from elvis_nodes.worker import Worker
from scripts import stu_nodes, test_demo
from tests.auth_helpers import configure_auth


@pytest.mark.parametrize("path", ["/health", "/info", "/status", "/orders"])
def test_demo_only_sends_operator_token_to_protected_routes(monkeypatch, path):
    seen = []

    class Response(io.BytesIO):
        status = 200

    def open_request(request, timeout):
        seen.append(request)
        return Response(b"{}")

    monkeypatch.setattr(test_demo, "TOKEN", "operator-secret")
    monkeypatch.setattr(test_demo, "open_request", open_request)
    test_demo.request("http://127.0.0.1:8081", "GET", path, verbose=False)
    assert seen[0].get_header("Authorization") == (
        "Bearer operator-secret" if path == "/orders" else None
    )


def test_readiness_does_not_send_operator_token(monkeypatch):
    seen = []

    class Response(io.BytesIO):
        status = 200

    def open_request(request, timeout):
        seen.append(request)
        return Response(b"{}")

    monkeypatch.setattr(test_demo, "TOKEN", "operator-secret")
    monkeypatch.setattr(test_demo, "open_request", open_request)
    test_demo.wait_for_nodes({"manager-1": "http://127.0.0.1:8081"}, 5)
    assert seen[0].get_header("Authorization") is None


def test_authentication_check_demonstrates_rejection_and_success(monkeypatch, capsys):
    servers = []
    threads = []
    urls = {}
    try:
        for node_type, node_class in (("manager", Manager), ("worker", Worker)):
            config = configparser.ConfigParser()
            config["node"] = {"type": node_type}
            configure_auth(config)
            server = make_server("127.0.0.1", 0, node_class(config).app)
            servers.append(server)
            thread = Thread(target=server.serve_forever)
            thread.start()
            threads.append(thread)
            urls[node_type] = f"http://127.0.0.1:{server.server_port}"
        monkeypatch.setattr(test_demo, "TOKEN", "test-secret")
        test_demo.check_authentication(urls)
        output = capsys.readouterr().out
        for node_type in urls:
            assert (
                f"{node_type}: incorrect token rejected (HTTP 401); "
                "operator accepted (HTTP 200)"
            ) in output
        assert "test-secret" not in output
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()
        for thread in threads:
            thread.join()


@pytest.mark.parametrize("bad_status,good_status", [(200, 200), (401, 401)])
def test_authentication_check_fails_on_unexpected_status(
    monkeypatch, bad_status, good_status
):
    class Response(io.BytesIO):
        def __init__(self, status):
            super().__init__(b"{}")
            self.status = status

    def open_request(request, timeout):
        status = (
            good_status
            if request.get_header("Authorization") == "Bearer test-secret"
            else bad_status
        )
        return Response(status)

    monkeypatch.setattr(test_demo, "TOKEN", "test-secret")
    monkeypatch.setattr(test_demo, "open_request", open_request)
    with pytest.raises(SystemExit):
        test_demo.check_authentication({"manager": "http://127.0.0.1:8081"})


def test_demo_does_not_follow_redirects_with_operator_credentials(monkeypatch):
    seen = []

    class Destination(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.headers.get("Authorization"))
            self.send_response(200)
            self.end_headers()

        def log_message(self, format, *args):
            pass

    destination = ThreadingHTTPServer(("127.0.0.1", 0), Destination)

    class Redirect(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{destination.server_port}/orders")
            self.end_headers()

        def log_message(self, format, *args):
            pass

    redirect = ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
    threads = [Thread(target=server.serve_forever) for server in (destination, redirect)]
    for thread in threads:
        thread.start()
    try:
        monkeypatch.setattr(test_demo, "TOKEN", "operator-secret")
        test_demo.request(
            f"http://127.0.0.1:{redirect.server_port}", "GET", "/orders",
            expected=(302,), verbose=False,
        )
        assert seen == []
    finally:
        for server in (redirect, destination):
            server.shutdown()
            server.server_close()
        for thread in threads:
            thread.join()


@pytest.mark.parametrize("stu", [True, False], ids=["stu", "dev"])
def test_ready_phase_only_checks_reachability(tmp_path, monkeypatch, stu):
    config_dir = tmp_path / ".elvis-lab"
    config_dir.mkdir()
    (config_dir / "operator.ini").write_text("[auth]\ntoken = operator-secret\n")
    urls = {}
    for index, ((name, variable), config_name) in enumerate(
        zip(test_demo.NODES, test_demo.CONFIG_NAMES)
    ):
        address = f"127.0.0.{11 + index}"
        port = 9001 + index
        urls[name] = f"http://{address}:{port}"
        (config_dir / f"{config_name}.ini").write_text(
            f"[node]\nip = {address}\nport = {port}\n"
        )
        monkeypatch.setenv(variable, urls[name])
    monkeypatch.setattr(test_demo.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(test_demo, "config_directory", lambda: config_dir)
    checks = []
    monkeypatch.setattr(
        test_demo, "wait_for_nodes", lambda found, timeout: checks.append(found)
    )
    monkeypatch.setattr(
        test_demo, "check_authentication", lambda *_: pytest.fail("must not run tests")
    )
    args = ["test_demo.py", "ready"]
    if stu:
        args.append("--stu")
    monkeypatch.setattr(sys, "argv", args)

    test_demo.main()

    assert checks == [urls]


@pytest.mark.parametrize("stu", [True, False], ids=["stu", "dev"])
def test_demo_uses_configured_urls(tmp_path, monkeypatch, stu):
    config_dir = tmp_path / ".elvis-lab"
    config_dir.mkdir()
    nodes = {}
    for index, name in enumerate(test_demo.CONFIG_NAMES):
        config = configparser.ConfigParser()
        config["node"] = {"port": str(9001 + index), "ip": f"127.0.0.{11 + index}"}
        config["auth"] = {"node_token": f"node-secret-{index}"}
        with (config_dir / f"{name}.ini").open("w") as config_file:
            config.write(config_file)
        role = "manager" if index < 3 else "worker"
        nodes[f"http://127.0.0.{11 + index}:{9001 + index}"] = {
            "node_id": f"{role}-{index % 3 + 1}",
            "node_type": role,
            "static_ip": f"127.0.0.{11 + index}",
        }
    (config_dir / "operator.ini").write_text("[auth]\ntoken = operator-secret\n")

    calls = []

    def request(
        url, method, path, body=None, expected=(200,), verbose=True, bearer_token=None
    ):
        calls.append((url, method, path, expected, bearer_token))
        if path == "/orders":
            return {}
        if path == "/info":
            return nodes[url]
        if path == "/workers/assign":
            return {"results": [{"status": "accepted"}]}
        if path == "/status":
            index = list(nodes).index(url)
            return {"workers": [nodes[list(nodes)[index + 3]]["static_ip"]]}
        if path == "/peers/managers":
            return {"status": "registered"}
        if path == "/orders/dispatch":
            return {"order_id": body["order_id"], "workers": [{"status": "accepted"}]}
        if path.endswith("/dispatch"):
            return {"workers": [{"status": "completed"}]}
        raise AssertionError(f"Unexpected request: {method} {path}")

    monkeypatch.setattr(test_demo.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(test_demo, "config_directory", lambda: config_dir)
    monkeypatch.setattr(test_demo, "request", request)
    monkeypatch.setattr(test_demo, "wait_for_nodes", lambda urls, timeout: None)
    args = ["test_demo.py", "all"]
    if stu:
        args.append("--stu")
        monkeypatch.setenv("ELVIS_MANAGER1_URL", "http://wrong-host:1")
    else:
        for (_, variable), url in zip(test_demo.NODES, nodes):
            monkeypatch.setenv(variable, url)
    monkeypatch.setattr(sys, "argv", args)

    test_demo.main()

    assert sum(path == "/workers/assign" for _, _, path, _, _ in calls) == 3
    assert sum(path == "/peers/managers" for _, _, path, _, _ in calls) == 6
    assert sum(path == "/orders/dispatch" for _, _, path, _, _ in calls) == 3
    assert {url for url, _, path, _, _ in calls if path == "/info"} == set(nodes)
    for url in nodes:
        probes = [
            (expected, token)
            for target, _, path, expected, token in calls
            if target == url and path == "/orders"
        ]
        assert len(probes) == 2
        assert probes[0][0] == (401,) and probes[0][1] != "operator-secret"
        assert probes[1] == ((200,), None)
    assert test_demo.TOKEN == "operator-secret"


def test_load_operator_token_does_not_require_node_credentials(tmp_path):
    (tmp_path / "operator.ini").write_text("[auth]\ntoken = operator-secret\n")
    assert test_demo.load_token(tmp_path) == "operator-secret"


def test_local_demo_does_not_fall_back_to_legacy_configs(tmp_path, monkeypatch, capsys):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    legacy = tmp_path / "configs"
    legacy.mkdir()
    (legacy / "operator.ini").write_text("[auth]\ntoken = legacy-secret\n")
    monkeypatch.setattr(test_demo, "__file__", str(scripts / "test_demo.py"))

    with pytest.raises(SystemExit):
        test_demo.load_token(test_demo.config_directory())
    assert "Missing operator config" in capsys.readouterr().err


def test_load_operator_token_rejects_missing_token(tmp_path):
    (tmp_path / "operator.ini").write_text("[auth]\n")
    with pytest.raises(SystemExit):
        test_demo.load_token(tmp_path)


def test_stop_refuses_to_signal_an_unrelated_process(tmp_path, monkeypatch):
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        (tmp_path / "manager1.pid").write_text(f"{process.pid}\n")
        (tmp_path / "manager1.log").write_text("keep")
        monkeypatch.setattr(stu_nodes, "DIRECTORY", tmp_path)
        monkeypatch.setattr(stu_nodes, "CONFIG_DIRECTORY", tmp_path / "private")
        monkeypatch.setattr(stu_nodes, "BINARY", tmp_path / "elvis-node")

        with pytest.raises(SystemExit, match="PID does not belong"):
            stu_nodes.stop()

        assert process.poll() is None
        assert (tmp_path / "manager1.pid").exists()
        assert (tmp_path / "manager1.log").read_text() == "keep"
    finally:
        process.terminate()
        process.wait(timeout=5)


def test_stop_removes_stale_pid_files(tmp_path, monkeypatch):
    (tmp_path / "worker1.pid").write_text("99999999\n")
    monkeypatch.setattr(stu_nodes, "DIRECTORY", tmp_path)
    monkeypatch.setattr(stu_nodes, "CONFIG_DIRECTORY", tmp_path / "private")
    monkeypatch.setattr(stu_nodes, "check_deployment_ports_free", lambda: None)

    stu_nodes.stop()

    assert not (tmp_path / "worker1.pid").exists()


def test_stop_removes_empty_config_directory(tmp_path, monkeypatch):
    private = tmp_path / "private"
    private.mkdir()
    (private / "operator.ini").write_text("data")
    monkeypatch.setattr(stu_nodes, "DIRECTORY", tmp_path)
    monkeypatch.setattr(stu_nodes, "CONFIG_DIRECTORY", private)
    monkeypatch.setattr(stu_nodes, "check_deployment_ports_free", lambda: None)
    stu_nodes.stop()
    assert not private.exists()


def test_stop_refuses_symlinked_config_directory(tmp_path, monkeypatch):
    private = tmp_path / "private"
    external = tmp_path / "external"
    external.mkdir()
    (external / "operator.ini").write_text("keep")
    private.symlink_to(external, target_is_directory=True)
    monkeypatch.setattr(stu_nodes, "DIRECTORY", tmp_path)
    monkeypatch.setattr(stu_nodes, "CONFIG_DIRECTORY", private)
    monkeypatch.setattr(stu_nodes, "check_deployment_ports_free", lambda: None)
    with pytest.raises(SystemExit, match="Refusing symlinked"):
        stu_nodes.stop()
    assert (external / "operator.ini").read_text() == "keep"


@pytest.mark.parametrize("layout", ["project3", "project4"])
def test_stop_cleans_only_known_files_in_both_layouts(tmp_path, monkeypatch, layout):
    web = tmp_path / "www"
    private = tmp_path / ".elvis-lab"
    web.mkdir()
    private.mkdir()
    monkeypatch.setattr(stu_nodes, "DIRECTORY", web)
    monkeypatch.setattr(stu_nodes, "CONFIG_DIRECTORY", private)
    monkeypatch.setattr(stu_nodes, "check_deployment_ports_free", lambda: None)
    config_dir = web if layout == "project3" else private
    files = [
        *(web / f"{name}.{suffix}" for name in stu_nodes.NAMES for suffix in ("pid", "log")),
        *(config_dir / f"{name}.ini" for name in (*stu_nodes.NAMES, "operator")),
        *(web / name for name in (
            "elvis-node", "init-stu.sh", "test-stu.sh", "stop-stu.sh",
            "stu_nodes.py", "test_demo.py",
        )),
    ]
    for path in files:
        path.write_text("99999999" if path.suffix == ".pid" else "data")
    (web / "other.txt").write_text("keep")
    (private / "other.ini").write_text("keep")

    stu_nodes.stop()

    assert all(not path.exists() for path in files)
    assert (web / "other.txt").read_text() == "keep"
    assert (private / "other.ini").read_text() == "keep"


@pytest.mark.skipif(
    not hasattr(os, "pidfd_open") or not hasattr(signal, "pidfd_send_signal"),
    reason="pidfd is unavailable",
)
def test_stop_signals_verified_process_through_pidfd(tmp_path, monkeypatch):
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        (tmp_path / "manager1.pid").write_text(str(process.pid))
        monkeypatch.setattr(stu_nodes, "DIRECTORY", tmp_path)
        monkeypatch.setattr(stu_nodes, "CONFIG_DIRECTORY", tmp_path / "private")
        monkeypatch.setattr(stu_nodes, "check_deployment_ports_free", lambda: None)
        checks = []
        monkeypatch.setattr(
            stu_nodes, "check_identity",
            lambda name, pid, allow_legacy=False: checks.append((name, pid, allow_legacy)),
        )
        stu_nodes.stop()
        process.wait(timeout=5)
        assert checks == [("manager1", process.pid, True)] * 2
        assert process.returncode == -signal.SIGTERM
        assert not (tmp_path / "manager1.pid").exists()
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=5)


def test_stop_does_not_clean_up_when_port_is_busy(tmp_path, monkeypatch):
    (tmp_path / "manager1.ini").write_text("keep")
    monkeypatch.setattr(stu_nodes, "DIRECTORY", tmp_path)
    monkeypatch.setattr(stu_nodes, "CONFIG_DIRECTORY", tmp_path / "private")

    class BusySocket:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def bind(self, address):
            raise OSError("occupied")

    monkeypatch.setattr(stu_nodes.socket, "socket", BusySocket)
    with pytest.raises(SystemExit, match="no cleanup performed"):
        stu_nodes.stop()
    assert (tmp_path / "manager1.ini").read_text() == "keep"


def test_start_refuses_to_overwrite_a_pid_file(tmp_path, monkeypatch):
    binary = tmp_path / "elvis-node"
    binary.write_text("")
    binary.chmod(0o755)
    pid_file = tmp_path / "manager1.pid"
    pid_file.write_text("123\n")
    monkeypatch.setattr(stu_nodes, "DIRECTORY", tmp_path)
    monkeypatch.setattr(stu_nodes, "BINARY", binary)

    with pytest.raises(SystemExit, match="run stop-stu.sh"):
        stu_nodes.start()

    assert pid_file.read_text() == "123\n"
