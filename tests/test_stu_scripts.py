import configparser
import subprocess
import sys

import pytest

from scripts import stu_nodes, test_demo


@pytest.mark.parametrize(
    ("phase", "assignments", "registrations", "dispatches"),
    [("init", 3, 6, 0), ("orders", 0, 0, 3), ("all", 3, 6, 3)],
)
def test_stu_demo_phases_use_local_configured_ports(
    tmp_path, monkeypatch, phase, assignments, registrations, dispatches
):
    nodes = {}
    for index, name in enumerate(test_demo.CONFIG_NAMES):
        config = configparser.ConfigParser()
        config["node"] = {"port": str(9001 + index)}
        config["auth"] = {"order_token": "test-secret"}
        with (tmp_path / f"{name}.ini").open("w") as config_file:
            config.write(config_file)
        role = "manager" if index < 3 else "worker"
        nodes[f"http://127.0.0.1:{9001 + index}"] = {
            "node_id": f"{role}-{index % 3 + 1}",
            "node_type": role,
            "static_ip": f"127.0.0.{11 + index}",
        }

    calls = []

    def request(url, method, path, body=None, expected=(200,), verbose=True):
        calls.append((url, method, path))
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

    monkeypatch.setattr(test_demo, "__file__", str(tmp_path / "test_demo.py"))
    monkeypatch.setattr(test_demo, "request", request)
    monkeypatch.setattr(test_demo, "wait_for_nodes", lambda urls, timeout: None)
    monkeypatch.setattr(sys, "argv", ["test_demo.py", phase, "--stu"])
    monkeypatch.setenv("ELVIS_MANAGER1_URL", "http://wrong-host:1")

    test_demo.main()

    assert sum(path == "/workers/assign" for _, _, path in calls) == assignments
    assert sum(path == "/peers/managers" for _, _, path in calls) == registrations
    assert sum(path == "/orders/dispatch" for _, _, path in calls) == dispatches
    assert {url for url, _, path in calls if path == "/info"} == set(nodes)


def test_stop_refuses_to_signal_an_unrelated_process(tmp_path, monkeypatch):
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        (tmp_path / "manager1.pid").write_text(f"{process.pid}\n")
        monkeypatch.setattr(stu_nodes, "DIRECTORY", tmp_path)
        monkeypatch.setattr(stu_nodes, "BINARY", tmp_path / "elvis-node")

        with pytest.raises(SystemExit, match="PID does not belong"):
            stu_nodes.stop()

        assert process.poll() is None
        assert (tmp_path / "manager1.pid").exists()
    finally:
        process.terminate()
        process.wait(timeout=5)


def test_stop_removes_stale_pid_files(tmp_path, monkeypatch):
    (tmp_path / "worker1.pid").write_text("99999999\n")
    monkeypatch.setattr(stu_nodes, "DIRECTORY", tmp_path)

    stu_nodes.stop()

    assert not (tmp_path / "worker1.pid").exists()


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
