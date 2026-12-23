"""Shared fixtures & helpers for the pytest suite."""
import os
import shutil
import tempfile
from pathlib import Path

import pytest

DATA_DIR = Path(__file__).parent / "data"

# Stands in for the system ssh. Every call is logged; a probe of host X prints
# $FAKE_SSH_DIR/X (missing file: connection refused).
FAKE_SSH = r"""#!/bin/sh
echo "$*" >> "$FAKE_SSH_DIR/calls.log"
case " $* " in *" -O "*) exit 0;; esac
alias=
for arg in "$@"; do
  [ "$arg" = /bin/sh ] && break
  alias=$arg
done
cat > /dev/null
if [ -f "$FAKE_SSH_DIR/$alias" ]; then cat "$FAKE_SSH_DIR/$alias"; exit 0; fi
echo "ssh: connect to host $alias port 22: Connection refused" >&2
exit 255
"""


def _load_fixture(name: str) -> str:
    return (DATA_DIR / name).read_text(encoding="utf-8")


@pytest.fixture
def load_fixture():
    """Loader for the shared raw-output fixtures under tests/data/."""
    return _load_fixture


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch, tmp_path_factory):
    """No test may touch the developer's settings, desktop, or the control
    directory of a gtop-tui that is running right now."""
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    control_dir = tempfile.mkdtemp(prefix="gtop-test-", dir="/tmp")
    monkeypatch.setattr("gtop.ssh_client.default_control_dir", lambda: control_dir)
    monkeypatch.setattr("gtop.desktop_notify.Popen", _no_desktop)
    yield
    shutil.rmtree(control_dir, ignore_errors=True)


def _no_desktop(*args, **kwargs):
    raise AssertionError(f"a test tried to start a desktop notification: {args}")


class FakeSSH:
    def __init__(self, directory: Path):
        self.directory = directory

    def host(self, alias: str, output: str) -> None:
        (self.directory / alias).write_text(output, encoding="utf-8")

    @property
    def calls(self) -> list[str]:
        log = self.directory / "calls.log"
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


@pytest.fixture
def fake_ssh(monkeypatch, tmp_path_factory):
    """Puts a fake `ssh` first on PATH, also for subprocesses."""
    bin_dir = tmp_path_factory.mktemp("bin")
    data_dir = tmp_path_factory.mktemp("fake-ssh")
    script = bin_dir / "ssh"
    script.write_text(FAKE_SSH, encoding="utf-8")
    script.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_SSH_DIR", str(data_dir))
    return FakeSSH(data_dir)
