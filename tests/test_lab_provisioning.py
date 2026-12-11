import configparser
import stat
from threading import Thread

import pytest
from werkzeug.serving import make_server

from elvis_nodes.auth import Credentials
from elvis_nodes.manager import Manager
from elvis_nodes.worker import Worker
from scripts import configure_lab, stu_config, test_demo


def read(path):
    config = configparser.ConfigParser()
    assert config.read(path)
    return config


def test_provision_isolated_identity_credentials_and_private_files(tmp_path):
    configure_lab.provision(tmp_path)
    configs = {name: read(tmp_path / f"{name}.ini") for name in configure_lab.NAMES}
    operator = read(tmp_path / "operator.ini")["auth"]["token"]
    tokens = {config["auth"]["node_token"] for config in configs.values()}
    assert len(tokens | {operator}) == 7
    for name, config in configs.items():
        role = config["node"]["type"]
        credentials = Credentials(config, role)
        assert credentials.authenticate(f"Bearer {operator}").role == "operator"
        number = name[-1]
        other_role = "worker" if role == "manager" else "manager"
        other_name = f"{other_role}{number}"
        other_id = f"{other_role}-{number}"
        assert config["node"]["id"] == f"{role}-{number}"
        assert set(config.sections()) == {"node", "auth", "trusted:operator", f"trusted:{other_id}"}
        assert dict(config["trusted:operator"]) == {"role": "operator", "token": operator}
        assert dict(config[f"trusted:{other_id}"]) == {
            "role": other_role, "token": configs[other_name]["auth"]["node_token"],
        }
        if role == "worker":
            assert config["auth"]["approved_manager"] == other_id
    for path in tmp_path.glob("*.ini"):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_provision_requires_explicit_force_to_replace(tmp_path):
    configure_lab.provision(tmp_path)
    before = {path.name: path.read_bytes() for path in tmp_path.glob("*.ini")}
    with pytest.raises(FileExistsError):
        configure_lab.provision(tmp_path)
    assert {path.name: path.read_bytes() for path in tmp_path.glob("*.ini")} == before
    configure_lab.provision(tmp_path, force=True)
    assert all((tmp_path / name).read_bytes() != content for name, content in before.items())


def test_automatic_provisioning_reuses_existing_credentials(tmp_path):
    directory = tmp_path / "lab"
    configure_lab.ensure(directory)
    before = {path.name: path.read_bytes() for path in directory.iterdir()}
    configure_lab.ensure(directory)
    assert {path.name: path.read_bytes() for path in directory.iterdir()} == before


def test_automatic_provisioning_refuses_incomplete_configuration(tmp_path):
    directory = tmp_path / "lab"
    directory.mkdir(mode=0o700)
    existing = directory / "manager1.ini"
    existing.write_text("existing data")
    existing.chmod(0o600)
    with pytest.raises(ValueError, match="Incomplete lab configuration"):
        configure_lab.ensure(directory)
    assert existing.read_text() == "existing data"
    assert list(directory.iterdir()) == [existing]


def test_automatic_provisioning_rejects_mismatched_trust_without_rotation(tmp_path):
    directory = tmp_path / "lab"
    configure_lab.ensure(directory)
    path = directory / "worker1.ini"
    config = read(path)
    config["auth"]["approved_manager"] = "manager-2"
    with path.open("w") as stream:
        config.write(stream)
    before = {item.name: item.read_bytes() for item in directory.iterdir()}
    with pytest.raises(ValueError, match="Invalid trust configuration"):
        configure_lab.ensure(directory)
    assert {item.name: item.read_bytes() for item in directory.iterdir()} == before


def test_automatic_provisioning_rejects_non_private_directory(tmp_path):
    directory = tmp_path / "lab"
    directory.mkdir()
    directory.chmod(0o755)
    with pytest.raises(ValueError, match="must be private"):
        configure_lab.ensure(directory)
    assert not list(directory.iterdir())


