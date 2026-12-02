"""Entry-point behaviour of the per-iPhone userspace child process."""
import asyncio
import io
import json
import logging
import sys
import warnings
from types import SimpleNamespace

import pytest

from core import userspace_worker as worker

WORKER_LOGGER = "core.userspace_worker"
CONFIG = {"udid": "phone", "ip": "192.0.2.1", "port": 5000, "token": "a" * 64}


def _feed_config(monkeypatch, config=CONFIG):
    line = json.dumps(config).encode() + b"\n"
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(line)))


def _worker_records(caplog):
    return [record for record in caplog.records if record.name == WORKER_LOGGER]


def test_main_runs_on_selector_loop_without_deprecated_policy(monkeypatch):
    """Python 3.16 removes the event-loop policy API the child used to call."""
    loops = []

    async def fake_run(config):
        loops.append(asyncio.get_running_loop())

    monkeypatch.setattr(worker, "run", fake_run)
    _feed_config(monkeypatch)

    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        assert worker.main() == 0

    assert len(loops) == 1
    if sys.platform == "win32":
        # The child has always used a selector loop on Windows; removing the
        # deprecated policy call must not silently switch it to the proactor.
        assert isinstance(loops[0], asyncio.SelectorEventLoop)


def test_unreachable_device_is_reported_in_one_line(monkeypatch, capsys, caplog):
    """A routine connect timeout must not flood the backend log with a traceback."""

    async def fake_run(config):
        raise TimeoutError

    monkeypatch.setattr(worker, "run", fake_run)
    _feed_config(monkeypatch)

    with caplog.at_level(logging.WARNING, logger=WORKER_LOGGER):
        assert worker.main() == 1

    response = json.loads(capsys.readouterr().out)
    assert response == {
        "status": "error",
        "error": "TimeoutError: no response from 192.0.2.1:5000",
    }
    records = _worker_records(caplog)
    assert len(records) == 1
    assert records[0].exc_info is None
    assert "TimeoutError: no response from 192.0.2.1:5000" in records[0].getMessage()


def test_device_error_message_is_preserved(monkeypatch, capsys, caplog):
    async def fake_run(config):
        raise ConnectionRefusedError("device refused the tunnel")

    monkeypatch.setattr(worker, "run", fake_run)
    _feed_config(monkeypatch)

    with caplog.at_level(logging.WARNING, logger=WORKER_LOGGER):
        assert worker.main() == 1

    response = json.loads(capsys.readouterr().out)
    assert response["error"] == "ConnectionRefusedError: device refused the tunnel"
    records = _worker_records(caplog)
    assert len(records) == 1
    assert records[0].exc_info is None


def test_empty_non_timeout_failure_is_not_blamed_on_the_network(monkeypatch, capsys):
    """A pairing rejection also has no message, but the phone did answer."""

    class PairingRejected(Exception):
        pass

    async def fake_run(config):
        raise PairingRejected

    monkeypatch.setattr(worker, "run", fake_run)
    _feed_config(monkeypatch)

    assert worker.main() == 1
    assert json.loads(capsys.readouterr().out) == {"status": "error", "error": "PairingRejected: "}


@pytest.mark.parametrize("failure", [
    ValueError("boom"),
    # Local faults are OSErrors too, but they are bugs to trace, not a phone
    # that is merely out of reach.
    PermissionError("pair record unreadable"),
    OSError("relay bind failed"),
])
def test_unexpected_failure_keeps_its_traceback(monkeypatch, capsys, caplog, failure):
    async def fake_run(config):
        raise failure

    monkeypatch.setattr(worker, "run", fake_run)
    _feed_config(monkeypatch)

    with caplog.at_level(logging.WARNING, logger=WORKER_LOGGER):
        assert worker.main() == 1

    assert json.loads(capsys.readouterr().out) == {
        "status": "error", "error": f"{type(failure).__name__}: {failure}"}
    records = _worker_records(caplog)
    assert len(records) == 1
    assert records[0].exc_info is not None


