"""Regression tests for launcher child-process supervision."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from unittest.mock import ANY, Mock
import json
import sys
import uuid

import pytest


_START_PATH = Path(__file__).parents[2] / "start.py"
_SPEC = importlib.util.spec_from_file_location("locwarp_start", _START_PATH)
assert _SPEC is not None and _SPEC.loader is not None
start = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(start)


@pytest.fixture(autouse=True)
def isolate_launcher_control(monkeypatch, tmp_path):
    """Never reset the live app's stop event or contend with its launcher lock."""
    name = f"Local\\LocWarpTestStop-{uuid.uuid4().hex}"
    monkeypatch.setattr(start, "_stop_event_name", lambda: name)
    lock = start.launcher_lock
    monkeypatch.setattr(start, "launcher_lock", lambda path=None: lock(path or tmp_path / "launcher.lock"))


@pytest.mark.parametrize("return_code", [0, 17])
def test_wait_for_port_fails_immediately_when_child_exits(
    monkeypatch,
    capsys,
    return_code,
) -> None:
    process = Mock()
    process.poll.return_value = return_code
    sleep = Mock()
    monkeypatch.setattr(start, "can_bind_port", lambda _port: True)
    monkeypatch.setattr(start.time, "sleep", sleep)

    assert not start.wait_for_port(8777, "後端", timeout=60, process=process)
    assert f"exit code {return_code}" in capsys.readouterr().out
    sleep.assert_not_called()


def test_start_backend_passes_owned_process_to_port_wait(monkeypatch) -> None:
    process = Mock()
    wait = Mock(return_value=True)
    monkeypatch.setattr(start, "can_bind_port", lambda _port: True)
    monkeypatch.setattr(start.subprocess, "Popen", Mock(return_value=process))
    monkeypatch.setattr(start, "wait_for_port", wait)
    monkeypatch.setattr(start, "procs", [])

    assert start.start_backend() is process
    wait.assert_called_once_with(start.BACKEND_PORT, "後端", process=process, launch_id=ANY)


def test_start_frontend_watches_backend_during_port_wait(monkeypatch) -> None:
    backend = Mock()
    frontend = Mock()
    wait = Mock(return_value=True)
    monkeypatch.setattr(start, "is_port_open", lambda _port: False)
    monkeypatch.setattr(start, "choose_frontend_port", lambda: start.FRONTEND_PORT)
    # The backend CI job has neither Node.js dependencies nor a local Vite.
    monkeypatch.setattr(start, "get_vite_command", lambda port: ["node", str(port)])
    monkeypatch.setattr(start.subprocess, "Popen", Mock(return_value=frontend))
    monkeypatch.setattr(start, "wait_for_port", wait)
    monkeypatch.setattr(start, "procs", [])

    assert start.start_frontend(backend) is frontend
    wait.assert_called_once_with(
        start.FRONTEND_PORT,
        "前端",
        process=frontend,
        watched_processes=(("後端", backend),),
        launch_id=ANY,
        service="frontend",
    )


def test_choose_frontend_port_falls_back_when_default_is_unavailable(monkeypatch) -> None:
    monkeypatch.setattr(
        start,
        "can_bind_port",
        lambda port: port == start.FRONTEND_FALLBACK_PORT,
    )

    assert start.choose_frontend_port() == start.FRONTEND_FALLBACK_PORT


@pytest.mark.parametrize("return_code", [0, 23])
def test_wait_for_shutdown_reports_backend_death(
    monkeypatch,
    capsys,
    return_code,
) -> None:
    backend = Mock()
    backend.poll.return_value = return_code
    monkeypatch.setattr(start, "_enter_pressed", lambda: False)

    assert not start.wait_for_shutdown(backend, poll_interval=0)
    assert f"exit code {return_code}" in capsys.readouterr().out


def test_wait_for_shutdown_accepts_enter(monkeypatch) -> None:
    backend = Mock()
    backend.poll.return_value = None
    monkeypatch.setattr(start, "_enter_pressed", lambda: True)

    assert start.wait_for_shutdown(backend, poll_interval=0)


