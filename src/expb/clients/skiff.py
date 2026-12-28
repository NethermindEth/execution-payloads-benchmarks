from expb.clients.client_config import (
    CLIENT_ENGINE_PORT,
    CLIENT_RPC_PORT,
    CLIENTS_DATA_DIR,
    CLIENTS_JWT_SECRET_FILE,
    ClientConfig,
)
from expb.configs.networks import Network


class SkiffConfig(ClientConfig):
    def __init__(self):
        super().__init__(
            name="skiff",
            default_image="ghcr.io/lukaszrozmej/skiff:latest",
            # The image's entrypoint (skiff-node) expects the database in /data; call the node directly.
            docker_entrypoint=["/usr/bin/tini", "-g", "--", "skiff"],
            default_command=[
                "db",
                CLIENTS_DATA_DIR,
                "--jwt",
                CLIENTS_JWT_SECRET_FILE,
                "--engine-port",
                str(CLIENT_ENGINE_PORT),
                "--rpc-port",
                str(CLIENT_RPC_PORT),
                "--host",
                "0.0.0.0",
            ],
            # Skiff has no Prometheus endpoint and no peering; it reads state through io_uring
            # with direct I/O and locked buffers.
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
