import json
from pathlib import Path
from unittest.mock import Mock, patch

import docker.errors
import pytest
import rlp
from eth_utils import keccak

from expb.clients import CLIENT_METRICS_PORT, CLIENT_RPC_WS_PORT, Client
from expb.configs.networks import BlockTransport, Network
from expb.configs.scenarios import Scenario, ScenariosPaths
from expb.payloads import block_generator as block_generator_module
from expb.payloads.block_generator import BlockGenerator, RPCError, rebuild_raw_block
from expb.payloads.executor import executor_config as executor_config_module
from expb.payloads.executor.client_block_metrics import (
    ClientBlockMetricsCollector,
    parse_go_duration_ms,
    parse_nethermind_slow_block,
    parse_xdposchain_chain_segment,
    write_client_block_metrics,
)
from expb.payloads.executor.executor import Executor
from expb.payloads.executor.executor_config import ExecutorConfig
from expb.payloads.executor.services.k6 import (
    P2P_REQUEST_KINDS,
    build_k6_script_config,
)
from expb.send_blocks import build_send_command
from tests.test_executor_config import StubSnapshotService


def make_blocks_file(tmp_path: Path, first: int = 100, count: int = 3) -> Path:
    blocks = tmp_path / "blocks.jsonl"
    blocks.write_text(
        "".join(json.dumps({"number": first + i, "hash": "0x00"}) + "\n" for i in range(count))
    )
    return blocks


def make_xdc_scenario(tmp_path: Path, **overrides) -> Scenario:
    values = {
        "client": "nethermind",
        "network": "xdc",
        "payloads": make_blocks_file(tmp_path),
        "snapshot_source": "snapshot",
    }
    values.update(overrides)
    return Scenario.model_validate(values)


def test_xdc_network_uses_p2p_transport() -> None:
    xdc = Network.from_name("xdc")

    assert xdc is Network.XDC
    assert xdc.value.chain_id == 50
    assert xdc.value.block_transport is BlockTransport.P2P
    assert xdc.value.uses_p2p
    assert not Network.MAINNET.value.uses_p2p