@pytest.mark.parametrize(("clean_exit", "expected_code"), [(True, 0), (False, 1)])
def test_main_cleans_up_and_returns_expected_code(
    monkeypatch,
    clean_exit,
    expected_code,
) -> None:
    backend = Mock()
    frontend = Mock()
    backend.poll.return_value = None
    frontend.poll.return_value = None
    cleanup = Mock()
    wait = Mock(return_value=clean_exit)
    start_frontend = Mock(return_value=frontend)

    monkeypatch.setattr(start.os, "system", lambda _command: 0)
    monkeypatch.setattr(start, "print_banner", lambda: None)
    monkeypatch.setattr(start, "open_existing_instance", lambda: False)
    monkeypatch.setattr(start, "check_admin", lambda: True)
    monkeypatch.setattr(start, "check_tool", lambda *_args: True)
    monkeypatch.setattr(start, "install_backend", lambda: None)
    monkeypatch.setattr(start, "install_frontend", lambda: None)
    monkeypatch.setattr(start, "start_backend", lambda: backend)
    monkeypatch.setattr(start, "start_frontend", start_frontend)
    monkeypatch.setattr(start.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(start.webbrowser, "open", lambda _url: None)
    monkeypatch.setattr(start, "wait_for_shutdown", wait)
    monkeypatch.setattr(start, "cleanup", cleanup)

    assert start.main() == expected_code
    start_frontend.assert_called_once_with(backend)
    wait.assert_called_once_with(backend, frontend)
    cleanup.assert_called_once_with()


def test_main_cleans_up_when_backend_fails_to_start(monkeypatch) -> None:
    cleanup = Mock()
    start_frontend = Mock()
    wait = Mock()

    monkeypatch.setattr(start.os, "system", lambda _command: 0)
    monkeypatch.setattr(start, "print_banner", lambda: None)
    monkeypatch.setattr(start, "open_existing_instance", lambda: False)
    monkeypatch.setattr(start, "check_admin", lambda: True)
    monkeypatch.setattr(start, "check_tool", lambda *_args: True)
    monkeypatch.setattr(start, "install_backend", lambda: None)
    monkeypatch.setattr(start, "install_frontend", lambda: None)
    monkeypatch.setattr(start, "start_backend", lambda: None)
    monkeypatch.setattr(start, "start_frontend", start_frontend)
    monkeypatch.setattr(start, "wait_for_shutdown", wait)
    monkeypatch.setattr(start, "cleanup", cleanup)
    monkeypatch.setattr("builtins.input", lambda *_args: "")

    assert start.main() == 1
    cleanup.assert_called_once_with()
    start_frontend.assert_not_called()
    wait.assert_not_called()


def test_start_backend_refuses_occupied_port_without_spawning(monkeypatch):
    spawn = Mock()
    monkeypatch.setattr(start, "can_bind_port", lambda _port: False)
    monkeypatch.setattr(start.subprocess, "Popen", spawn)

    assert start.start_backend() is None
    spawn.assert_not_called()


def test_frontend_uses_fallback_without_killing_existing_service(monkeypatch):
    frontend = Mock()
    monkeypatch.setattr(start, "FRONTEND_PORT", 5173)
    monkeypatch.setattr(start, "is_port_open", lambda _port: True)
    monkeypatch.setattr(start, "choose_frontend_port", lambda: 3001)
    monkeypatch.setattr(start, "get_vite_command", lambda port: ["node", str(port)])
    monkeypatch.setattr(start.subprocess, "Popen", Mock(return_value=frontend))
    monkeypatch.setattr(start, "wait_for_port", Mock(return_value=True))
    monkeypatch.setattr(start, "procs", [])
    run = Mock()
    monkeypatch.setattr(start.subprocess, "run", run)

    assert start.start_frontend() is frontend
    assert start.FRONTEND_PORT == 3001
    run.assert_not_called()


def test_existing_listener_is_not_ready_for_unrelated_child(monkeypatch):
    child = Mock()
    child.poll.side_effect = [None, 3]
    monkeypatch.setattr(start, "is_port_open", lambda _port: True)
    monkeypatch.setattr(start, "is_service_ready", lambda *_args: False, raising=False)
    monkeypatch.setattr(start.time, "sleep", lambda _seconds: None)

    assert not start.wait_for_port(8777, "後端", process=child)


def test_wait_for_shutdown_reports_frontend_death(monkeypatch, capsys):
    backend = Mock()
    backend.poll.return_value = None
    frontend = Mock()
    frontend.poll.return_value = 1
    monkeypatch.setattr(start, "_enter_pressed", lambda: False)

    assert not start.wait_for_shutdown(backend, frontend, poll_interval=0)
    assert "前端" in capsys.readouterr().out


def test_cleanup_only_stops_owned_children(monkeypatch):
    child = Mock()
    child.poll.return_value = None
    monkeypatch.setattr(start, "procs", [child])
    run = Mock()
    monkeypatch.setattr(start.subprocess, "run", run)

    start.cleanup()

    child.terminate.assert_called_once_with()
    child.wait.assert_called_once_with(timeout=5)
    run.assert_not_called()
    assert start.procs == []


def test_cleanup_reports_and_keeps_child_when_stop_fails(monkeypatch, capsys):
    child = Mock()
    child.poll.return_value = None
    child.terminate.side_effect = OSError("denied")
    child.kill.side_effect = OSError("denied")
    monkeypatch.setattr(start, "procs", [child])

    start.cleanup()

    assert start.procs == [child]
    output = capsys.readouterr().out
    assert "無法停止程序" in output
    assert "已停止。再見" not in output


def test_launcher_lock_rejects_duplicate_and_releases(tmp_path):
    lock_path = tmp_path / "launcher.lock"
    with start.launcher_lock(lock_path) as first:
        assert first
        with start.launcher_lock(lock_path) as second:
            assert not second
    with start.launcher_lock(lock_path) as restarted:
        assert restarted


def test_http_readiness_works_through_virtualenv_python_redirector():
    """Use the real interpreter; Windows venv Popen.pid differs from os.getpid()."""
    launch_id = uuid.uuid4().hex
    code = '''import json, os
from http.server import BaseHTTPRequestHandler, HTTPServer
class Handler(BaseHTTPRequestHandler):
 def do_GET(self):
  body=json.dumps(dict(name='LocWarp',service='backend',launch_id=os.environ['LOCWARP_LAUNCH_ID'],pid=os.getpid())).encode()
  self.send_response(200); self.send_header('Content-Length',str(len(body))); self.end_headers(); self.wfile.write(body)
 def log_message(self,*args): pass
server=HTTPServer(('127.0.0.1',0),Handler)
server.timeout=3
print(json.dumps(dict(port=server.server_port,pid=os.getpid())),flush=True)
server.handle_request()
server.server_close()
'''
    child = start.subprocess.Popen(
        [sys.executable, "-u", "-c", code],
        env={**start.os.environ, "LOCWARP_LAUNCH_ID": launch_id},
        stdout=start.subprocess.PIPE, text=True,
    )
    try:
        identity = json.loads(child.stdout.readline())
        # Keep the server alive until the HTTP response; don't compare its PID
        # to the redirector process returned by Popen on Windows.
        assert start.is_service_ready(identity["port"], launch_id, "backend")
        child.wait(timeout=5)
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)


