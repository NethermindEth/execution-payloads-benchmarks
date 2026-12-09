import io
from unittest.mock import Mock

from expb.payloads.executor.services.payload_server import get_payload_server_script


def server(monkeypatch):
    monkeypatch.setenv("EXPB_PAYLOADS_FILE", "/unused-payloads")
    monkeypatch.setenv("EXPB_FCUS_FILE", "/unused-fcus")
    monkeypatch.setenv("EXPB_TOTAL", "1")
    namespace = {"__name__": "test_generated_server"}
    exec(compile(get_payload_server_script(), "payload-server.py", "exec"), namespace)
    namespace.update(
        sse_client=Mock(), _prev_block_number=123, _prev_idx=11, CLIENT_SSE_SKIP=11
    )
    return namespace


def test_terminal_metric_can_be_flushed_once_without_next_payload(monkeypatch, capsys):
    module = server(monkeypatch)
    module["sse_client"].get_processing_ms.side_effect = [12.5, None]
    assert module["previous_client_processing_ms"]() == 12.5
    assert module["previous_client_processing_ms"]() == 12.5
    module["sse_client"].get_processing_ms.assert_called_once_with(123)
    assert (
        capsys.readouterr().out.count(
            "client_metric block_number=123 processing_ms=12.5"
        )
        == 1
    )


def test_missing_final_metric_is_not_fabricated_and_can_arrive_later(
    monkeypatch, capsys
):
    module = server(monkeypatch)
    module["sse_client"].get_processing_ms.side_effect = [None, 2.25]
    assert module["previous_client_processing_ms"]() is None
    assert module["previous_client_processing_ms"]() == 2.25
    lines = capsys.readouterr().out.splitlines()
    assert "not yet available" in lines[0]
    assert len(lines) == 2


def test_terminal_endpoint_returns_observed_metric_and_skips_warmup(
    monkeypatch, capsys
):
    module = server(monkeypatch)
    module["sse_client"].get_processing_ms.return_value = 12.5
    handler = module["RequestHandler"].__new__(module["RequestHandler"])
    handler.path = "/flush-client-metric"
    handler.send_response = Mock()
    handler.send_header = Mock()
    handler.end_headers = Mock()
    handler.wfile = io.BytesIO()
    handler.do_GET()
    assert b'"processing_ms": 12.5' in handler.wfile.getvalue()
    module["_prev_idx"] = 10
    assert module["previous_client_processing_ms"]() is None
