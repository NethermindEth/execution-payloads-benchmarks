from expb.configs.networks import Network

CLIENTS_DATA_DIR = "/execution-data"
CLIENTS_JWT_SECRET_DIR = "/jwt-secret"
CLIENTS_JWT_SECRET_FILE = f"{CLIENTS_JWT_SECRET_DIR}/jwtsecret.hex"

CLIENT_RPC_PORT = 8545
CLIENT_RPC_WS_PORT = 8546
CLIENT_ENGINE_PORT = 8551
CLIENT_METRICS_PORT = 6060
CLIENT_P2P_PORT = 30303


class ClientConfig:
    def __init__(
        self,
        name: str,
        default_image: str,
        default_command: list[str] = [],
        default_env: dict[str, str] = {},
        prometheus_metrics_path: str = "/metrics",
        sse_data_feed_path: str | None = None,
        entrypoint: str | None = None,
        networks: tuple[Network, ...] = (Network.MAINNET,),
        docker_entrypoint: list[str] | None = None,
        json_rpc_port: int = CLIENT_RPC_PORT,
        json_rpc_requires_jwt: bool = False,
        docker_security_opt: list[str] = [],
        docker_ulimits: list[dict[str, str | int]] = [],
    ):
        self.name = name
        self.default_image = default_image
        self.default_command = default_command
        self.default_env = default_env
        self.prometheus_metrics_path = prometheus_metrics_path
        self.sse_data_feed_path = sse_data_feed_path
        self.entrypoint = entrypoint
        self.networks = networks
        self.docker_entrypoint = docker_entrypoint
        # Port and authentication of the eth_blockNumber readiness probe.
        self.json_rpc_port = json_rpc_port
        self.json_rpc_requires_jwt = json_rpc_requires_jwt
        # Container options the client cannot run without, merged with the scenario's.
        self.docker_security_opt = docker_security_opt
        self.docker_ulimits = docker_ulimits

    def supports_network(self, network: Network) -> bool:
        return network in self.networks

    def get_command(
        self,
        instance: str,
        network: Network,
        extra_flags: list[str] = [],
    ) -> list[str]:
        raise NotImplementedError("get_network_command is not implemented")

    def __str__(self) -> str:
        return self.name
