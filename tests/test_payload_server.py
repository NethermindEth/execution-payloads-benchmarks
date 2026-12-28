import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from expb.payloads.executor.services.payload_server import get_payload_server_script


class _SseHandler(BaseHTTPRequestHandler):
    events: list[bytes] = []
    stop: threading.Event

    def log_message(self, format, *args):
        pass

    def do_GET(self):
        if self.path != "/events":
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        for event in self.events:
            self.wfile.write(event)
            self.wfile.flush()
        while not self.stop.wait(0.05):
            pass


def _event(block_number: int, processing_ms: float) -> bytes:
    return (
        "event: processed\n"
        f"data: {json.dumps({'blockFrom': block_number, 'blockTo': block_number, 'processingMs': processing_ms})}\n"
        "\n"
    ).encode()


def _request(url: str) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def test_generated_payload_server_emits_and_consumes_final_client_metric(
    tmp_path: Path,
):
    payloads = tmp_path / "payloads.jsonl"
    fcus = tmp_path / "fcus.jsonl"
    payloads.write_text(
        "\n".join(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "method": "engine_newPayloadV1",
                    "params": [],
                    "id": index,
                    "blockNumber": hex(100 + index),
                    "gasUsed": "0x2a",
                }
            )
            for index in range(3)
        )
        + "\n"
    )
    fcus.write_text(
        "\n".join(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "method": "engine_forkchoiceUpdatedV1",
                    "params": [],
                    "id": index,
                }
            )
            for index in range(3)
        )
        + "\n"
    )

    sse_stop = threading.Event()
    _SseHandler.events = [_event(101, 12.5), _event(102, 23.5)]
    _SseHandler.stop = sse_stop
    sse_server = ThreadingHTTPServer(("127.0.0.1", 0), _SseHandler)
    sse_server.daemon_threads = True
    sse_thread = threading.Thread(target=sse_server.serve_forever, daemon=True)
    sse_thread.start()

    payload_server_port = _find_free_port()
    environment = {
        key: value for key, value in os.environ.items() if not key.startswith("EXPB_")
    }
    environment.update(
        {
            "EXPB_PAYLOADS_FILE": str(payloads),
            "EXPB_FCUS_FILE": str(fcus),
            "EXPB_SKIP": "1",
            "EXPB_TOTAL": "2",
            "EXPB_SERVER_PORT": str(payload_server_port),
            "EXPB_CLIENT_SSE_URL": f"http://127.0.0.1:{sse_server.server_port}/events",
            "EXPB_CLIENT_SSE_SKIP": "1",
        }
    )
    script = tmp_path / "payload-server.py"
    script.write_text(get_payload_server_script(), encoding="utf-8")
    process = subprocess.Popen(
        [sys.executable, str(script)],
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    base_url = f"http://127.0.0.1:{payload_server_port}"
    process_output = ""
    try:
        _wait_for_ready(process, f"{base_url}/ready")

        status, first_body = _request(f"{base_url}/next")
        assert status == 200
        first_meta = json.loads(first_body.split(b"\t", 1)[0])
        assert first_meta["idx"] == 1
        assert "final_client_metric" not in first_meta

        status, second_body = _request(f"{base_url}/next")
        assert status == 200
        second_meta = json.loads(second_body.split(b"\t", 1)[0])
        assert second_meta["idx"] == 2
        assert second_meta["prev_client_processing_ms"] == 12.5
        assert second_meta["final_client_metric"] is True

        status, final_body = _request(f"{base_url}/final-client-metric")
        assert status == 200
        assert json.loads(final_body) == {"processing_ms": 23.5}

        status, duplicate_body = _request(f"{base_url}/final-client-metric")
        assert status == 404
        assert b"No final client metric pending" in duplicate_body

        status, exhausted_body = _request(f"{base_url}/next")
        assert status == 404
        assert exhausted_body == b"exhausted"
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        if process.stdout:
            process_output = process.stdout.read()
        sse_stop.set()
        sse_server.shutdown()
        sse_server.server_close()
        sse_thread.join(timeout=5)

    client_metric_lines = [
        line
        for line in process_output.splitlines()
        if "[payload-server] client_metric block_number=" in line
    ]
    assert client_metric_lines == [
        "[payload-server] client_metric block_number=101 processing_ms=12.5",
        "[payload-server] client_metric block_number=102 processing_ms=23.5",
    ]


def _find_free_port() -> int:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _SseHandler)
    port = server.server_port
    server.server_close()
    return port


def _wait_for_ready(process: subprocess.Popen, url: str) -> None:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if process.poll() is not None:
            output = process.stdout.read() if process.stdout else ""
            raise AssertionError(f"payload server exited early: {output}")
        try:
            status, body = _request(url)
            if status == 200 and body == b"ok":
                return
        except OSError:
            pass
        time.sleep(0.05)
    raise AssertionError("payload server did not become ready")