@pytest.mark.parametrize("client", ["nethermind", "xdposchain"])
def test_xdc_scenario_needs_no_fcus(tmp_path: Path, client: str) -> None:
    scenario = make_xdc_scenario(tmp_path, client=client)

    assert scenario.fcus_file is None
    assert scenario.network is Network.XDC


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"client": "geth"}, "does not support network xdc"),
        ({"skip": 3}, "skip is not supported"),
        ({"client": "xdposchain", "network": "mainnet"}, "does not support network mainnet"),
    ],
)
def test_scenario_rejects_unsupported_network_inputs(
    tmp_path: Path, overrides: dict, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        make_xdc_scenario(tmp_path, **overrides)


def test_engine_api_scenario_still_requires_fcus(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="fcus is required"):
        make_xdc_scenario(tmp_path, network="mainnet")


def test_nethermind_xdc_command_disables_sync_and_logs_every_block() -> None:
    command = Client.NETHERMIND.value.get_command(instance="xdc", network=Network.XDC)

    for flag in (
        "--config=xdc",
        "--Init.BaseDbPath=xdc",
        "--Network.OnlyStaticPeers=true",
        "--Sync.SynchronizationEnabled=false",
        "--Blocks.SlowBlockThresholdMs=0",
    ):
        assert flag in command
    assert "--config=mainnet" not in command
    assert "--Network.MaxActivePeers=0" not in command


def test_nethermind_mainnet_command_keeps_peering_disabled() -> None:
    command = Client.NETHERMIND.value.get_command(instance="main", network=Network.MAINNET)

    assert "--config=mainnet" in command
    assert "--Network.MaxActivePeers=0" in command
    assert "--Sync.SynchronizationEnabled=false" not in command


def test_xdposchain_command_runs_the_mainnet_binary_isolated() -> None:
    config = Client.XDPOSCHAIN.value
    command = config.get_command(instance="xdc", network=Network.XDC, extra_flags=["--verbosity=4"])

    assert config.docker_entrypoint == ["/usr/bin/XDC-mainnet"]
    assert config.prometheus_metrics_path == "/debug/metrics/prometheus"
    for flag in (
        "--networkid=50",
        "--nodiscover",
        "--http-api=eth,net,web3,debug,admin,XDPoS",
        f"--ws-port={CLIENT_RPC_WS_PORT}",
        f"--metrics-port={CLIENT_METRICS_PORT}",
        "--syncmode=full",
        "--gcmode=full",
    ):
        assert flag in command
    assert command[-1] == "--verbosity=4"


@pytest.fixture
def xdc_executor_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ExecutorConfig:
    monkeypatch.setattr(executor_config_module.docker, "from_env", lambda: object())
    monkeypatch.setattr(executor_config_module.os, "getuid", lambda: 0, raising=False)
    monkeypatch.setattr(executor_config_module.os, "getgid", lambda: 0, raising=False)
    scenario = make_xdc_scenario(
        tmp_path, client="xdposchain", amount=20, warmup=5, name="xdc-bench"
    )
    return ExecutorConfig(
        scenario=scenario,
        snapshot_service=StubSnapshotService(tmp_path),
        paths=ScenariosPaths(work=tmp_path / "work", outputs=tmp_path / "outputs"),
    )


def test_p2p_feeder_command_feeds_warmup_and_measured_blocks(
    xdc_executor_config: ExecutorConfig,
) -> None:
    config = xdc_executor_config
    command = config.get_p2p_feeder_command(
        el_rpc_url="http://10.0.0.2:8545", el_ws_url="ws://10.0.0.2:8546"
    )

    assert config.uses_p2p
    assert "-mode=serve" in command
    assert "-client=xdposchain" in command
    assert "-limit=25" in command
    assert "-rpc-url=http://10.0.0.2:8545" in command
    assert "-ws-url=ws://10.0.0.2:8546" in command
    volumes = config.get_p2p_feeder_volumes()
    assert volumes[str(config.payloads_file.resolve())]["mode"] == "ro"


def test_p2p_k6_command_targets_the_feeder_not_the_engine_api(
    xdc_executor_config: ExecutorConfig,
) -> None:
    command = xdc_executor_config.get_k6_command(
        execution_client_engine_url="",
        payload_server_url="",
        collect_per_payload_metrics=True,
        enable_logging=True,
        per_payload_metrics_logs=True,
        p2p_feeder_url="http://10.0.0.3:8080",
    )

    assert "--env=EXPB_P2P_FEEDER_URL=http://10.0.0.3:8080" in command
    assert not any(arg.startswith("--env=EXPB_ENGINE_ENDPOINT") for arg in command)
    assert not any(arg.startswith("--env=EXPB_JWTSECRET_FILE_PATH") for arg in command)


def test_p2p_k6_thresholds_cover_only_new_block_requests() -> None:
    config = build_k6_script_config(
        test_id="t",
        scenario_name="s",
        client=Client.XDPOSCHAIN,
        iterations=1,
        request_kinds=P2P_REQUEST_KINDS,
    )

    assert config["options"]["thresholds"] == {
        "http_req_failed{kind:newBlock}": ["rate < 0.01"],
        "checks{kind:newBlock}": ["rate == 1"],
    }


def test_p2p_startup_head_is_the_first_block_of_the_file(
    xdc_executor_config: ExecutorConfig,
) -> None:
    executor = Executor(config=xdc_executor_config, logger=Mock())

    assert executor.first_payload_parent_number() == 100



def json_response(body: dict) -> Mock:
    response = Mock(ok=True)
    response.json.return_value = body
    return response


def test_p2p_readiness_waits_for_a_settled_head_without_startup_options(
    xdc_executor_config: ExecutorConfig,
) -> None:
    executor = Executor(config=xdc_executor_config, logger=Mock())
    heads = [60, 99, 101, 104, 104]
    responses = [json_response({"result": hex(head)}) for head in heads]

    with (
        patch("expb.payloads.executor.executor.requests.post", side_effect=responses) as post,
        patch("expb.payloads.executor.executor.time.sleep"),
    ):
        executor.wait_for_client_json_rpc("http://client:8545")

    assert post.call_count == len(heads)


def test_p2p_feeder_readiness_records_the_first_fed_block(
    xdc_executor_config: ExecutorConfig,
) -> None:
    executor = Executor(config=xdc_executor_config, logger=Mock())
    ready = json_response({"connected": True, "next_block": 102})

    with patch("expb.payloads.executor.executor.requests.get", return_value=ready):
        status = executor.wait_for_p2p_feeder("http://feeder:8080")

    assert status["next_block"] == 102

NETHERMIND_SLOW_BLOCK_LINE = (
    "18 Dec 10:00:00 | "
    + json.dumps(
        {
            "level": "warn",
            "msg": "Slow block",
            "parallel_execution": False,
            "block": {
                "number": 109000001,
                "hash": "0xabc",
                "gas_used": 1234567,
                "gas_limit": 420000000,
                "tx_count": 12,
                "blob_count": 0,
            },
            "timing": {"execution_ms": 3.25, "evm_ms": 2.0, "total_ms": 4.5},
        },
        separators=(",", ":"),
    )
    + "\n"
)
XDPOSCHAIN_SEGMENT_LINE = (
    "INFO [12-18|10:00:00.123] Imported new chain segment               "
    "number=109,000,002 hash=abcdef..123456 blocks=1 txs=3 mgas=0.042 "
    "elapsed=850.5µs mgasps=49.38 dirty=1.23MiB\n"
)


def test_nethermind_slow_block_line_is_parsed() -> None:
    metric = parse_nethermind_slow_block(NETHERMIND_SLOW_BLOCK_LINE)

    assert metric is not None
    assert metric.number == 109000001
    assert metric.processing_ms == 4.5
    assert metric.gas_used == 1234567
    assert metric.tx_count == 12
    assert metric.timing["execution_ms"] == 3.25
    assert parse_nethermind_slow_block("18 Dec | Processed 109000001 | 4.5 ms") is None



def test_collector_strips_console_colours_inside_the_slow_block_json() -> None:
    coloured = (
        "\x1b[93m\x1b[37m18 Dec 16:41:00\x1b[93m | "
        + NETHERMIND_SLOW_BLOCK_LINE.split(" | ", 1)[1]
        .replace('"number":109000001', '"number":\x1b[93m109000001\x1b[37m')
        .replace('"hash":"0xabc"', '"hash":"\x1b[37m0xabc\x1b[93m"')
    )
    collector = ClientBlockMetricsCollector(Client.NETHERMIND)

    collector.add_line(coloured)

    [metric] = collector.metrics()
    assert (metric.number, metric.processing_ms) == (109000001, 4.5)

def test_xdposchain_chain_segment_line_is_parsed() -> None:
    metric = parse_xdposchain_chain_segment(XDPOSCHAIN_SEGMENT_LINE)

    assert metric is not None
    assert metric.number == 109000002
    assert metric.processing_ms == pytest.approx(0.8505)
    assert metric.gas_used == 42000
    assert metric.tx_count == 3


def test_xdposchain_multi_block_segments_are_ignored() -> None:
    line = XDPOSCHAIN_SEGMENT_LINE.replace("blocks=1", "blocks=2,500")

    assert parse_xdposchain_chain_segment(line) is None


@pytest.mark.parametrize(
    ("value", "expected"),
    [("1.234ms", 1.234), ("850µs", 0.85), ("2s", 2000.0), ("1m2.5s", 62500.0), ("120ns", 0.00012)],
)
def test_go_durations_are_parsed_to_milliseconds(value: str, expected: float) -> None:
    assert parse_go_duration_ms(value) == pytest.approx(expected)


@pytest.mark.parametrize("value", ["", "1.2", "ms", "1.2msx"])
def test_invalid_go_durations_are_rejected(value: str) -> None:
    assert parse_go_duration_ms(value) is None


def test_collector_writes_measured_and_warmup_blocks(tmp_path: Path) -> None:
    collector = ClientBlockMetricsCollector(Client.XDPOSCHAIN)
    for number in (11, 12, 13):
        collector.add_line(XDPOSCHAIN_SEGMENT_LINE.replace("109,000,002", str(number)))
    collector.add_line("INFO [12-18|10:00:00.123] Looking for peers\n")

    output = tmp_path / "client-block-metrics.jsonl"
    write_client_block_metrics(collector.metrics(), output, first_measured_block=12)

    records = [json.loads(line) for line in output.read_text().splitlines()]
    assert [(r["number"], r["warmup"]) for r in records] == [(11, True), (12, False), (13, False)]
    assert not ClientBlockMetricsCollector(Client.GETH).supported


def make_raw_block(number: int, parent: bytes) -> tuple[bytes, str]:
    header = [parent, b"\x00" * 32, number.to_bytes(4, "big"), b"\x02" * 65]
    block = [header, [b"\x01"], []]
    return rlp.encode(block), "0x" + keccak(rlp.encode(header)).hex()


class FakeXdcRpc:
    def __init__(self, raw_method: str):
        self.raw_method = raw_method
        self.blocks: dict[int, tuple[bytes, str]] = {}
        parent = b"\x00" * 32
        for number in range(9, 13):
            raw, block_hash = make_raw_block(number, parent)
            self.blocks[number] = (raw, block_hash)
            parent = bytes.fromhex(block_hash[2:])

    def __call__(self, method: str, params: list):
        if method == "eth_getBlockByNumber":
            number = int(params[0], 16)
            return {
                "hash": self.blocks[number][1],
                "totalDifficulty": hex(1000 + number),
                "gasUsed": hex(21000 * number),
                "transactions": ["0x01"],
            }
        if method != self.raw_method:
            raise RPCError(f"{method}: method not found")
        if method == "debug_getRawBlock":
            return "0x" + self.blocks[int(params[0], 16)][0].hex()
        return self.blocks[params[0]][0].hex()


@pytest.mark.parametrize("raw_method", ["debug_getRawBlock", "debug_getBlockRlp"])
def test_block_generator_writes_head_and_fed_blocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw_method: str
) -> None:
    rpc_stub = FakeXdcRpc(raw_method)
    output = tmp_path / "out" / "blocks.jsonl"
    generator = BlockGenerator(
        rpc_url="http://node", start_block=10, end_block=12, output_file=output, threads=2,
        logger=Mock(),
    )
    monkeypatch.setattr(generator, "rpc", rpc_stub)

    generator.generate()

    records = [json.loads(line) for line in output.read_text().splitlines()]
    assert [r["number"] for r in records] == [9, 10, 11, 12]
    assert records[1]["hash"] == rpc_stub.blocks[10][1]
    assert records[1]["rlp"] == "0x" + rpc_stub.blocks[10][0].hex()
    assert records[1]["totalDifficulty"] == hex(1010)
    assert records[1]["gasUsed"] == 210000
    assert records[1]["txCount"] == 1


