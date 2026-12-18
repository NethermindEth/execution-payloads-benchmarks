from expb.clients.client_config import (
    CLIENT_METRICS_PORT,
    CLIENT_P2P_PORT,
    CLIENT_RPC_PORT,
    CLIENT_RPC_WS_PORT,
    CLIENTS_DATA_DIR,
    ClientConfig,
)
from expb.configs.networks import Network


class XdposchainConfig(ClientConfig):
    def __init__(self):
        super().__init__(
            name="xdposchain",
            default_image="xinfinorg/xdposchain:v2.7.1",
            default_command=[
                f"--datadir={CLIENTS_DATA_DIR}",
                f"--port={CLIENT_P2P_PORT}",
                "--http",
                "--http-addr=0.0.0.0",
                f"--http-port={CLIENT_RPC_PORT}",
                "--http-vhosts=*",
                "--http-api=eth,net,web3,debug,admin,XDPoS",
                "--ws",
                "--ws-addr=0.0.0.0",
                f"--ws-port={CLIENT_RPC_WS_PORT}",
                "--ws-api=eth,net,web3",
                "--ws-origins=*",
                "--metrics",
                "--metrics-addr=0.0.0.0",
                f"--metrics-port={CLIENT_METRICS_PORT}",
                # Only the trusted p2p feeder, added at runtime, may connect.
                "--nodiscover",
                "--maxpeers=1",
            ],
            prometheus_metrics_path="/debug/metrics/prometheus",
            # The image's own entrypoint is a node bootstrap script; each network is a separate
            # binary because XDPoSChain compiles its chain constants in.
            docker_entrypoint=["/usr/bin/XDC-mainnet"],
            networks=(Network.XDC,),
        )

    def get_command(
        self,
        instance: str,
        network: Network,
        extra_flags: list[str] = [],
    ) -> list[str]:
        command = []
        if network == Network.XDC:
            command.extend(
                [
                    f"--networkid={network.value.chain_id}",
                    "--syncmode=full",
                    # The official mainnet nodes run archive; XDPoSChain#268 reports full sync
                    # failing without it.
                    "--gcmode=archive",
                ]
            )
        return self.default_command + command + extra_flags
