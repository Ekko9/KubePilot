import base64
from types import SimpleNamespace
from concurrent.futures import ThreadPoolExecutor
import functools
import threading
import time
from unittest.mock import Mock, call

import pytest
from kubernetes import client
from kubernetes.stream.stream import _websocket_request

from app import k8s as k8s_module
from app.k8s import KubernetesService
from app.main import _TerminalAuditStream, _terminal_connection_call, _terminal_poll, record_pod_terminal_command


def test_terminal_stream_separates_fragmented_audit_markers_from_vim_io():
    command = "echo '中文 ping'"
    marker = b"\x1b]777;KubePilot;" + base64.b64encode(command.encode()) + b"\x07"
    before, after = b"\x1b[?1049h\x1b[H", b"\x1b[?1049l$ "
    stream = before + marker + marker + after
    for cut in range(len(stream) + 1):
        parser = _TerminalAuditStream()
        first, a = parser.feed(stream[:cut])
        second, b = parser.feed(stream[cut:])
        assert first + second == before + after
        assert a + b == [command, command]
        assert not parser.pending


def test_terminal_stream_invalid_audit_marker_does_not_block_output():
    parser = _TerminalAuditStream()
    assert parser.feed(b"\x1b]777;KubePilot;bad!\x07$ ") == (b"$ ", [])
    parser.feed(b"\x1b]777;KubePilot;" + b"a" * 12000)
    assert not parser.pending
    assert parser.feed(b"hello") == (b"hello", [])


def _running_pod(*names: str):
    return SimpleNamespace(
        spec=SimpleNamespace(containers=[SimpleNamespace(name=name) for name in names]),
        status=SimpleNamespace(phase="Running"),
    )


def test_open_pod_terminal_uses_session_scoped_tty_client(monkeypatch):
    service = KubernetesService()
    service._loaded = True
    service.core = Mock()
    service.core.read_namespaced_pod.return_value = _running_pod("web", "sidecar")
    service.api_client = Mock()
    service.api_client.configuration = object()

    session_api_client = Mock()
    session_core_api = Mock()
    session_core_api.api_client = session_api_client
    connection = Mock()
    api_client_factory = Mock(return_value=session_api_client)
    core_api_factory = Mock(return_value=session_core_api)
    stream_mock = Mock(return_value=connection)
    monkeypatch.setattr(k8s_module.client, "ApiClient", api_client_factory)
    monkeypatch.setattr(k8s_module.client, "CoreV1Api", core_api_factory)
    monkeypatch.setattr(k8s_module, "stream", stream_mock)

    result_connection, result_client = service.open_pod_terminal("production", "orders-1", "web")

    assert (result_connection, result_client) == (connection, session_api_client)
    api_client_factory.assert_called_once_with(configuration=service.api_client.configuration)
    core_api_factory.assert_called_once_with(api_client=session_api_client)
    args, kwargs = stream_mock.call_args
    assert args == (session_core_api.connect_get_namespaced_pod_exec, "orders-1", "production")
    assert kwargs["container"] == "web"
    assert kwargs["stdin"] is True
    assert kwargs["stdout"] is True
    assert kwargs["stderr"] is False
    assert kwargs["tty"] is True
    assert kwargs["_preload_content"] is False
    assert kwargs["binary"] is True
    assert kwargs["_request_timeout"] == 15
    assert kwargs["command"][:3] == ["/bin/sh", "-c", kwargs["command"][2]]
    assert "exec bash -i" in kwargs["command"][2]
    assert "exec sh -i" in kwargs["command"][2]
    assert "HISTFILE=/dev/null" in kwargs["command"][2]
    # The Kubernetes stream helper monkey-patches api_client.request. Each
    # session therefore needs its own client, leaving the shared API client free.
    assert session_core_api.api_client is session_api_client
    assert not service.api_client.request.called


def test_open_pod_terminal_uses_supported_real_sdk_exec_parameters(monkeypatch):
    """Exercise Kubernetes 34.x generated method validation, not a mocked stream."""
    configuration = client.Configuration()
    configuration.host = "http://kubernetes.invalid"
    session_api_client = client.ApiClient(configuration=configuration)
    service = KubernetesService()
    service._loaded = True
    service.core = Mock()
    service.core.read_namespaced_pod.return_value = _running_pod("web")
    service.api_client = client.ApiClient(configuration=configuration)
    monkeypatch.setattr(k8s_module.client, "ApiClient", lambda configuration: session_api_client)

    captured = {}
    connection = object()

    def fake_websocket_call(configuration, method, url, **kwargs):
        captured.update({"url": url, "method": method, **kwargs})
        return connection

    supported_stream = functools.partial(_websocket_request, fake_websocket_call, None)
    monkeypatch.setattr(k8s_module, "stream", supported_stream)
    try:
        result, result_client = service.open_pod_terminal("production", "orders-1", "web")
        assert result is connection
        assert result_client is session_api_client
        assert captured["method"] == "GET"
        assert "/namespaces/production/pods/orders-1/exec" in captured["url"]
        assert captured["_preload_content"] is False
        assert captured["_request_timeout"] == 15
        assert "capture_all" not in captured
    finally:
        session_api_client.close()
        service.api_client.close()


