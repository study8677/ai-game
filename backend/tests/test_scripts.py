import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ("start-dev.sh", "status-dev.sh", "stop-dev.sh", "dev-common.sh")


@pytest.mark.parametrize("name", SCRIPTS)
def test_script(name):
    path = ROOT / name
    subprocess.run(["bash", "-n", path], check=True)
    if name != "dev-common.sh":
        assert os.access(path, os.X_OK)
    script = path.read_text()
    assert "set -euo pipefail" in script
    assert not re.search(r"\b(pkill|killall|lsof|eval)\b", script)


@pytest.fixture
def project(tmp_path, monkeypatch):
    for name in SCRIPTS:
        shutil.copy2(ROOT / name, tmp_path / name)
    for key in ("BACKEND_PORT", "FRONTEND_PORT", "BACKEND_HOST", "STARTUP_TIMEOUT"):
        monkeypatch.delenv(key, raising=False)
    return tmp_path


def run(project, name):
    return subprocess.run([project / name], capture_output=True, text=True, timeout=5)


def test_missing_services_and_safe_config(project):
    result = run(project, "status-dev.sh")
    assert result.returncode == 1 and "8000" in result.stdout and "5173" in result.stdout
    (project / ".env").write_bytes(b'BACKEND_PORT = "8900"\r\n')
    (project / "config.env").write_bytes(
        b"# demo\r\nBACKEND_PORT=1111\r\nFRONTEND_PORT='5111' # local\r\n"
        b"DEEPSEEK_API_KEY=$(touch should-not-exist) * test\r\nPATH=broken"
    )
    result = run(project, "status-dev.sh")
    assert result.returncode == 1
    assert "8900" in result.stdout and "5111" in result.stdout
    assert not (project / "should-not-exist").exists()
    assert "DEEPSEEK" not in result.stdout
    assert run(project, "stop-dev.sh").returncode == 0


def test_invalid_port_rejected_before_start(project):
    (project / "config.env").write_text("BACKEND_PORT=$(touch should-not-exist)")
    assert run(project, "start-dev.sh").returncode != 0
    assert not (project / "should-not-exist").exists()


def write_tool(path, body):
    path.write_text("#!/usr/bin/env bash\nset -eu\n" + body + "\n")
    path.chmod(0o755)


@pytest.fixture
def startup(project, monkeypatch):
    # Run the real startup script with isolated tools, no network or live servers.
    tools = project / "tools"
    tools.mkdir()
    for name in ("bash", "dirname", "mkdir", "rmdir"):
        (tools / name).symlink_to(shutil.which(name))
    for name in ("curl", "node", "ps", "nohup"):
        write_tool(tools / name, "exit 0")
    (project / "backend").mkdir()
    (project / "backend/requirements.txt").write_text("fastapi\n")
    (project / "frontend/node_modules/vite/bin").mkdir(parents=True)
    with (project / "dev-common.sh").open("a") as common:
        common.write("\nhealthy() { return 0; }\n")
    monkeypatch.setenv("PATH", str(tools))
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setenv("TEST_PYTHON", sys.executable)
    return project


def test_missing_tools_at_first_start(startup):
    result = run(startup, "start-dev.sh")
    assert result.returncode == 1 and "缺少 npm" in result.stderr
    (startup / "frontend/node_modules/vite/bin/vite.js").touch()
    result = run(startup, "start-dev.sh")
    assert result.returncode == 1 and "缺少 python3" in result.stderr
    assert not (startup / ".run/starting").exists()
    assert '${started[@]+"${started[@]}"}' in (startup / "start-dev.sh").read_text()


@pytest.mark.parametrize("installer", ["uv", "pip"])
def test_startup_installs_only_when_needed(startup, installer):
    tools = startup / "tools"
    env = startup / ".venv"
    (env / "bin").mkdir(parents=True)
    write_tool(
        env / "bin/python",
        """
        case "$1" in
            -) exit 0 ;;  # Skip binding real ports.
            -m) [[ "$2 $3" == "pip install" ]]; echo pip >> installs; : > installed ;;
            -c) if [[ "$2" == *fastapi* ]]; then
                    for module in html5lib tree_sitter tree_sitter_javascript; do
                        [[ "$2" =~ (^|[[:space:],])$module([[:space:],]|$) ]]
                    done
                    [[ -f installed ]]
                else
                    exec "$TEST_PYTHON" "$@"
                fi ;;
            *) exit 1 ;;
        esac
        """,
    )
    if installer == "uv":
        write_tool(
            tools / "uv", '[[ "$1 $2" == "pip install" ]]; echo uv >> installs; : > installed'
        )
    write_tool(
        tools / "npm",
        """
        [[ "$*" == ci && -z "${DEEPSEEK_API_KEY+x}" ]]
        echo npm >> ../installs
        : > node_modules/vite/bin/vite.js
        """,
    )

    def start():
        result = run(startup, "start-dev.sh")
        assert result.returncode == 0, result.stderr
        assert not (startup / ".run/starting").exists()
        for service in ("backend", "frontend"):
            (startup / f".run/{service}.pid").unlink()
        return (startup / "installs").read_text().splitlines()

    assert start() == [installer, "npm"]
    requirements = startup / "backend/requirements.txt"
    stamp = env / ".requirements.sha256"
    assert stamp.read_text().strip() == hashlib.sha256(requirements.read_bytes()).hexdigest()
    (tools / "npm").unlink()
    assert start() == [installer, "npm"]
    requirements.write_text("fastapi\nhttpx\n")
    assert start() == [installer, "npm", installer]
    assert stamp.read_text().strip() == hashlib.sha256(requirements.read_bytes()).hexdigest()
    (startup / "installed").unlink()
    assert start() == [installer, "npm", installer, installer]


def test_refuses_unrelated_process_and_bad_pid(project):
    state = project / ".run"
    state.mkdir()
    with subprocess.Popen(["sleep", "15"]) as unrelated:
        try:
            (state / "backend.pid").write_text(str(unrelated.pid))
            (state / "frontend.pid").write_text("-1")
            result = run(project, "stop-dev.sh")
            assert result.returncode != 0
            assert "拒绝" in result.stderr
            assert unrelated.poll() is None
        finally:
            unrelated.terminate()
