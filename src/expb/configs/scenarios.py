import re
from pathlib import Path
from typing import Literal

from pydantic import (
    BaseModel,
    Field,
    FilePath,
    field_serializer,
    field_validator,
    model_validator,
)

from expb.clients import Client
from expb.configs.defaults import (
    ALLOY_DEFAULT_IMAGE,
    DOCKER_CONTAINER_DEFAULT_CPUS,
    DOCKER_CONTAINER_DEFAULT_DOWNLOAD_SPEED,
    DOCKER_CONTAINER_DEFAULT_MEM_LIMIT,
    DOCKER_CONTAINER_DEFAULT_UPLOAD_SPEED,
    K6_DEFAULT_IMAGE,
    OUTPUTS_DEFAULT_DIR,
    P2P_FEEDER_DEFAULT_IMAGE,
    PAYLOAD_SERVER_DEFAULT_IMAGE,
    WORK_DEFAULT_DIR,
)
from expb.configs.exports import Exports
from expb.configs.networks import Network
from expb.configs.snapshots import SnapshotBackend

TC_RATE_PATTERN = re.compile(r"\d+(\.\d+)?([kmgt]?bit|[kmgt]?bps)", re.IGNORECASE)


class ScenarioExtraVolume(BaseModel):
    bind: str = Field(
        description="Path to the volume bind inside the execution client docker container.",
        min_length=1,
    )
    source: Path | None = Field(
        description="Path to the volume source on the host.",
        default=None,
    )
    mode: str = Field(
        description="Mode of the volume.",
        default="rw",
    )

    @model_validator(mode="after")
    def validate_source(self):
        if self.source is not None:
            if not self.source.exists():
                raise ValueError(
                    f"Extra volume source path does not exist: {self.source}"
                )
        return self


