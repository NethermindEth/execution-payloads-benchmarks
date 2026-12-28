from enum import Enum

from expb.clients.asmeth import AsmethConfig
from expb.clients.besu import BesuConfig
from expb.clients.client_config import (
    CLIENT_ENGINE_PORT,
    CLIENT_METRICS_PORT,
    CLIENT_P2P_PORT,
    CLIENT_RPC_PORT,
    CLIENT_RPC_WS_PORT,
    CLIENTS_DATA_DIR,
    CLIENTS_JWT_SECRET_DIR,
    CLIENTS_JWT_SECRET_FILE,
    ClientConfig,
)
from expb.clients.erigon import ErigonConfig
from expb.clients.ethrex import EthrexConfig
from expb.clients.geth import GethConfig
from expb.clients.nethermind import NethermindConfig
from expb.clients.nimbusel import NimbusELConfig
from expb.clients.reth import RethConfig
from expb.clients.skiff import SkiffConfig
from expb.clients.xdposchain import XdposchainConfig


class Client(Enum):
    NETHERMIND = NethermindConfig()
    BESU = BesuConfig()
    RETH = RethConfig()
    GETH = GethConfig()
    ERIGON = ErigonConfig()
    ETHREX = EthrexConfig()
    NIMBUSEL = NimbusELConfig()
    XDPOSCHAIN = XdposchainConfig()
    SKIFF = SkiffConfig()
    ASMETH = AsmethConfig()

    @classmethod
    def from_name(cls, name: str) -> "Client":
        name_lower = name.lower()
        for client in cls:
            client_name_lower = client.value.name.lower()
            if client_name_lower == name_lower:
                return client

        raise ValueError(f"Invalid client name: {name}.")

    @classmethod
    def all_client_names(cls) -> list[str]:
        return [client.value.name for client in cls]


__all__ = [
    "Client",
    "ClientConfig",
    "CLIENTS_DATA_DIR",
    "CLIENTS_JWT_SECRET_DIR",
    "CLIENTS_JWT_SECRET_FILE",
    "CLIENT_RPC_PORT",
    "CLIENT_RPC_WS_PORT",
    "CLIENT_ENGINE_PORT",
    "CLIENT_METRICS_PORT",
    "CLIENT_P2P_PORT",
]