def test_open_pod_terminal_closes_session_client_when_websocket_setup_fails(monkeypatch):
    service = KubernetesService()
    service._loaded = True
    service.core = Mock()
    service.core.read_namespaced_pod.return_value = _running_pod("web")
    service.api_client = Mock()
    service.api_client.configuration = object()
    session_api_client = Mock()
    session_core_api = Mock()
    monkeypatch.setattr(k8s_module.client, "ApiClient", Mock(return_value=session_api_client))
    monkeypatch.setattr(k8s_module.client, "CoreV1Api", Mock(return_value=session_core_api))
    monkeypatch.setattr(k8s_module, "stream", Mock(side_effect=RuntimeError("websocket refused")))

    with pytest.raises(RuntimeError, match="websocket refused"):
        service.open_pod_terminal("production", "orders-1", "web")

    session_api_client.close.assert_called_once_with()


@pytest.mark.parametrize(
    ("pod", "container", "message"),
    [
        (_running_pod("web"), "missing", "指定容器不存在"),
        (
            SimpleNamespace(
                spec=SimpleNamespace(containers=[SimpleNamespace(name="web")]),
                status=SimpleNamespace(phase="Pending"),
            ),
            "web",
            "只能进入 Running",
        ),
    ],
)
def test_open_pod_terminal_rejects_invalid_target_before_websocket(monkeypatch, pod, container, message):
    service = KubernetesService()
    service._loaded = True
    service.core = Mock()
    service.core.read_namespaced_pod.return_value = pod
    service.api_client = Mock()
    service.api_client.configuration = object()
    stream_mock = Mock()
    monkeypatch.setattr(k8s_module, "stream", stream_mock)

    with pytest.raises(ValueError, match=message):
        service.open_pod_terminal("production", "orders-1", container)

    stream_mock.assert_not_called()


def test_pod_terminal_containers_reports_running_application_containers_and_restarts():
    service = KubernetesService()
    service._loaded = True
    service.core = Mock()
    service.core.read_namespaced_pod.return_value = SimpleNamespace(
        spec=SimpleNamespace(containers=[
            SimpleNamespace(name="web"),
            SimpleNamespace(name="worker"),
        ]),
        status=SimpleNamespace(
            phase="Running",
            container_statuses=[
                SimpleNamespace(name="web", restart_count=3),
                SimpleNamespace(name="worker", restart_count=None),
            ],
            init_container_statuses=[SimpleNamespace(name="init", restart_count=8)],
            ephemeral_container_statuses=[],
        ),
    )

    assert service.pod_terminal_containers("production", "orders-1") == [
        {"name": "web", "type": "container", "restart_count": 3},
        {"name": "worker", "type": "container", "restart_count": 0},
    ]


def test_terminal_wsclient_operations_are_serialized_by_session_lock():
    lock = threading.RLock()
    state = {"active": 0, "max_active": 0}

    class FakeConnection:
        def write_stdin(self, value):
            state["active"] += 1
            state["max_active"] = max(state["max_active"], state["active"])
            time.sleep(0.02)
            state["active"] -= 1
            return value

    connection = FakeConnection()
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [
            pool.submit(_terminal_connection_call, lock, connection, "write_stdin", b"x")
            for _ in range(4)
        ]
        assert [future.result() for future in futures] == [b"x"] * 4
    assert state["max_active"] == 1


def test_terminal_poll_drains_channels_under_one_lock():
    lock = threading.RLock()
    connection = Mock()
    connection.read_channel.return_value = b""
    connection.read_all.return_value = b"stdoutstderr"
    connection.is_open.return_value = True

    result = _terminal_poll(lock, connection, 0.04)

    assert result == (b"stdoutstderr", b"", True)
    assert connection.method_calls == [
        # Mock records the exact operation order used by WSClient's channel
        # buffers.  Updating and draining as one critical section prevents a
        # concurrent stdin/resize worker from interleaving with these reads.
        call.update(0.04),
        call.read_channel(3, 0),
        call.read_all(),
        call.is_open(),
    ]


def test_terminal_command_flow_audits_redacted_command_without_output(monkeypatch):
    from app import main as main_module

    audit = Mock()
    monkeypatch.setattr(main_module, "record_pod_terminal_audit", audit)
    user = SimpleNamespace(username="operator")

    assert record_pod_terminal_command(
        user, "production/orders-1", "web", "curl -u alice:secret https://example.org",
    ) is True
    assert record_pod_terminal_command(user, "production/orders-1", "web", "  ") is False

    audit.assert_called_once_with(user, "pod.terminal.command", "production/orders-1", {
        "container": "web",
        "command": "curl -u [REDACTED] https://example.org",
        "command_length": len("curl -u alice:secret https://example.org"),
        "source": "bash-prompt",
    })


@pytest.mark.parametrize(
    ("frame", "expected"),
    [
        (b'{"status":"Success"}', (True, False)),
        ('{"status":"Failure","message":"container exited"}', (False, True)),
        (b"not-json", (False, True)),
        (b"", (False, False)),
    ],
)
def test_terminal_status_classifies_exec_exit_frames(frame, expected):
    from app.main import _terminal_status

    assert _terminal_status(frame) == expected
