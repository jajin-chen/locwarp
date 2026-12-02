"""Stopping LocWarp must not depend on its console window or selected ports."""

from pathlib import Path
from unittest.mock import Mock
import sys
import uuid

import psutil
import pytest

ROOT = Path(__file__).parents[2]
sys.path.insert(0, str(ROOT))
import start
import stop


@pytest.fixture(autouse=True)
def isolate_stop_control(monkeypatch):
    """No test may signal a running user's LocWarp or probe its backend."""
    name = f"Local\\LocWarpTestStop-{uuid.uuid4().hex}"
    monkeypatch.setattr(start, "_stop_event_name", lambda: name)
    monkeypatch.setattr(start, "read_local_service", lambda _port: None)


def process(name, cwd, args):
    proc = Mock()
    proc.name.return_value = name
    proc.cwd.return_value = str(cwd)
    proc.cmdline.return_value = args
    proc.create_time.return_value = 100.0
    proc.is_running.return_value = True
    return proc


@pytest.mark.parametrize(("cwd", "args", "role"), [
    (ROOT / "backend", ["python.exe", "main.py"], "backend"),
    (ROOT, ["python.exe", str(ROOT / "backend/main.py")], "backend"),
    (ROOT / "backend", ["python.exe", "-m", "uvicorn", "main:app"], "backend"),
    (ROOT, ["python.exe", "start.py"], "launcher"),
    (ROOT / "backend", ["python.exe", "-u", "-m", "core.userspace_worker"], "worker"),
])
def test_classifies_only_workspace_python_entrypoints(cwd, args, role):
    assert stop.process_role(process("python.exe", cwd, args)) == role


@pytest.mark.parametrize("port", [5173, 3001, 3019])
def test_vite_identity_does_not_depend_on_port(port):
    proc = process("node.exe", ROOT / "frontend", [
        "node.exe", str(ROOT / "frontend/node_modules/vite/bin/vite.js"), "--port", str(port)
    ])
    assert stop.process_role(proc) == "frontend"


@pytest.mark.parametrize(("name", "cwd", "args"), [
    ("python.exe", ROOT.parent / "other/backend", ["python.exe", "main.py"]),
    ("python.exe", ROOT / "backend", ["python.exe", "unrelated.py"]),
    ("python.exe", ROOT / "backend", ["python.exe", "-c", "print('main.py')"]),
    ("python.exe", ROOT / "backend", ["python.exe", "-c", "pass", "-m", "core.userspace_worker"]),
    ("python.exe", ROOT, ["python.exe", "-m", "uvicorn", "main:app"]),
    ("node.exe", ROOT / "frontend", ["node.exe", "unrelated.js", "--port", "5173"]),
    ("node.exe", ROOT.parent / "other/frontend", ["node.exe", "node_modules/vite/bin/vite.js"]),
    ("node.exe", ROOT.parent / "other/frontend", ["node.exe", str(ROOT / "frontend/node_modules/vite/bin/vite.js")]),
])
def test_unrelated_process_is_never_a_stop_target(name, cwd, args):
    assert stop.process_role(process(name, cwd, args)) is None


def test_stop_target_checks_create_time_before_termination(monkeypatch):
    proc = process("python.exe", ROOT / "backend", ["python.exe", "main.py"])
    target = stop.Target(proc, "backend", 99.0)
    assert stop.stop_target(target)
    proc.terminate.assert_not_called()
    proc.kill.assert_not_called()


def test_termination_failure_is_reported_and_returns_false(capsys):
    proc = process("python.exe", ROOT / "backend", ["python.exe", "main.py"])
    proc.terminate.side_effect = psutil.AccessDenied(123)
    assert not stop.stop_target(stop.Target(proc, "backend", 100.0))
    assert "失敗" in capsys.readouterr().out


def test_graceful_request_makes_launcher_wait_end_without_keyboard(monkeypatch):
    monkeypatch.setattr(start, "stop_requested", lambda: True)
    backend = Mock()
    backend.poll.return_value = None
    assert start.wait_for_shutdown(backend, poll_interval=0)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows named event")
def test_stop_event_round_trip():
    with start.stop_control():
        assert not start.stop_requested()
        assert start.request_stop()
        assert start.stop_requested()
    assert not start.request_stop()


def test_failed_stop_does_not_print_success(monkeypatch, capsys):
    proc = process("python.exe", ROOT / "backend", ["python.exe", "main.py"])
    target = stop.Target(proc, "backend", 100.0)
    monkeypatch.setattr(stop, "discover_targets", lambda: ([target], []))
    monkeypatch.setattr(stop, "stop_target", lambda _target: False)
    monkeypatch.setattr(start, "request_stop", lambda: False)
    assert stop.main() == 1
    assert "LocWarp 已停止" not in capsys.readouterr().out


def test_stop_waits_for_process_exit():
    proc = process("node.exe", ROOT / "frontend", ["node.exe", str(ROOT / "frontend/node_modules/vite/bin/vite.js")])
    assert stop.stop_target(stop.Target(proc, "frontend", 100.0))
    proc.terminate.assert_called_once_with()
    proc.wait.assert_called_once_with(timeout=5)


def test_unreadable_processes_prevent_false_success(monkeypatch, capsys):
    monkeypatch.setattr(stop, "discover_targets", lambda: ([], [123]))
    monkeypatch.setattr(start, "request_stop", lambda: False)
    monkeypatch.setattr(start, "read_local_service", lambda _port: None)
    assert stop.main() == 1
    assert "沒有發現" not in capsys.readouterr().out


def test_already_stopped_is_successful(monkeypatch, capsys):
    monkeypatch.setattr(stop, "discover_targets", lambda: ([], []))
    monkeypatch.setattr(start, "request_stop", lambda: False)
    monkeypatch.setattr(start, "read_local_service", lambda _port: None)
    assert stop.main() == 0
    assert "沒有發現" in capsys.readouterr().out


@pytest.mark.parametrize("phase", ["backend", "frontend"])
def test_stop_during_startup_returns_without_console_input(monkeypatch, phase):
    requested = [False]
    monkeypatch.setattr(start.os, "system", lambda _cmd: 0)
    monkeypatch.setattr(start, "open_existing_instance", lambda: False)
    monkeypatch.setattr(start, "check_admin", lambda: True)
    monkeypatch.setattr(start, "check_tool", lambda *_args: True)
    monkeypatch.setattr(start, "install_backend", lambda: True)
    monkeypatch.setattr(start, "install_frontend", lambda: True)
    monkeypatch.setattr(start, "stop_requested", lambda: requested[0])
    def cancel(*_args):
        requested[0] = True
        return None
    monkeypatch.setattr(start, "start_backend", cancel if phase == "backend" else lambda: Mock())
    monkeypatch.setattr(start, "start_frontend", cancel)
    monkeypatch.setattr(start, "cleanup", Mock())
    keyboard = Mock(side_effect=AssertionError("must not wait for hidden console"))
    monkeypatch.setattr("builtins.input", keyboard)
    assert start._main() == 0
    keyboard.assert_not_called()