def _pairing_service(monkeypatch, *, set_keepalive, writer):
    """Install a paired control service whose tunnel start ends the session."""
    from contextlib import asynccontextmanager

    from pymobiledevice3.remote import tunnel_service

    class Service:
        @asynccontextmanager
        async def start_tcp_tunnel(self):
            raise ConnectionError("tunnel start reached")
            yield

        async def close(self):
            pass

    service = Service()
    if writer is not None:
        service.writer = writer

    async def pairing(*args):
        return service

    monkeypatch.setattr(
        tunnel_service, "create_core_device_tunnel_service_using_remotepairing", pairing)
    monkeypatch.setattr(tunnel_service, "USE_USERSPACE_TUNNEL", False)
    monkeypatch.setattr(tunnel_service, "OSUTIL", SimpleNamespace(set_keepalive=set_keepalive))


async def test_session_probes_the_control_connection(monkeypatch):
    """A napping iPhone wakes for its control connection, so keep it probed."""
    control_socket = object()
    probed = []
    writer = SimpleNamespace(
        get_extra_info=lambda name: control_socket if name == "socket" else None)
    _pairing_service(monkeypatch, set_keepalive=probed.append, writer=writer)

    with pytest.raises(ConnectionError, match="tunnel start reached"):
        await worker._session(CONFIG, asyncio.Event())

    assert probed == [control_socket]


@pytest.mark.parametrize("writer", [None, SimpleNamespace(get_extra_info=lambda name: None)])
async def test_session_starts_the_tunnel_without_a_control_socket(monkeypatch, caplog, writer):
    probed = []
    _pairing_service(monkeypatch, set_keepalive=probed.append, writer=writer)

    with caplog.at_level(logging.WARNING, logger=WORKER_LOGGER):
        with pytest.raises(ConnectionError, match="tunnel start reached"):
            await worker._session(CONFIG, asyncio.Event())

    assert probed == []
    assert len(_worker_records(caplog)) == 1
    assert "keepalive" in _worker_records(caplog)[0].getMessage()


async def test_session_starts_the_tunnel_when_keepalive_is_refused(monkeypatch, caplog):
    def refuse(sock):
        raise OSError("ioctl refused")

    writer = SimpleNamespace(get_extra_info=lambda name: object())
    _pairing_service(monkeypatch, set_keepalive=refuse, writer=writer)

    with caplog.at_level(logging.WARNING, logger=WORKER_LOGGER):
        with pytest.raises(ConnectionError, match="tunnel start reached"):
            await worker._session(CONFIG, asyncio.Event())

    records = _worker_records(caplog)
    assert len(records) == 1
    assert "ioctl refused" in records[0].getMessage()


async def test_session_starts_the_tunnel_when_the_library_has_no_keepalive_helper(monkeypatch, caplog):
    """requirements.txt allows a range of pymobiledevice3 versions."""
    from pymobiledevice3.remote import tunnel_service

    writer = SimpleNamespace(get_extra_info=lambda name: object())
    _pairing_service(monkeypatch, set_keepalive=lambda sock: None, writer=writer)
    monkeypatch.delattr(tunnel_service, "OSUTIL")

    with caplog.at_level(logging.WARNING, logger=WORKER_LOGGER):
        with pytest.raises(ConnectionError, match="tunnel start reached"):
            await worker._session(CONFIG, asyncio.Event())

    records = _worker_records(caplog)
    assert len(records) == 1
    assert "keepalive" in records[0].getMessage()


@pytest.mark.parametrize("line", [b"[]\n", b"not json\n", b'{"token": "short"}\n'])
def test_invalid_configuration_is_rejected_before_any_session(monkeypatch, capsys, line):
    async def forbidden(config):
        pytest.fail("an invalid configuration must never start a session")

    monkeypatch.setattr(worker, "run", forbidden)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(line)))

    assert worker.main() == 1
    assert json.loads(capsys.readouterr().out)["status"] == "error"