def test_block_generator_rejects_blocks_that_do_not_match_their_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rpc_stub = FakeXdcRpc("debug_getBlockRlp")
    rpc_stub.blocks[11] = (rpc_stub.blocks[10][0], rpc_stub.blocks[11][1])
    generator = BlockGenerator(
        rpc_url="http://node", start_block=10, end_block=12,
        output_file=tmp_path / "blocks.jsonl", logger=Mock(),
    )
    monkeypatch.setattr(generator, "rpc", rpc_stub)

    with pytest.raises(RPCError, match="Raw block 11 hashes to"):
        generator.generate()
    assert not (tmp_path / "blocks.jsonl").exists()


XDC_BLOCK_FIXTURE = Path(__file__).parent / "fixtures" / "xdc_block_110520777.json"


def load_xdc_block() -> dict:
    return json.loads(XDC_BLOCK_FIXTURE.read_text())


def test_rebuilt_xdc_block_matches_its_hash_with_legacy_and_dynamic_fee_transactions() -> None:
    block = load_xdc_block()

    raw = rebuild_raw_block(block)

    header, transactions, uncles = rlp.decode(raw)
    assert "0x" + keccak(rlp.encode(header)).hex() == block["hash"]
    assert [tx["type"] for tx in block["transactions"]] == ["0x0", "0x2", "0x2"]
    assert isinstance(transactions[0], list)
    assert transactions[1][0] == 2
    assert uncles == []