def test_automatic_provisioning_rejects_symlinked_credentials(tmp_path):
    directory = tmp_path / "lab"
    configure_lab.ensure(directory)
    target = tmp_path / "external.ini"
    target.write_text("external data")
    path = directory / "operator.ini"
    path.unlink()
    path.symlink_to(target)
    with pytest.raises(ValueError, match="private regular file"):
        configure_lab.ensure(directory)
    assert target.read_text() == "external data"


def test_stu_bundle_preserves_trust_and_only_rewrites_network_fields(tmp_path):
    configure_lab.provision(tmp_path)
    bundle = stu_config.stu_configs(tmp_path)
    assert bundle["operator.ini"] == (tmp_path / "operator.ini").read_text()
    for index, name in enumerate(stu_config.NAMES):
        original = read(tmp_path / f"{name}.ini")
        deployed = configparser.ConfigParser()
        deployed.read_string(bundle[f"{name}.ini"])
        assert deployed.sections() == original.sections()
        for section in original.sections():
            if section != "node":
                assert dict(deployed[section]) == dict(original[section])
        assert Credentials(deployed, deployed["node"]["type"]).enabled
        assert deployed["node"]["id"] == original["node"]["id"]
        assert deployed["node"]["type"] == original["node"]["type"]
        assert deployed["node"]["ip"] == f"127.0.0.{11 + index}"
        assert deployed["node"]["host"] == deployed["node"]["ip"]
        assert deployed["node"]["port"] == str(8081 + index)
        assert deployed["node"]["peer_port"] == str(8084 + index if index < 3 else 8078 + index)


def test_provisioned_nodes_assign_dispatch_and_report_over_http(tmp_path, monkeypatch, capsys):
    configure_lab.provision(tmp_path)
    operator = read(tmp_path / "operator.ini")["auth"]["token"]
    bundle = stu_config.stu_configs(tmp_path)
    headers = {"Authorization": f"Bearer {operator}"}
    nodes = {}
    servers = {}
    threads = []
    try:
        for name in configure_lab.NAMES:
            config = configparser.ConfigParser()
            config.read_string(bundle[f"{name}.ini"])
            node = Manager(config) if name.startswith("manager") else Worker(config)
            server = make_server(node.static_ip, 0, node.app)
            nodes[name] = node
            servers[name] = server
            thread = Thread(target=server.serve_forever)
            thread.start()
            threads.append(thread)

        monkeypatch.setattr(test_demo, "TOKEN", operator)
        test_demo.check_authentication({
            name: f"http://{nodes[name].static_ip}:{server.server_port}"
            for name, server in servers.items()
        })
        output = capsys.readouterr().out
        assert output.count("incorrect token rejected (HTTP 401); operator accepted (HTTP 200)") == 6
        assert operator not in output

        for number in range(1, 4):
            manager = nodes[f"manager{number}"]
            worker = nodes[f"worker{number}"]
            manager.config["node"]["peer_port"] = str(servers[f"worker{number}"].server_port)
            worker.config["node"]["peer_port"] = str(servers[f"manager{number}"].server_port)
            client = manager.app.test_client()
            assignment = client.post(
                "/workers/assign", json={"workers": [worker.static_ip]}, headers=headers
            )
            assert assignment.get_json()["results"][0]["status"] == "accepted"
            dispatch = client.post(
                "/orders/dispatch",
                json={
                    "order_id": f"order-{number}",
                    "kind": "execute",
                    "payload": {"command": "echo"},
                    "target": {"type": "all"},
                },
                headers=headers,
            )
            assert dispatch.get_json()["workers"][0]["status"] == "accepted"
            assert worker.process_pending_orders() == 1
            status = client.get(f"/orders/order-{number}/dispatch", headers=headers)
            assert status.get_json()["workers"][0]["status"] == "completed"
    finally:
        for server in servers.values():
            server.shutdown()
            server.server_close()
        for thread in threads:
            thread.join()
