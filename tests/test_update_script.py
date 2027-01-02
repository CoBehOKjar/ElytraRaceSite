import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "docs/update.sh"


def run(directory: Path, *args: str, **kwargs: object) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        args, cwd=directory, text=True, capture_output=True, **kwargs
    )


@pytest.fixture
def server(tmp_path: Path) -> Path:
    origin = tmp_path / "origin"
    origin.mkdir()
    run(origin, "git", "init", "-b", "main", check=True)
    run(origin, "git", "config", "user.email", "test@example.org", check=True)
    run(origin, "git", "config", "user.name", "Test", check=True)
    (origin / "app.py").write_text("v1")
    run(origin, "git", "add", ".", check=True)
    run(origin, "git", "commit", "-m", "initial", check=True)
    root = tmp_path / "server"
    run(tmp_path, "git", "clone", str(origin), str(root), check=True)
    (root / ".env").write_text("DJANGO_DEBUG=0")
    (root / "compose.override.yaml").touch()
    (root / "update.sh").write_text(
        SCRIPT.read_text().replace("cd /opt/elytra", "cd .").replace("/usr/local/sbin/", "./")
    )
    for name, body in {
        "elytra-backup": 'git rev-parse HEAD > backup\nexit "${BACKUP_STATUS:-0}"',
        "curl": 'echo "${HTTP_STATUS:-200}"',
        "docker": """
case "$*" in
  "compose config --format json")
    echo '{"services":{"web":{"ports":[{"host_ip":"127.0.0.1","published":"8000","target":8000}]}}}'
    ;;
  "compose port web 8000") echo 127.0.0.1:8000 ;;
  "compose build web worker") exit "${BUILD_STATUS:-0}" ;;
esac
""",
    }.items():
        command = root / name
        command.write_text('#!/bin/bash\necho "$0 $*" >> calls\n' + body)
        command.chmod(0o700)
    return root


def publish(server: Path, filename: str = "app.py") -> None:
    origin = server.parent / "origin"
    (origin / filename).write_text("v2")
    run(origin, "git", "add", ".", check=True)
    run(origin, "git", "commit", "-m", "update", check=True)


def update(server: Path, *args: str, **options: str) -> subprocess.CompletedProcess[str]:
    return run(
        server,
        "bash",
        "update.sh",
        *args,
        "race.example.org",
        input="yes\nyes\nyes\n",
        env={**os.environ, "PATH": f"{server}:{os.environ['PATH']}", **options},
    )


def test_update_sequence(server: Path) -> None:
    publish(server)
    previous = run(server, "git", "rev-parse", "HEAD", check=True).stdout
    result = update(server)
    assert result.returncode == 0, result.stderr
    assert (server / "backup").read_text() == previous
    assert (server / "app.py").read_text() == "v2"
    calls = (server / "calls").read_text()
    steps = [
        "elytra-backup",
        "build web worker",
        "check --deploy",
        "migrate --plan",
        "stop worker",
        "up -d --no-build --force-recreate --wait web worker",
        "migrate --check",
        "https://race.example.org/accounts/login/",
        "site-icon.png",
    ]
    positions = [calls.index(step) for step in steps]
    assert positions == sorted(positions)


@pytest.mark.parametrize("docs", [True, False])
def test_no_rebuild(server: Path, docs: bool) -> None:
    if docs:
        publish(server, "README.md")
    assert update(server).returncode == 0
    assert (server / "README.md").exists() == docs
    assert not (server / "backup").exists()
    assert "compose build" not in (server / "calls").read_text()


def test_preserves_local_changes(server: Path) -> None:
    publish(server)
    (server / "app.py").write_text("local")
    assert update(server).returncode != 0
    assert (server / "app.py").read_text() == "local"


def test_failed_backup_prevents_merge(server: Path) -> None:
    publish(server)
    assert update(server, BACKUP_STATUS="1").returncode != 0
    assert (server / "app.py").read_text() == "v1"


def test_resume_after_build_failure(server: Path) -> None:
    publish(server)
    assert update(server, BUILD_STATUS="1").returncode != 0
    assert "stop worker" not in (server / "calls").read_text()
    assert update(server, "--resume").returncode == 0
    assert (server / "calls").read_text().count("elytra-backup") == 1


def test_rejects_redirect(server: Path) -> None:
    publish(server)
    assert update(server, HTTP_STATUS="301").returncode != 0


def test_public_port_prevents_restart(server: Path) -> None:
    publish(server)
    docker = server / "docker"
    docker.write_text(docker.read_text().replace("127.0.0.1", "0.0.0.0"))  # noqa: S104
    assert update(server).returncode != 0
    assert "compose build" not in (server / "calls").read_text()


def test_decline_migrations(server: Path) -> None:
    publish(server)
    result = run(
        server,
        "bash",
        "update.sh",
        input="yes\nno\n",
        env={**os.environ, "PATH": f"{server}:{os.environ['PATH']}"},
    )
    assert result.returncode != 0
    calls = (server / "calls").read_text()
    assert "migrate --plan" in calls
    assert "stop worker" not in calls