def test_rebuild_rejects_a_transaction_that_does_not_match_its_hash() -> None:
    block = load_xdc_block()
    block["transactions"][1]["input"] = "0x"

    with pytest.raises(RPCError, match="rebuilds to"):
        rebuild_raw_block(block)


def test_block_generator_rebuilds_blocks_when_the_rpc_serves_no_raw_blocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    block = load_xdc_block()
    number = int(block["number"], 16)
    calls = []

    def rpc_stub(method: str, params: list):
        calls.append((method, params))
        if method != "eth_getBlockByNumber":
            raise RPCError(f"{method}: method not found")
        assert params[1] is True
        return {**block, "number": params[0]} if int(params[0], 16) == number else None

    output = tmp_path / "blocks.jsonl"
    generator = BlockGenerator(
        rpc_url="http://node", start_block=number + 1, end_block=number + 1,
        output_file=output, logger=Mock(),
    )
    monkeypatch.setattr(generator, "rpc", rpc_stub)

    record = generator.fetch_block(number)

    assert record["hash"] == block["hash"]
    assert record["txCount"] == 3
    assert record["rlp"] == "0x" + rebuild_raw_block(block).hex()
    assert sum(method.startswith("debug_") for method, _ in calls) == 2
    generator.fetch_block(number)
    assert sum(method.startswith("debug_") for method, _ in calls) == 2


