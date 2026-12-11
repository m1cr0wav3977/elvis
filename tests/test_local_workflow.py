import os
import shutil
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def prepare_workspace(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for path in ("run.sh", "scripts/test-dev.sh", "scripts/configure_lab.py"):
        shutil.copy2(ROOT / path, tmp_path / path)
    (tmp_path / "docker-compose-dev.yml").write_text("services: {}\n")
    (scripts / "build.sh").write_text('#!/bin/sh\nprintf "build\\n" >> "$WORKFLOW_LOG"\n')
    (scripts / "build.sh").chmod(0o755)
    (scripts / "test_demo.py").write_text(
        'import os, pathlib, sys\n'
        'with open(os.environ["WORKFLOW_LOG"], "a") as log:\n'
        '    log.write("demo " + " ".join(sys.argv[1:]) + "\\n")\n'
        'if not pathlib.Path(os.environ["DOCKER_STATE"]).is_file():\n'
        '    sys.exit("Nodes are not running")\n'
        'if sys.argv[1:] == ["ready"] and os.environ.get("TEST_READY_FAIL"):\n'
        '    sys.exit("Nodes did not become ready")\n'
        'print("Demo completed")\n'
    )
    binary_dir = tmp_path / "bin"
    binary_dir.mkdir()
    docker = binary_dir / "docker"
    docker.write_text(
        '#!/bin/sh\n'
        'printf "docker %s\\n" "$*" >> "$WORKFLOW_LOG"\n'
        'case "$*" in\n'
        '  *" cp "*) [ -z "${TEST_COPY_FAIL:-}" ] || exit 1 ;;\n'
        '  *" start") touch "$DOCKER_STATE" ;;\n'
        '  *"logs"*) printf \'GET /health HTTP/1.1\\n\' ;;\n'
        'esac\n'
    )
    docker.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = f"{binary_dir}:{env['PATH']}"
    env["WORKFLOW_LOG"] = str(tmp_path / "workflow.log")
    env["DOCKER_STATE"] = str(tmp_path / "running")
    return env


def test_run_then_test_reuses_credentials_and_running_nodes(tmp_path):
    env = prepare_workspace(tmp_path)
    legacy = tmp_path / "configs" / "manager1.ini"
    legacy.parent.mkdir()
    legacy.write_text("user-owned legacy configuration")

    subprocess.run(["bash", "run.sh"], cwd=tmp_path, env=env, check=True, capture_output=True)
    credentials = tmp_path / ".elvis-lab"
    before = {path.name: path.read_bytes() for path in credentials.iterdir()}
    result = subprocess.run(
        ["bash", "scripts/test-dev.sh"], cwd=tmp_path, env=env,
        check=True, capture_output=True, text=True,
    )

    assert {path.name: path.read_bytes() for path in credentials.iterdir()} == before
    assert legacy.read_text() == "user-owned legacy configuration"
    log = (tmp_path / "workflow.log").read_text().splitlines()
    assert log.count("build") == 1
    create = next(i for i, line in enumerate(log) if "up --build --no-start --force-recreate" in line)
    start = next(i for i, line in enumerate(log) if line.endswith(" start"))
    copies = [
        f"docker compose -f {tmp_path}/docker-compose-dev.yml cp "
        f"{credentials}/{name}.ini {name}:/app/configs/{name}.ini"
        for role in ("manager", "worker") for number in range(1, 4)
        for name in (f"{role}{number}",)
    ]
    assert log[create + 1:start] == copies
    assert log.count("demo ready") == 1
    assert log.count("demo ") == 1
    assert "Demo completed" in result.stdout


def test_run_does_not_start_if_config_copy_fails(tmp_path):
    env = prepare_workspace(tmp_path)
    env["TEST_COPY_FAIL"] = "1"
    result = subprocess.run(
        ["bash", "run.sh"], cwd=tmp_path, env=env, capture_output=True, text=True,
    )
    assert result.returncode != 0
    assert not (tmp_path / "running").exists()
    assert "demo ready" not in (tmp_path / "workflow.log").read_text()


def test_test_dev_does_not_start_or_configure_nodes(tmp_path):
    env = prepare_workspace(tmp_path)
    result = subprocess.run(
        ["bash", "scripts/test-dev.sh"], cwd=tmp_path, env=env,
        capture_output=True, text=True,
    )
    assert result.returncode != 0
    assert "Nodes are not running" in result.stderr
    assert not (tmp_path / ".elvis-lab").exists()
    assert not (tmp_path / "running").exists()
    assert (tmp_path / "workflow.log").read_text().splitlines() == ["demo "]


def test_run_reports_readiness_failure(tmp_path):
    env = prepare_workspace(tmp_path)
    env["TEST_READY_FAIL"] = "1"
    result = subprocess.run(
        ["bash", "run.sh"], cwd=tmp_path, env=env, capture_output=True, text=True,
    )
    assert result.returncode != 0
    assert "Nodes did not become ready" in result.stderr
    assert "Nodes started." not in result.stdout


def test_run_refuses_partial_credentials_without_overwriting(tmp_path):
    env = prepare_workspace(tmp_path)
    directory = tmp_path / ".elvis-lab"
    directory.mkdir(mode=0o700)
    existing = directory / "operator.ini"
    existing.write_text("existing data")
    existing.chmod(0o600)
    result = subprocess.run(
        ["bash", "run.sh"], cwd=tmp_path, env=env, capture_output=True, text=True,
    )
    assert result.returncode != 0
    assert "Incomplete lab configuration" in result.stderr
    assert existing.read_text() == "existing data"
    assert not (tmp_path / "workflow.log").exists()
