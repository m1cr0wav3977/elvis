import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
NAMES = [f"{role}{n}" for role in ("manager", "worker") for n in range(1, 4)]


def executable(path, content):
    path.write_text(content)
    path.chmod(0o755)


@pytest.fixture
def deployment(tmp_path):
    root = tmp_path / "local"
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    (root / "build").mkdir()
    home = tmp_path / "stu"
    web = home / "www"
    web.mkdir(parents=True)
    private = home / ".elvis-lab"
    private.mkdir()
    tools = tmp_path / "bin"
    tools.mkdir()
    shutil.copy(ROOT / "scripts/deploy_to_stu.sh", scripts)
    executable(scripts / "build.sh", '#!/bin/sh\nprintf binary > "$(dirname "$0")/../build/elvis-node"\n')
    (scripts / "configure_lab.py").write_text(
        'import pathlib, sys\nassert sys.argv[1:] == ["--ensure"]\n'
        'pathlib.Path(__file__).with_name("ensured").write_text("yes")\n'
    )
    (scripts / "stu_config.py").write_text(
        'import json\n'
        f'names = {NAMES!r} + ["operator"]\n'
        'print(json.dumps({name + ".ini": "new-" + name for name in names}))\n'
    )
    for name in ("test-stu.sh", "stop-stu.sh"):
        (scripts / name).write_text("script")
    (scripts / "stu_nodes.py").write_text(
        'import os, pathlib, sys\n'
        'assert sys.argv[1:] == ["start"]\n'
        'if os.environ.get("TEST_START_FAIL"): sys.exit("startup failed")\n'
        'pathlib.Path("started").write_text("yes")\n'
    )
    (scripts / "test_demo.py").write_text(
        'import os, pathlib, sys\n'
        'assert sys.argv[1:] == ["ready", "--stu"]\n'
        'assert pathlib.Path("started").exists()\n'
        'if os.environ.get("TEST_READY_FAIL"): sys.exit("readiness failed")\n'
        'pathlib.Path("ready").write_text("yes")\n'
    )
    executable(tools / "ssh", f"""#!{sys.executable}
import os, subprocess, sys
data = sys.stdin.buffer.read()
port = os.environ.get("TEST_BUSY_PORT")
replacement = f"range({{port}}, {{int(port) + 1}})" if port else "range(0)"
data = data.replace(b"range(8081, 8087)", replacement.encode())
command = sys.argv[2].replace("range(8081, 8087)", replacement)
result = subprocess.run(["bash", "-c", command], input=data)
sys.exit(result.returncode)
""")
    executable(tools / "scp", f"""#!{sys.executable}
import os, pathlib, shutil, sys
dest = pathlib.Path(os.environ["HOME"]) / "www"
for path in sys.argv[1:-1]:
    shutil.copy2(path, dest / pathlib.Path(path).name)
""")
    env = os.environ.copy()
    env.update(HOME=str(home), PATH=f"{tools}:{env['PATH']}", ELVIS_STU_SSH_TARGET="mock")
    env.pop("PYTHONPATH", None)
    return root, home, env


def deploy(deployment):
    root, _, env = deployment
    return subprocess.run(
        ["bash", str(root / "scripts/deploy_to_stu.sh")],
        env=env, text=True, capture_output=True,
    )


def test_deploy_rejects_obsolete_force_option(deployment):
    root, _, env = deployment
    result = subprocess.run(
        ["bash", str(root / "scripts/deploy_to_stu.sh"), "--force"],
        env=env, text=True, capture_output=True,
    )
    assert result.returncode != 0
    assert "Usage:" in result.stderr
    assert not (root / "scripts/ensured").exists()


