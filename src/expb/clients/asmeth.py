from expb.clients.client_config import (
    CLIENT_ENGINE_PORT,
    CLIENTS_DATA_DIR,
    CLIENTS_JWT_SECRET_FILE,
    ClientConfig,
)
from expb.configs.networks import Network


class AsmethConfig(ClientConfig):
    def __init__(self):
        super().__init__(
            name="asmeth",
            default_image="ghcr.io/lukaszrozmej/asmeth:latest",
            default_command=[
                "run",
                "--datadir",
                CLIENTS_DATA_DIR,
                "--jwt",
                CLIENTS_JWT_SECRET_FILE,
                "--engine-port",
                str(CLIENT_ENGINE_PORT),
                "--listen-any",
            ],
            # asmeth serves eth_blockNumber only on the JWT-authenticated Engine port, has no
            # Prometheus endpoint and reads state through io_uring.
            json_rpc_port=CLIENT_ENGINE_PORT,
            json_rpc_requires_jwt=True,
            docker_security_opt=["seccomp=unconfined"],
            docker_ulimits=[{"name": "memlock", "soft": -1, "hard": -1}],
        )

    def get_command(
        self,
        instance: str,
        network: Network,
        extra_flags: list[str] = [],
    ) -> list[str]:
        return self.default_command + extra_flags
