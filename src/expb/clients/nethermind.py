import os

from expb.clients.client_config import (
    CLIENT_ENGINE_PORT,
    CLIENT_METRICS_PORT,
    CLIENT_P2P_PORT,
    CLIENT_RPC_PORT,
    CLIENT_RPC_WS_PORT,
    CLIENTS_DATA_DIR,
    CLIENTS_JWT_SECRET_FILE,
    ClientConfig,
)
from expb.configs.networks import Network


class NethermindConfig(ClientConfig):
    def __init__(self):
        super().__init__(
            name="nethermind",
            default_image="nethermindeth/nethermind:master",
            default_command=[
                f"--datadir={CLIENTS_DATA_DIR}",
                f"--Network.P2PPort={CLIENT_P2P_PORT}",
                f"--Network.DiscoveryPort={CLIENT_P2P_PORT}",
                "--JsonRpc.Enabled=true",
                "--JsonRpc.Host=0.0.0.0",
                f"--JsonRpc.Port={CLIENT_RPC_PORT}",
                "--Init.WebSocketsEnabled=true",
                f"--JsonRpc.WebSocketsPort={CLIENT_RPC_WS_PORT}",
                f"--JsonRpc.JwtSecretFile={CLIENTS_JWT_SECRET_FILE}",
                "--JsonRpc.EngineHost=0.0.0.0",
                f"--JsonRpc.EnginePort={CLIENT_ENGINE_PORT}",
                "--JsonRpc.EnabledModules=Eth,Subscribe,Trace,TxPool,Web3,Personal,Proof,Net,Parity,Health,Rpc,Debug,Admin",
                "--Metrics.Enabled=true",
                f"--Metrics.ExposePort={CLIENT_METRICS_PORT}",
                "--Metrics.ExposeHost=0.0.0.0",
                # Required for SSE data feed (/data/events)
                "--HealthChecks.Enabled=true",
                "--Init.LogRules=Consensus.Processing.ProcessingStats:Debug",
                # Disable peering
                "--Init.DiscoveryEnabled=false",
                "--Network.MaxActivePeers=0",
            ],
            prometheus_metrics_path="/metrics",
            # Only the processing statistics: without the filter Nethermind also builds the
            # forkChoice payload (the whole head block with every transaction, receipt and log)
            # for the benchmark's own subscription, perturbing what is being measured.
            sse_data_feed_path="/data/events?events=processed",
            # No GC or code-generation overrides: the client must run the way it
            # runs in production, or the benchmark measures a configuration nobody
            # ships. Set them per scenario (extra_flags/extra_env) or per run
            # (EXPB_CLIENT_ENV) when an experiment genuinely needs them.
            default_env={},
            entrypoint="/nethermind/nethermind",
        )

    def get_command(
        self,
        instance: str,
        network: Network,
        extra_flags: list[str] = [],
    ) -> list[str]:
        command = [
            f"--Metrics.NodeName={instance}",
        ]
        if network == Network.MAINNET:
            command.extend(
                [
                    "--config=mainnet",
                    "--Init.BaseDbPath=mainnet",
                ]
            )
        defaults = self.default_command
        if os.environ.get("EXPB_PK64_ENABLE_OTS") == "1":
            defaults = [flag + ",Ots" if flag.startswith("--JsonRpc.EnabledModules=") and "Ots" not in flag.split("=", 1)[1].split(",") else flag for flag in defaults]
        return defaults + command + extra_flags
