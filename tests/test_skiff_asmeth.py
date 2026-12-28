from pathlib import Path
from unittest.mock import Mock

import pytest

from expb.clients import (
    CLIENT_ENGINE_PORT,
    CLIENT_RPC_PORT,
    CLIENTS_DATA_DIR,
    CLIENTS_JWT_SECRET_FILE,
    Client,
)
from expb.configs.networks import Network
from expb.configs.scenarios import ScenariosPaths
from expb.payloads.executor import executor_config as executor_config_module
from expb.payloads.executor.executor_config import ExecutorConfig
from tests.test_executor_config import StubSnapshotService, make_scenario


def test_skiff_runs_the_node_on_the_snapshot_directory() -> None:
    config = Client.from_name("skiff").value
    command = config.get_command(instance="skiff", network=Network.MAINNET, extra_flags=["--rpc-workers", "2"])

    assert config.docker_entrypoint == ["/usr/bin/tini", "-g", "--", "skiff"]
    assert command[:2] == ["db", CLIENTS_DATA_DIR]
    assert command[-2:] == ["--rpc-workers", "2"]
    for flag, value in (
        ("--jwt", CLIENTS_JWT_SECRET_FILE),
        ("--engine-port", str(CLIENT_ENGINE_PORT)),
        ("--rpc-port", str(CLIENT_RPC_PORT)),
        ("--host", "0.0.0.0"),
    ):
        assert command[command.index(flag) + 1] == value
    assert config.json_rpc_port == CLIENT_RPC_PORT
    assert not config.json_rpc_requires_jwt


def test_asmeth_listens_on_every_interface_and_probes_the_engine_port() -> None:
    config = Client.from_name("asmeth").value
    command = config.get_command(instance="asmeth", network=Network.MAINNET)

    assert command[0] == "run"
    assert "--listen-any" in command
    assert command[command.index("--datadir") + 1] == CLIENTS_DATA_DIR
    assert command[command.index("--jwt") + 1] == CLIENTS_JWT_SECRET_FILE
    assert config.json_rpc_port == CLIENT_ENGINE_PORT
    assert config.json_rpc_requires_jwt


@pytest.mark.parametrize("name", ["skiff", "asmeth"])
def test_io_uring_clients_need_unconfined_seccomp_and_unlimited_memlock(name: str) -> None:
    config = Client.from_name(name).value

    assert config.docker_security_opt == ["seccomp=unconfined"]
    assert config.docker_ulimits == [{"name": "memlock", "soft": -1, "hard": -1}]


@pytest.mark.parametrize(
    ("client", "port"),
    [(Client.NETHERMIND, CLIENT_RPC_PORT), (Client.ASMETH, CLIENT_ENGINE_PORT)],
)
def test_rpc_url_uses_the_client_probe_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, client: Client, port: int
) -> None:
    monkeypatch.setattr(executor_config_module.docker, "from_env", lambda: object())
    monkeypatch.setattr(executor_config_module.os, "getuid", lambda: 0, raising=False)
    monkeypatch.setattr(executor_config_module.os, "getgid", lambda: 0, raising=False)
    config = ExecutorConfig(
        scenario=make_scenario(tmp_path, client=client),
        snapshot_service=StubSnapshotService(tmp_path),
        paths=ScenariosPaths(work=tmp_path / "work", outputs=tmp_path / "outputs"),
    )
    network = Mock()
    network.name = "net"
    container = Mock(attrs={"NetworkSettings": {"Networks": {"net": {"IPAddress": "10.0.0.2"}}}})

    assert config.get_execution_client_rpc_url(container, network) == f"http://10.0.0.2:{port}"