class Scenario(BaseModel):
    # General
    name: str | None = Field(
        description="Name of the scenario.",
        default=None,
    )
    client: Client = Field(
        description="Execution client.",
    )
    payloads_file: FilePath = Field(
        description="Path to the payloads requests, or to the blocks file (generate-blocks) on p2p networks such as xdc.",
        alias="payloads",
    )
    fcus_file: FilePath | None = Field(
        description="Path to the forkchoice updated requests. Required on Engine API networks, unused on p2p networks.",
        alias="fcus",
        default=None,
    )
    network: Network = Field(
        description="Network to use for the scenario.",
        default=Network.MAINNET,
    )
    client_image: str | None = Field(
        description="Execution client image.",
        alias="image",
        default=None,
    )
    repeat: int = Field(
        description="Number of times to repeat the scenario.",
        default=1,
        ge=1,
    )
    # Payloads configuration
    payloads_skip: int | None = Field(
        description="Number of payloads to skip. Unsupported on p2p networks, where feeding starts after the snapshot head.",
        alias="skip",
        default=0,
        ge=0,
    )
    payloads_amount: int = Field(
        description="Number of payloads to execute.",
        alias="amount",
        default=1,
        ge=1,
    )
    payloads_warmup: int | None = Field(
        description="Number of payloads to execute as warmup(no metrics will be collected for those).",
        alias="warmup",
        default=None,
        ge=0,
    )
    payloads_delay: float = Field(
        description="Delay between payloads requests in seconds.",
        alias="delay",
        default=0.0,
        ge=0.0,
    )
    payloads_warmup_delay: float | None = Field(
        description="Delay between warmup payloads requests in seconds.",
        alias="warmup_delay",
        default=None,
        ge=0.0,
    )
    # Bench execution configuration
    duration: str = Field(
        description="Duration of the scenario.",
        default="10m",
    )
    warmup_duration: str = Field(
        description="Duration of the scenario warmup (k6 setup duration).",
        default="10m",
    )
    startup_wait: int = Field(
        description="Wait time for client startup in seconds.",
        default=30,
        ge=0,
    )
    startup_block: int | None = Field(
        description="Processed snapshot block required before sending warmup or measured payloads.",
        default=None,
        ge=0,
        strict=True,
    )
    startup_wait_for_head: bool = Field(
        description="Wait for the first payload parent and two equal head readings when startup_block is unset.",
        default=False,
        strict=True,
    )
    warmup_wait: int = Field(
        description="Wait time between warmup and payloads requests in seconds.",
        default=0,
        ge=0,
    )
    # Snapshot
    snapshot_source: str = Field(
        description="Snapshot source for the selected client and network (either a path or zfs snapshot name).",
    )
    snapshot_backend: SnapshotBackend = Field(
        description="Snapshot backend to use.",
        default=SnapshotBackend.OVERLAY,
    )
    snapshot_mount_path: Literal["/execution-data", "/execution-data/geth"] = Field(
        description="Path where the snapshot is mounted in the execution client container.",
        default="/execution-data",
    )
    snapshot_path: Path | None = Field(
        description="Path to the snapshot directory for copy backend (overrides work_dir).",
        default=None,
    )
    # Execution client configuration
    extra_flags: list[str] = Field(
        description="Extra flags to pass to the execution client.",
        default=[],
    )
    extra_env: dict[str, str] = Field(
        description="Extra environment variables to pass to the execution client.",
        default={},
    )
    extra_volumes: dict[str, ScenarioExtraVolume] = Field(
        description="Extra volumes to mount into the execution client docker container.",
        default={},
    )
    extra_commands: list[str] = Field(
        description="Extra commands to run in the execution client docker container during the test execution.",
        default=[],
    )
    security_opt: list[str] = Field(
        description="Docker security options for the execution client container (e.g., seccomp=unconfined).",
        default=[],
    )
    cap_add: list[str] = Field(
        description="Linux capabilities to add to the execution client container (e.g., PERFMON for in-process perf counters).",
        default=[],
    )

    @field_validator("client", mode="before")
    @classmethod
    def validate_client(cls, v) -> Client:
        if isinstance(v, str):
            return Client.from_name(v)
        elif isinstance(v, Client):
            return v
        else:
            raise ValueError(f"Invalid client: {v}")

    @field_serializer("client")
    def serialize_client(self, v: Client) -> str:
        return v.value.name

    @field_validator("network", mode="before")
    @classmethod
    def validate_network(cls, v) -> Network:
        if isinstance(v, str):
            return Network.from_name(v)
        elif isinstance(v, Network):
            return v
        else:
            raise ValueError(f"Invalid network: {v}")

    @field_serializer("network")
    def serialize_network(self, v: Network) -> str:
        return v.value.name

    @model_validator(mode="after")
    def validate_payloads_delays(self):
        if self.payloads_warmup_delay is None:
            self.payloads_warmup_delay = self.payloads_delay
        return self

    @model_validator(mode="after")
    def validate_network_inputs(self):
        if not self.client.value.supports_network(self.network):
            raise ValueError(
                f"Client {self.client.value.name} does not support network {self.network.value.name}"
            )
        if self.network.value.uses_p2p:
            if self.payloads_skip:
                raise ValueError(
                    "skip is not supported on p2p networks: the feeder starts after the snapshot head"
                )
        elif self.fcus_file is None:
            raise ValueError(
                f"fcus is required on network {self.network.value.name}"
            )
        return self


class ScenariosPaths(BaseModel):
    work: Path = Field(
        description="Path to the work directory.",
        default=WORK_DEFAULT_DIR,
    )
    outputs: Path = Field(
        description="Path to the outputs directory.",
        default=OUTPUTS_DEFAULT_DIR,
    )