def test_block_generator_spaces_requests_by_the_request_delay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = {"now": 100.0}
    sleeps = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock["now"] += seconds

    monkeypatch.setattr(block_generator_module.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(block_generator_module.time, "sleep", sleep)
    generator = BlockGenerator(
        rpc_url="http://node", start_block=1, end_block=1, output_file=Path("unused"),
        request_delay=0.1, logger=Mock(),
    )

    for _ in range(3):
        generator._throttle()

    assert sleeps == pytest.approx([0.1, 0.1])


def test_block_generator_retries_failed_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(block_generator_module.time, "sleep", lambda _: None)
    generator = BlockGenerator(
        rpc_url="http://node", start_block=1, end_block=1, output_file=Path("unused"),
        logger=Mock(),
    )
    session = Mock()
    rate_limited = Mock()
    rate_limited.raise_for_status.side_effect = (
        block_generator_module.requests.HTTPError("429 Too Many Requests")
    )
    ok = Mock()
    ok.json.return_value = {"jsonrpc": "2.0", "id": 1, "result": "0x10"}
    session.post.side_effect = [rate_limited, ok]
    monkeypatch.setattr(generator, "_session", lambda: session)

    assert generator.rpc("eth_blockNumber", []) == "0x10"
    assert session.post.call_count == 2


def _http_error(status: int) -> Mock:
    response = Mock(status_code=status)
    response.raise_for_status.side_effect = block_generator_module.requests.HTTPError(
        f"{status} Error for url: http://node/secret-key", response=response
    )
    return response


def test_block_generator_does_not_retry_rejected_requests_and_hides_the_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(block_generator_module.time, "sleep", lambda _: None)
    generator = BlockGenerator(
        rpc_url="http://node/secret-key", start_block=1, end_block=1,
        output_file=Path("unused"), logger=Mock(),
    )
    session = Mock()
    session.post.return_value = _http_error(403)
    monkeypatch.setattr(generator, "_session", lambda: session)

    with pytest.raises(RPCError) as error:
        generator.rpc("debug_getRawBlock", ["0x1"])

    assert session.post.call_count == 1
    assert "secret-key" not in str(error.value)
    assert error.value.__cause__ is None


def test_block_generator_falls_back_to_rebuild_when_debug_methods_get_http_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    generator = BlockGenerator(
        rpc_url="http://node", start_block=1, end_block=1, output_file=Path("unused"),
        logger=Mock(),
    )
    session = Mock()
    session.post.return_value = _http_error(405)
    monkeypatch.setattr(generator, "_session", lambda: session)

    assert generator._detect_raw_block_method(1) == block_generator_module.REBUILD_METHOD
    assert session.post.call_count == 2


def test_send_blocks_command_stops_at_the_target_head() -> None:
    command = build_send_command(
        client=Client.NETHERMIND,
        rpc_url="http://127.0.0.1:8545",
        ws_url="ws://127.0.0.1:8546",
        stop_at=109000000,
        advertise_ip="172.17.0.1",
        p2p_port=30304,
    )

    assert command[0] == "-mode=send"
    assert "-client=nethermind" in command
    assert "-stop-at=109000000" in command
    assert "-advertise-ip=172.17.0.1" in command
    assert "-p2p-port=30304" in command


def test_client_block_metrics_skip_snapshot_replay_and_mark_warmup(
    xdc_executor_config: ExecutorConfig,
) -> None:
    executor = Executor(config=xdc_executor_config, logger=Mock())
    executor._p2p_first_fed_block = 102
    collector = ClientBlockMetricsCollector(Client.XDPOSCHAIN)
    for number in range(99, 110):
        collector.add_line(XDPOSCHAIN_SEGMENT_LINE.replace("109,000,002", str(number)))

    executor._save_client_block_metrics(collector, print_table=False)

    output = xdc_executor_config.outputs_dir / "client-block-metrics.jsonl"
    records = [json.loads(line) for line in output.read_text().splitlines()]
    assert [r["number"] for r in records] == list(range(102, 110))
    assert [r["number"] for r in records if r["warmup"]] == list(range(102, 107))


def test_client_block_metrics_take_exact_gas_from_the_blocks_file(
    xdc_executor_config: ExecutorConfig,
) -> None:
    xdc_executor_config.payloads_file.write_text(
        "".join(
            json.dumps({"number": n, "hash": "0x00", "gasUsed": 1_234_567 + n, "txCount": n % 7})
            + "\n"
            for n in range(100, 104)
        )
    )
    executor = Executor(config=xdc_executor_config, logger=Mock())
    executor._p2p_first_fed_block = 101
    collector = ClientBlockMetricsCollector(Client.XDPOSCHAIN)
    for number in (101, 102, 103):
        collector.add_line(XDPOSCHAIN_SEGMENT_LINE.replace("109,000,002", str(number)))

    executor._save_client_block_metrics(collector, print_table=False)

    output = xdc_executor_config.outputs_dir / "client-block-metrics.jsonl"
    records = [json.loads(line) for line in output.read_text().splitlines()]
    assert [(r["gas_used"], r["tx_count"]) for r in records] == [
        (1_234_567 + n, n % 7) for n in (101, 102, 103)
    ]


def test_pulling_images_falls_back_to_a_locally_built_feeder() -> None:
    config = Mock(uses_p2p=True, docker_client=Mock())
    config.get_p2p_feeder_container_image.return_value = "expb-p2p-feeder:latest"
    pulled = []

    def pull(image: str) -> None:
        pulled.append(image)
        if image == "expb-p2p-feeder:latest":
            raise docker.errors.APIError("pull access denied")

    config.docker_client.images.pull.side_effect = pull
    executor = Executor(config=config, logger=Mock())

    executor.pull_docker_images()
    assert "expb-p2p-feeder:latest" in pulled

    config.docker_client.images.get.side_effect = docker.errors.ImageNotFound("missing")
    with pytest.raises(RuntimeError, match="docker build"):
        executor.pull_docker_images()
