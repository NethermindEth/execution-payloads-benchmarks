from unittest.mock import Mock, patch

import pytest

from expb.clients.nethermind import NethermindConfig
from expb.configs.networks import Network
from expb.payloads.executor.executor import Executor


def test_ots_extends_one_existing_module_option_without_mutating_defaults(monkeypatch):
    config = NethermindConfig()
    original = config.default_command.copy()
    monkeypatch.setenv("EXPB_PK64_ENABLE_OTS", "1")
    args = config.get_command("owned", Network.MAINNET)
    modules = [arg for arg in args if arg.startswith("--JsonRpc.EnabledModules=")]
    assert len(modules) == 1
    assert "Ots" in modules[0].split("=", 1)[1].split(",")
    assert config.default_command == original
    monkeypatch.delenv("EXPB_PK64_ENABLE_OTS")
    assert config.get_command("owned", Network.MAINNET) == original + [
        "--Metrics.NodeName=owned",
        "--config=mainnet",
        "--Init.BaseDbPath=mainnet",
    ]


def test_scoped_startup_refuses_exited_client_without_waiting_for_rpc(monkeypatch):
    monkeypatch.setenv("EXPB_PK64_AUTHORITY_DEADLINE_UTC", "bounded")
    config = Mock(
        startup_wait=0,
        json_rpc_wait_max_retries=10,
        startup_block=None,
        startup_wait_for_head=False,
    )
    config.docker_client.containers.get.return_value = Mock(
        attrs={"State": {"Status": "exited", "ExitCode": 1}}
    )
    executor = Executor(config, Mock())
    with (
        patch("requests.post") as rpc,
        pytest.raises(RuntimeError, match="exited before RPC startup"),
    ):
        executor.wait_for_client_json_rpc("http://owned-client")
    rpc.assert_not_called()