class ScenariosResources(BaseModel):
    cpu: int = Field(
        description="Number of CPUs to use for the scenario.",
        default=DOCKER_CONTAINER_DEFAULT_CPUS,
    )
    mem: str = Field(
        description="Memory limit for the scenario.",
        default=DOCKER_CONTAINER_DEFAULT_MEM_LIMIT,
    )
    limit_bandwidth: bool = Field(
        description="Shape the execution client container's network to download_speed/upload_speed. Applies to all of its traffic, Engine API included.",
        default=False,
    )
    download_speed: str = Field(
        description="Download speed for the scenario, as a tc rate (e.g. '50mbit').",
        default=DOCKER_CONTAINER_DEFAULT_DOWNLOAD_SPEED,
    )
    upload_speed: str = Field(
        description="Upload speed for the scenario, as a tc rate (e.g. '15mbit').",
        default=DOCKER_CONTAINER_DEFAULT_UPLOAD_SPEED,
    )
    cpuset: str | None = Field(
        description="CPU cores to pin the execution client container to (e.g., '0-3', '0,1,2,3'). Maps to Docker --cpuset-cpus.",
        default=None,
    )
    infra_cpuset: str | None = Field(
        description="CPU cores to pin infrastructure containers (K6, Alloy, payload server, p2p feeder) to (e.g., '4-5'). Maps to Docker --cpuset-cpus.",
        default=None,
    )
    mem_swappiness: int | None = Field(
        description="Memory swappiness for the execution client container (0-100). None inherits host default. Low values preserve heap but evict page cache, which hurts I/O-heavy workloads.",
        default=None,
        ge=0,
        le=100,
    )

    @field_validator("download_speed", "upload_speed")
    @classmethod
    def validate_tc_rate(cls, value: str) -> str:
        if not TC_RATE_PATTERN.fullmatch(value):
            raise ValueError(
                f"Invalid tc rate '{value}', expected e.g. '50mbit', '1gbit', '500kbps'"
            )
        return value


class ScenariosImages(BaseModel):
    k6: str = Field(
        description="Image to use for the k6 container.",
        default=K6_DEFAULT_IMAGE,
    )
    alloy: str = Field(
        description="Image to use for the alloy container.",
        default=ALLOY_DEFAULT_IMAGE,
    )
    payload_server: str = Field(
        description="Image to use for the payload server container.",
        default=PAYLOAD_SERVER_DEFAULT_IMAGE,
    )
    p2p_feeder: str = Field(
        description="Image to use for the p2p feeder container (p2p networks such as xdc).",
        default=P2P_FEEDER_DEFAULT_IMAGE,
    )


class Scenarios(BaseModel):
    # General
    pull_images: bool = Field(
        description="Pull the docker images before execution.",
        default=False,
    )
    cpu_max_frequency_khz: int | None = Field(
        description="Cap CPU scaling_max_freq to this value (in kHz) during benchmarks to prevent turbo boost. "
        "Use the CPU's nominal/base frequency (e.g., 3800000 for 3.8 GHz). "
        "Original frequencies are restored after each scenario.",
        default=None,
        ge=100000,
    )
    offline_cpus: list[int] = Field(
        description="Override: explicit list of CPU IDs to offline during benchmarks. "
        "When empty (default), HT siblings are auto-detected from cpuset and infra_cpuset topology.",
        default=[],
    )
    dottrace: bool = Field(
        description="Enable dotTrace profiling of the execution client. "
        "Automatically installs dotTrace CLI tools if not present. "
        "Snapshot is saved to the outputs directory.",
        default=False,
    )
    docker_images: ScenariosImages = Field(
        description="Images configuration for the scenarios.",
        alias="images",
        default=ScenariosImages(),
    )
    paths: ScenariosPaths = Field(
        description="Paths configuration for the scenarios.",
    )
    # Exports
    exports: Exports | None = Field(
        description="Exports configuration for the scenarios.",
        alias="export",
        default=None,
    )
    # Resources
    resources: ScenariosResources | None = Field(
        description="Resources configuration for the scenarios.",
        default=None,
    )
    # Scenarios
    scenarios_configs: dict[str, Scenario] = Field(
        description="Scenarios configurations.",
        alias="scenarios",
        default={},
    )

    @model_validator(mode="after")
    def validate_scenarios(self):
        if len(self.scenarios_configs) == 0:
            raise ValueError("Scenarios configuration cannot be empty")

        # Set scenario name to the scenario config key
        for scenario_name, scenario_config in self.scenarios_configs.items():
            scenario_config.name = scenario_name
        return self