def test_deploy_replaces_private_configs_and_cleans_only_legacy_files(deployment):
    root, home, _ = deployment
    web, private = home / "www", home / ".elvis-lab"
    for name in NAMES:
        (web / f"{name}.ini").write_text("legacy-secret")
        (web / f"{name}.log").write_text("legacy-log")
        (web / f"{name}.pid").write_text("99999999")
        (private / f"{name}.ini").write_text("old-secret")
    (web / "operator.ini").write_text("legacy")
    (web / "init-stu.sh").write_text("legacy")
    (private / "operator.ini").write_text("old")
    (web / "unrelated.ini").write_text("keep")
    (private / "unrelated.ini").write_text("keep")

    result = deploy(deployment)

    assert result.returncode == 0, result.stderr
    assert (root / "scripts/ensured").exists()
    assert (web / "started").exists()
    assert (web / "ready").exists()
    assert private.stat().st_mode & 0o777 == 0o700
    for name in (*NAMES, "operator"):
        config = private / f"{name}.ini"
        assert config.read_text() == f"new-{name}"
        assert config.stat().st_mode & 0o777 == 0o600
        assert not (web / f"{name}.ini").exists()
    assert all(not (web / f"{name}.{ext}").exists() for name in NAMES for ext in ("pid", "log"))
    assert not (web / "init-stu.sh").exists()
    assert (web / "unrelated.ini").read_text() == "keep"
    assert (private / "unrelated.ini").read_text() == "keep"
    assert deploy(deployment).returncode == 0


@pytest.mark.parametrize("kind", ["credential", "directory", "pid", "live", "web-credential", "binary"])
def test_deploy_refuses_symlinks_and_live_pids_without_cleanup(deployment, kind):
    _, home, _ = deployment
    web, private = home / "www", home / ".elvis-lab"
    (web / "manager1.ini").write_text("keep")
    victim = home / "victim"
    victim.write_text("untouched")
    if kind == "credential":
        (private / "manager1.ini").symlink_to(victim)
    elif kind == "directory":
        private.rmdir()
        private.symlink_to(home / "www", target_is_directory=True)
    elif kind == "pid":
        (web / "manager1.pid").symlink_to(victim)
    elif kind == "live":
        (web / "manager1.pid").write_text(str(os.getpid()))
    elif kind == "web-credential":
        (web / "manager2.ini").symlink_to(victim)
    else:
        (web / "elvis-node").symlink_to(victim)

    result = deploy(deployment)

    assert result.returncode != 0
    assert victim.read_text() == "untouched"
    assert (web / "manager1.ini").read_text() == "keep"


def test_deploy_refuses_busy_ports_before_replacing_credentials(deployment):
    _, home, env = deployment
    old = home / ".elvis-lab" / "operator.ini"
    old.write_text("old")
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", 0))
        except OSError:
            pytest.skip("cannot reserve a test port")
        env["TEST_BUSY_PORT"] = str(sock.getsockname()[1])
        result = deploy(deployment)
    assert result.returncode != 0
    assert "stop-stu.sh" in result.stderr
    assert old.read_text() == "old"


@pytest.mark.parametrize("failure", ["TEST_START_FAIL", "TEST_READY_FAIL"])
def test_deploy_reports_startup_or_readiness_failure(deployment, failure):
    _, home, env = deployment
    env[failure] = "1"
    result = deploy(deployment)
    assert result.returncode != 0
    assert "stop-stu.sh" in result.stderr
    assert not (home / "www" / "ready").exists()
    assert "Deployed and started" not in result.stdout


def test_stu_script_only_runs_against_existing_nodes(tmp_path):
    shutil.copy(ROOT / "scripts" / "test-stu.sh", tmp_path)
    calls = tmp_path / "calls"
    python = tmp_path / "python3"
    executable(python, '#!/bin/sh\nprintf "%s\\n" "$*" >> "$CALLS"\n')
    env = os.environ.copy()
    env.update(PATH=f"{tmp_path}:{env['PATH']}", CALLS=str(calls))

    for _ in range(2):
        subprocess.run(["bash", str(tmp_path / "test-stu.sh")], env=env, check=True)

    assert calls.read_text().splitlines() == [
        f"{tmp_path}/test_demo.py all --stu",
    ] * 2


def test_stu_test_reports_unavailable_nodes_without_starting_them(tmp_path):
    shutil.copy(ROOT / "scripts/test-stu.sh", tmp_path)
    calls = tmp_path / "calls"
    python = tmp_path / "python3"
    executable(
        python,
        '#!/bin/sh\nprintf "%s\\n" "$*" >> "$CALLS"\n'
        'printf "Nodes did not become ready\\n" >&2\nexit 1\n',
    )
    env = os.environ.copy()
    env.update(PATH=f"{tmp_path}:{env['PATH']}", CALLS=str(calls))

    result = subprocess.run(
        ["bash", str(tmp_path / "test-stu.sh")], env=env, capture_output=True, text=True,
    )

    assert result.returncode != 0
    assert "Nodes did not become ready" in result.stderr
    assert calls.read_text().splitlines() == [f"{tmp_path}/test_demo.py all --stu"]
