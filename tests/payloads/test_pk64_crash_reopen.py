from unittest.mock import Mock, patch

import pytest

from expb.payloads.executor.executor import Executor


NAME = "expb-executor-nethermind-flat-fusaka-feature-ots-pk64-state-coordinated-test-nethermind"


def fixture():
    config = Mock(startup_block=1000, k6_payloads_amount=517)
    config.get_execution_client_container_name.return_value = NAME
    container = Mock()
    container.id = "a" * 64
    container.name = NAME
    container.attrs = {
        "State": {"Running": True, "OOMKilled": False},
        "Config": {
            "Env": ["NETHERMIND_PK64_STATE_COORDINATED=true"],
            "Labels": {"expb": "owned"},
        },
    }
    container.wait.return_value = {"StatusCode": 137}
    container.kill.side_effect = lambda **kwargs: container.attrs["State"].update(
        Running=False
    )
    container.start.side_effect = lambda: container.attrs["State"].update(Running=True)
    return Executor(config, Mock()), container


def response_for(*args, **kwargs):
    payload = kwargs["json"]
    method, params = payload["method"], payload["params"]
    if method == "eth_blockNumber":
        value = hex(1517)
    elif method == "eth_getBlockByNumber":
        number = int(params[0], 16)
        value = {
            "hash": f"block{number}",
            "transactions": [{"hash": f"tx{number}", "from": f"address{number}"}],
        }
    elif method == "eth_getTransactionReceipt":
        value = {"blockHash": "block" + params[0][2:]}
    elif method == "ots_searchTransactionsAfter":
        if params[1] == 999:
            return Mock(
                json=lambda: {
                    "error": {"code": -32002, "message": "uncaptured history"}
                }
            )
        value = {"txs": [{"hash": "tx" + params[0][7:]}]}
    else:
        raise AssertionError(method)
    return Mock(json=lambda: {"result": value})


def test_owned_crash_joins_same_database_and_verifies_both_rpc_windows():
    executor, container = fixture()
    with patch("requests.post", side_effect=response_for):
        executor._pk64_crash_reopen(container, "http://owned-client")
    container.kill.assert_called_once_with(signal="SIGKILL")
    container.start.assert_called_once_with()
    proof = next(
        c
        for c in executor.log.info.call_args_list
        if c.args[0] == "PK64 actual crash reopen and RPC witnesses PASS"
    )
    assert proof.kwargs["recovered_head"] == 1517
    assert [w["number"] for w in proof.kwargs["witnesses"]] == [1001, 1517]
    assert proof.kwargs["container_id"] == "a" * 64


@pytest.mark.parametrize(
    "failure", ["name", "id", "label", "mode", "stopped", "no-anchor"]
)
def test_crash_refuses_unowned_or_unqualified_clients(failure):
    executor, container = fixture()
    if failure == "name":
        container.name = "normal-client"
    elif failure == "id":
        container.id = "not-an-id"
    elif failure == "label":
        container.attrs["Config"]["Labels"] = {}
    elif failure == "mode":
        container.attrs["Config"]["Env"] = []
    elif failure == "stopped":
        container.attrs["State"]["Running"] = False
    else:
        executor.config.startup_block = None
    with patch("requests.post") as rpc, pytest.raises(ValueError):
        executor._pk64_crash_reopen(container, "http://owned-client")
    container.kill.assert_not_called()
    rpc.assert_not_called()


def test_oom_or_non_sigkill_exit_does_not_become_recovery_proof():
    executor, container = fixture()
    container.wait.return_value = {"StatusCode": 1}
    with (
        patch("requests.post", side_effect=response_for),
        pytest.raises(RuntimeError, match="SIGKILL137"),
    ):
        executor._pk64_crash_reopen(container, "http://owned-client")
    container.start.assert_not_called()


def test_recovered_rpc_can_wait_for_background_selection_without_extra_execution():
    executor, container = fixture()
    pending = True

    def reply(*args, **kwargs):
        nonlocal pending
        if kwargs["json"]["method"] == "ots_searchTransactionsAfter" and pending:
            pending = False
            return Mock(
                json=lambda: {
                    "error": {"code": -32002, "message": "background coverage pending"}
                }
            )
        return response_for(*args, **kwargs)

    with patch("requests.post", side_effect=reply), patch("time.sleep") as pause:
        executor._pk64_crash_reopen(container, "http://owned-client")
    pause.assert_called_once_with(0.25)