@pytest.mark.parametrize("failed_service", ["backend", "frontend"])
def test_main_does_not_announce_ready_after_child_dies(monkeypatch, capsys, failed_service):
    backend, frontend = Mock(), Mock()
    backend.poll.return_value = 3 if failed_service == "backend" else None
    frontend.poll.return_value = 1 if failed_service == "frontend" else None
    browser = Mock()
    monkeypatch.setattr(start.os, "system", lambda _command: 0)
    monkeypatch.setattr(start, "print_banner", lambda: None)
    monkeypatch.setattr(start, "open_existing_instance", lambda: False)
    monkeypatch.setattr(start, "check_admin", lambda: True)
    monkeypatch.setattr(start, "check_tool", lambda *_args: True)
    monkeypatch.setattr(start, "install_backend", lambda: True)
    monkeypatch.setattr(start, "install_frontend", lambda: None)
    monkeypatch.setattr(start, "start_backend", lambda: backend)
    monkeypatch.setattr(start, "start_frontend", lambda _backend: frontend)
    monkeypatch.setattr(start.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(start.webbrowser, "open", browser)
    monkeypatch.setattr(start, "cleanup", Mock())

    assert start.main() == 1
    browser.assert_not_called()
    assert "LocWarp 已就緒" not in capsys.readouterr().out


def test_duplicate_launcher_does_not_start_or_cleanup(monkeypatch):
    launch, cleanup = Mock(), Mock()
    monkeypatch.setattr(start, "_main", launch)
    monkeypatch.setattr(start, "cleanup", cleanup)
    monkeypatch.setattr(start, "open_existing_instance", lambda: False)
    with start.launcher_lock() as acquired:
        assert acquired
        assert start.main() == 0
    launch.assert_not_called()
    cleanup.assert_not_called()


def test_owned_listener_is_ready(monkeypatch):
    child = Mock()
    child.poll.return_value = None
    monkeypatch.setattr(start, "is_port_open", lambda _port: True)
    ownership = Mock(return_value=True)
    monkeypatch.setattr(start, "is_service_ready", ownership, raising=False)

    assert start.wait_for_port(8777, "後端", process=child, launch_id="this-launch")
    ownership.assert_called_once_with(8777, "this-launch", "backend")


@pytest.mark.parametrize("payload", [
    '{"name":"LocWarp","service":"backend","launch_id":"old-launch"}',
    '{"name":"LocWarp","service":"frontend","launch_id":"this-launch"}',
    '{"name":"Other","service":"backend","launch_id":"this-launch"}',
    '{"name":"LocWarp","status":"running"}', 'null', 'invalid',
])
def test_wrong_or_old_http_service_is_not_ready(monkeypatch, payload):
    monkeypatch.setattr(start, "read_local_service", lambda *_args: payload)
    assert not start.is_service_ready(8777, "this-launch", "backend")


def test_child_death_during_http_probe_is_not_ready(monkeypatch):
    child = Mock()
    child.poll.side_effect = [None, 3, 3]
    monkeypatch.setattr(start, "is_service_ready", lambda *_args: True, raising=False)
    assert not start.wait_for_port(8777, "後端", process=child, launch_id="this-launch")


@pytest.mark.parametrize("port", [5173, 3001])
def test_existing_locwarp_is_found_on_default_or_fallback_port(monkeypatch, port):
    def read(candidate):
        if candidate == 8777:
            return '{"name":"LocWarp","status":"running"}'
        if candidate == port:
            return '<title>LocWarp</title><script src="/@vite/client"></script>'
        return None

    monkeypatch.setattr(start, "FRONTEND_PORT", 5173)
    monkeypatch.setattr(start, "read_local_service", read)
    assert start.find_existing_instance() == f"http://localhost:{port}"


@pytest.mark.parametrize("identity", ['{}', 'null', '[]', 'invalid', '{"name":"Other","status":"running"}'])
def test_unrelated_backend_is_not_reused(monkeypatch, identity):
    monkeypatch.setattr(start, "read_local_service", lambda _port: identity)
    assert start.find_existing_instance() is None


def test_unrelated_frontend_is_not_reused(monkeypatch):
    monkeypatch.setattr(start, "read_local_service", lambda port:
        '{"name":"LocWarp","status":"running"}' if port == 8777
        else '<title>Other</title><script src="/@vite/client"></script>')
    assert start.find_existing_instance() is None


def test_malformed_http_service_is_skipped(monkeypatch):
    opener = Mock()
    opener.open.side_effect = start.HTTPException("malformed HTTP response")
    monkeypatch.setattr(start.urllib.request, "build_opener", Mock(return_value=opener))
    assert start.read_local_service(3001) is None


def test_main_reuses_existing_app_without_spawning_or_cleanup(monkeypatch):
    spawn, cleanup = Mock(), Mock()
    monkeypatch.setattr(start.os, "system", lambda _command: 0)
    monkeypatch.setattr(start, "open_existing_instance", lambda: True)
    monkeypatch.setattr(start, "install_backend", spawn)
    monkeypatch.setattr(start, "cleanup", cleanup)
    assert start.main() == 0
    spawn.assert_not_called()
    cleanup.assert_not_called()
