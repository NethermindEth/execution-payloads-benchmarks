import os
import re
import time
from pathlib import Path
from typing import Any

import docker
from docker.client import DockerClient
from docker.models.containers import Container
from docker.models.networks import Network as DockerNetwork

from expb.clients import (
    CLIENT_ENGINE_PORT,
    CLIENT_METRICS_PORT,
    CLIENT_P2P_PORT,
    CLIENT_RPC_PORT,
    CLIENT_RPC_WS_PORT,
    CLIENTS_JWT_SECRET_DIR,
    Client,
)
from expb.configs.exports import Exports
from expb.configs.networks import Network
from expb.configs.scenarios import (
    Scenario,
    ScenarioExtraVolume,
    ScenariosImages,
    ScenariosPaths,
    ScenariosResources,
)
from expb.payloads.executor.services.alloy import ALLOY_PYROSCOPE_PORT
from expb.payloads.executor.services.payload_server import PAYLOAD_SERVER_PORT
from expb.payloads.executor.services.snapshots import SnapshotService


EXECUTION_CLIENT_ALIAS = "execution-client"
P2P_FEEDER_HTTP_PORT = 8080


def client_security_opt(scenario_security_opt: list[str]) -> list[str]:
    """
    Security options of the execution client container.

    Docker's default seccomp profile blocks the io_uring syscalls, so a client that
    reads with io_uring silently falls back to synchronous I/O in the container.
    EXPB_CLIENT_IO_URING=1 turns the seccomp filter off for the client container.
    """
    security_opt = list(scenario_security_opt)
    if os.environ.get("EXPB_CLIENT_IO_URING", "0") != "1":
        return security_opt
    if any(opt.startswith("seccomp") for opt in security_opt):
        raise ValueError(
            "EXPB_CLIENT_IO_URING=1 conflicts with the scenario's own seccomp security_opt"
        )
    security_opt.append("seccomp=unconfined")
    return security_opt


# ExecutorConfig class is a collection of helper functions and configuration options for the Executor class
class ExecutorConfig:
    def __init__(
        self,
        scenario: Scenario,
        snapshot_service: SnapshotService,
        paths: ScenariosPaths,
        resources: ScenariosResources | None = None,
        pull_images: bool = False,
        docker_images: ScenariosImages = ScenariosImages(),
        exports: Exports | None = None,
        json_rpc_wait_max_retries: int = 1800,
        cpu_max_frequency_khz: int | None = None,
        offline_cpus: list[int] | None = None,
        dottrace: bool = False,
        dottrace_mode: str = "sampling",
        dotnet_trace: bool = False,
    ) -> None:
        # Executor Basic config
        self.scenario_name: str = scenario.name or "default"
        safe_name = re.sub(r"[^a-zA-Z0-9_-]", "-", self.scenario_name)
        self.executor_name: str = f"expb-executor-{safe_name}"
        self.test_id: str = f"{self.scenario_name}-{time.strftime('%Y%m%d-%H%M%S')}"
        self.startup_wait = scenario.startup_wait
        self.startup_block = scenario.startup_block
        self.startup_wait_for_head = scenario.startup_wait_for_head
        # Executor Client config
        self.network: Network = scenario.network or Network.MAINNET
        self.execution_client: Client = scenario.client
        execution_client_image = scenario.client_image
        if execution_client_image is None:
            execution_client_image = self.execution_client.value.default_image
        self.execution_client_image = execution_client_image
        self.execution_client_extra_flags = scenario.extra_flags
        self.execution_client_extra_env = scenario.extra_env
        self.execution_client_extra_volumes: dict[str, ScenarioExtraVolume] = (
            scenario.extra_volumes
        )
        self.execution_client_extra_commands = scenario.extra_commands
        self.execution_client_security_opt = client_security_opt(scenario.security_opt)
        self.execution_client_cap_add = scenario.cap_add

        # Executor Additional Tooling config
        ## Docker client
        self.docker_client: DockerClient = docker.from_env()
        self.docker_images: ScenariosImages = docker_images
        self.pull_images: bool = pull_images
        self.docker_user: int = os.getuid()
        self.docker_group_add: list[int] = [os.getgid()]
        ## Docker container config
        self.resources: ScenariosResources | None = resources
        self.json_rpc_wait_max_retries: int = json_rpc_wait_max_retries
        self.cpu_max_frequency_khz: int | None = cpu_max_frequency_khz
        self.offline_cpus: list[int] = offline_cpus or []
        self.dottrace: bool = dottrace
        if dottrace_mode not in ("sampling", "tracing", "timeline"):
            raise ValueError(
                f"dottrace_mode must be sampling, tracing, or timeline, got '{dottrace_mode}'"
            )
        self.dottrace_mode: str = dottrace_mode
        self.dotnet_trace: bool = dotnet_trace
        ## K6 script config
        self.k6_payloads_amount: int = scenario.payloads_amount
        self.k6_payloads_delay: float = scenario.payloads_delay
        self.k6_payloads_warmup_delay: float | None = scenario.payloads_warmup_delay
        self.k6_duration: str = scenario.duration
        self.k6_warmup_duration: str = scenario.warmup_duration
        self.k6_warmup_wait: int = scenario.warmup_wait
        self.k6_payloads_skip: int | None = scenario.payloads_skip
        self.k6_payloads_warmup: int | None = scenario.payloads_warmup
        # EXPB_SKIP_OVERRIDE changes the number of payloads skipped before the
        # configured warmup and measured payloads, without editing the scenario.
        _skip_override = os.environ.get("EXPB_SKIP_OVERRIDE")
        if _skip_override is not None:
            if not _skip_override.isdecimal():
                raise ValueError(
                    "EXPB_SKIP_OVERRIDE must be a nonnegative integer, "
                    f"got '{_skip_override}'"
                )
            self.k6_payloads_skip = int(_skip_override)

        # EXPB_WARMUP_OVERRIDE overrides the number of unmeasured warmup payloads
        # without editing the scenario config. A larger warmup lets the OS page
        # cache and client caches reach a warm steady state before measurement.
        _warmup_override = os.environ.get("EXPB_WARMUP_OVERRIDE")
        if _warmup_override:
            try:
                self.k6_payloads_warmup = int(_warmup_override)
            except ValueError:
                pass

        # Executor Directories
        ## Payloads and FCUs
        self.payloads_file: Path = scenario.payloads_file
        self.fcus_file: Path | None = scenario.fcus_file

        ## Work directories
        self.work_dir: Path = paths.work
        ### JWT secret file
        self.jwt_secret_dir: Path = self.work_dir / "jwt-secret"
        self.jwt_secret_file: Path = self.jwt_secret_dir / "jwtsecret.hex"

        ## Snapshot config
        self.snapshot_source: str = scenario.snapshot_source
        self.snapshot_mount_path: str = scenario.snapshot_mount_path
        self.snapshot_service: SnapshotService = snapshot_service

        ## Outputs directory
        timestamp: str = time.strftime("%Y%m%d-%H%M%S")
        self.outputs_dir: Path = paths.outputs / f"{self.executor_name}-{timestamp}"
        self.outputs_dir.mkdir(parents=True, exist_ok=True)

        ## Client Additional Volumes directory
        self.volumes_dir: Path = self.outputs_dir / "volumes"
        if self.execution_client_extra_volumes and any(
            volume
            for volume in self.execution_client_extra_volumes.values()
            if volume.source is None
        ):
            self.volumes_dir.mkdir(parents=True, exist_ok=True)

        ## Client extra Commands outputs directory
        self.extra_commands_outputs_dir: Path = self.outputs_dir / "commands"
        if self.execution_client_extra_commands:
            self.extra_commands_outputs_dir.mkdir(parents=True, exist_ok=True)

        ## K6 script and config files
        self.k6_script_file: Path = self.outputs_dir / "k6-script.js"
        self.k6_config_file: Path = self.outputs_dir / "k6-config.json"
        ### K6 container directories
        self._k6_container_work_dir: str = "/expb"
        self._k6_container_jwt_secret_file: str = f"/{self.jwt_secret_file.name}"
        self._k6_container_script_file: str = (
            f"{self._k6_container_work_dir}/{self.k6_script_file.name}"
        )
        self._k6_container_config_file: str = (
            f"{self._k6_container_work_dir}/{self.k6_config_file.name}"
        )
        self._k6_container_summary_file: str = (
            f"{self._k6_container_work_dir}/k6-summary.json"
        )

        ## Alloy config file
        self.alloy_config_file: Path = self.outputs_dir / "config.alloy"

        ## Pre-built simulate payloads file (only used when evm_warmup is on)
        self.simulate_payloads_file: Path = self.outputs_dir / "simulate-payloads.jsonl"

        ## Payload server config
        self.payload_server_script_file: Path = self.outputs_dir / "payload-server.py"
        self._payload_server_container_port: int = PAYLOAD_SERVER_PORT
        self._payload_server_container_work_dir: str = "/expb"
        self._payload_server_container_script: str = (
            f"{self._payload_server_container_work_dir}/payload-server.py"
        )
        self._payload_server_container_payloads_file: str = "/payloads/payloads.jsonl"
        self._payload_server_container_fcus_file: str = "/payloads/fcus.jsonl"
        self._payload_server_container_simulate_file: str = (
            "/payloads/simulate-payloads.jsonl"
        )

        self._p2p_feeder_container_blocks_file: str = "/blocks/blocks.jsonl"

        # Executor Exports config
        self.exports: Exports | None = exports

    # Executor Helper functions
    @property
    def uses_p2p(self) -> bool:
        return self.network.value.uses_p2p

    @staticmethod
    def get_container_ip(container: Container, network: DockerNetwork) -> str:
        container.reload()
        if container.attrs is None:
            raise ValueError("Container attributes are not available")
        return container.attrs["NetworkSettings"]["Networks"][network.name]["IPAddress"]

    def get_execution_client_name(self) -> str:
        return self.execution_client.value.name.lower()

    ## Docker
    def get_container_name(self, service: str) -> str:
        return f"{self.executor_name}-{service}"

    def get_containers_network_name(self) -> str:
        return self.get_container_name("network")

    ### Execution client
    def get_execution_client_container_name(self) -> str:
        return self.get_container_name(self.execution_client.value.name.lower())

    def get_execution_client_command(self) -> list[str]:
        return self.execution_client.value.get_command(
            instance=self.scenario_name,
            network=self.network,
            extra_flags=self.execution_client_extra_flags,
        )

    def get_execution_client_env(self) -> dict[str, str]:
        env = self.execution_client.value.default_env.copy()
        env.update(self.execution_client_extra_env)
        # EXPB_CLIENT_ENV (comma- or newline-separated KEY=VALUE) injects extra
        # environment into the execution-client container without editing the
        # scenario config, e.g. EXPB_CLIENT_ENV="DOTNET_gcServer=0".
        override = os.environ.get("EXPB_CLIENT_ENV", "")
        if override:
            for item in override.replace("\n", ",").split(","):
                item = item.strip()
                if not item or "=" not in item:
                    continue
                key, _, value = item.partition("=")
                env[key.strip()] = value.strip()
        return env

    def get_execution_client_ports(self) -> dict[str, tuple[str, str]]:
        return {
            f"{CLIENT_RPC_PORT}/tcp": ("127.0.0.1", f"{CLIENT_RPC_PORT}"),
            f"{CLIENT_RPC_WS_PORT}/tcp": ("127.0.0.1", f"{CLIENT_RPC_WS_PORT}"),
            f"{CLIENT_ENGINE_PORT}/tcp": ("127.0.0.1", f"{CLIENT_ENGINE_PORT}"),
            f"{CLIENT_METRICS_PORT}/tcp": ("127.0.0.1", f"{CLIENT_METRICS_PORT}"),
            # Disable p2p
            # f"{CLIENT_P2P_PORT}/tcp": ("127.0.0.1", f"{CLIENT_P2P_PORT}"),
            # f"{CLIENT_P2P_PORT}/udp": ("127.0.0.1", f"{CLIENT_P2P_PORT}"),
        }

    def get_execution_client_aliases(self) -> list[str]:
        # Docker's embedded DNS cannot resolve container names longer than a 63-character label.
        return [EXECUTION_CLIENT_ALIAS]

    def get_execution_metrics_address(self) -> str:
        # Rendered into the Alloy config before the execution container exists, so it cannot be an IP.
        return f"{EXECUTION_CLIENT_ALIAS}:{CLIENT_METRICS_PORT}"

    def get_execution_client_engine_url(
        self,
        container: Container,
        network: DockerNetwork,
    ) -> str:
        container.reload()
        if container.attrs is not None:
            container_ip = container.attrs["NetworkSettings"]["Networks"][network.name][
                "IPAddress"
            ]
            return f"http://{container_ip}:{CLIENT_ENGINE_PORT}"
        else:
            raise ValueError("Container attributes are not available")

    def get_execution_client_rpc_url(
        self,
        container: Container,
        network: DockerNetwork,
    ) -> str:
        container.reload()
        if container.attrs is not None:
            container_ip = container.attrs["NetworkSettings"]["Networks"][network.name][
                "IPAddress"
            ]
            return f"http://{container_ip}:{CLIENT_RPC_PORT}"
        else:
            raise ValueError("Container attributes are not available")

    def get_execution_client_ws_url(
        self,
        container: Container,
        network: DockerNetwork,
    ) -> str:
        return f"ws://{self.get_container_ip(container, network)}:{CLIENT_RPC_WS_PORT}"

    def get_execution_client_sse_url(
        self,
        container: Container,
        network: DockerNetwork,
    ) -> str:
        """Build the SSE data feed URL (served on the JSON-RPC HTTP port)."""
        container.reload()
        if container.attrs is not None:
            container_ip = container.attrs["NetworkSettings"]["Networks"][network.name][
                "IPAddress"
            ]
            sse_path = self.execution_client.value.sse_data_feed_path
            return f"http://{container_ip}:{CLIENT_RPC_PORT}{sse_path}"
        else:
            raise ValueError("Container attributes are not available")

    def get_execution_client_volumes(self) -> list[dict[str, Any]]:
        execution_container_volumes = []
        container_name = self.get_execution_client_container_name()
        for volume_name, volume_config in self.execution_client_extra_volumes.items():
            if not volume_config:
                continue
            source_path: Path | None = None
            source_path_raw = volume_config.source
            if source_path_raw is None:
                source_path = self.volumes_dir / volume_name
                source_path.mkdir(parents=True, exist_ok=True)
            else:
                source_path = Path(source_path_raw)
            execution_container_volumes.append(
                {
                    "bind": volume_config.bind,
                    "config": {
                        "name": f"{container_name}-{volume_name}",
                        "driver": "local",
                        "driver_opts": {
                            "type": "none",
                            "o": f"bind,{volume_config.mode}",
                            "device": str(source_path.resolve()),
                        },
                        "labels": {},
                    },
                }
            )

        # Add execution client snapshot volume, this must have been created beforehand
        snapshot_path = self.snapshot_service.get_snapshot(
            name=self.executor_name, source=self.snapshot_source
        )
        execution_container_volumes.append(
            {
                "bind": self.snapshot_mount_path,
                "config": {
                    "name": f"{container_name}-overlay-merged",
                    "driver": "local",
                    "driver_opts": {
                        "type": "none",
                        "o": "bind,rw,dirsync,noatime",
                        "device": str(snapshot_path.resolve()),
                    },
                },
            }
        )
        execution_container_volumes.append(
            {
                "bind": CLIENTS_JWT_SECRET_DIR,
                "config": {
                    "name": f"{container_name}-jwt-secret",
                    "driver": "local",
                    "driver_opts": {
                        "type": "none",
                        "o": "bind,rw",
                        "device": str(self.jwt_secret_dir.resolve()),
                    },
                },
            }
        )
        return execution_container_volumes

    ### Grafana Alloy
    def get_alloy_container_name(self) -> str:
        return self.get_container_name("alloy")

    def get_alloy_container_image(self) -> str:
        return self.docker_images.alloy

    def get_alloy_volumes(self) -> dict[str, dict[str, str]]:
        return {
            str(self.alloy_config_file.resolve()): {
                "bind": "/etc/alloy/config.alloy",
                "mode": "rw",
            },
        }

    def get_alloy_ports(self) -> dict[str, str]:
        return {
            # f"{ALLOY_PYROSCOPE_PORT}/tcp": f"{ALLOY_PYROSCOPE_PORT}",
        }

    def get_alloy_pyroscope_url(
        self,
        container: Container,
        network: DockerNetwork,
    ) -> str:
        container.reload()
        if container.attrs is not None:
            container_ip = container.attrs["NetworkSettings"]["Networks"][network.name][
                "IPAddress"
            ]
            return f"http://{container_ip}:{ALLOY_PYROSCOPE_PORT}"
        else:
            raise ValueError("Container attributes are not available")

    def get_alloy_command(self) -> list[str]:
        return ["run", "/etc/alloy/config.alloy"]

    ### Payload Server
    def get_payload_server_container_name(self) -> str:
        return self.get_container_name("payload-server")

    def get_payload_server_container_image(self) -> str:
        return self.docker_images.payload_server

    def get_payload_server_volumes(
        self, drop_caches: bool = False, evm_warmup: bool = False
    ) -> dict[str, dict[str, str]]:
        if self.fcus_file is None:
            raise ValueError("The payload server needs a forkchoice updated requests file")
        volumes = {
            str(self.payloads_file.resolve()): {
                "bind": self._payload_server_container_payloads_file,
                "mode": "ro",
            },
            str(self.fcus_file.resolve()): {
                "bind": self._payload_server_container_fcus_file,
                "mode": "ro",
            },
            str(self.payload_server_script_file.resolve()): {
                "bind": self._payload_server_container_script,
                "mode": "ro",
            },
        }
        if evm_warmup:
            volumes[str(self.simulate_payloads_file.resolve())] = {
                "bind": self._payload_server_container_simulate_file,
                "mode": "ro",
            }
        if drop_caches:
            volumes["/proc/sys/vm"] = {
                "bind": "/host_proc_sys_vm",
                "mode": "rw",
            }
        return volumes

    def get_payload_server_command(self) -> list[str]:
        return ["python3", self._payload_server_container_script]

    def get_payload_server_environment(
        self,
        el_rpc_url: str = "",
        drop_caches: bool = False,
        drop_caches_sync: bool = True,
        evm_warmup: bool = False,
        client_sse_url: str = "",
    ) -> dict[str, str]:
        skip = self.k6_payloads_skip or 0
        warmup = self.k6_payloads_warmup or 0
        amount = self.k6_payloads_amount
        env = {
            "EXPB_PAYLOADS_FILE": self._payload_server_container_payloads_file,
            "EXPB_FCUS_FILE": self._payload_server_container_fcus_file,
            "EXPB_SKIP": str(skip),
            "EXPB_TOTAL": str(warmup + amount),
            "EXPB_SERVER_PORT": str(self._payload_server_container_port),
        }
        if el_rpc_url:
            env["EXPB_EL_RPC_URL"] = el_rpc_url
            env["EXPB_GC_DRAIN_SKIP"] = str(skip + warmup)
        if evm_warmup and el_rpc_url:
            env["EXPB_SIMULATE_FILE"] = self._payload_server_container_simulate_file
        if drop_caches:
            env["EXPB_DROP_CACHES"] = "1"
            env["EXPB_DROP_CACHES_SYNC"] = "1" if drop_caches_sync else "0"
            env["EXPB_DROP_CACHES_SKIP"] = str(skip + warmup)
        if client_sse_url:
            env["EXPB_CLIENT_SSE_URL"] = client_sse_url
            env["EXPB_CLIENT_SSE_SKIP"] = str(skip + warmup)
        return env

    def get_payload_server_url(
        self,
        container: Container,
        network: Network,
    ) -> str:
        container.reload()
        if container.attrs is not None:
            container_ip = container.attrs["NetworkSettings"]["Networks"][network.name][
                "IPAddress"
            ]
            return f"http://{container_ip}:{self._payload_server_container_port}"
        else:
            raise ValueError("Container attributes are not available")

    def get_p2p_feeder_container_name(self) -> str:
        return self.get_container_name("p2p-feeder")

    def get_p2p_feeder_container_image(self) -> str:
        return self.docker_images.p2p_feeder

    def get_p2p_feeder_volumes(self) -> dict[str, dict[str, str]]:
        return {
            str(self.payloads_file.resolve()): {
                "bind": self._p2p_feeder_container_blocks_file,
                "mode": "ro",
            },
        }

    def get_p2p_feeder_command(self, el_rpc_url: str, el_ws_url: str) -> list[str]:
        warmup = self.k6_payloads_warmup or 0
        return [
            "-mode=serve",
            f"-blocks={self._p2p_feeder_container_blocks_file}",
            f"-client={self.execution_client.value.name}",
            f"-rpc-url={el_rpc_url}",
            f"-ws-url={el_ws_url}",
            f"-p2p-port={CLIENT_P2P_PORT}",
            f"-http-addr=:{P2P_FEEDER_HTTP_PORT}",
            f"-limit={warmup + self.k6_payloads_amount}",
            f"-connect-timeout={self.startup_wait + self.json_rpc_wait_max_retries}s",
        ]

    def get_p2p_feeder_url(self, container: Container, network: DockerNetwork) -> str:
        return f"http://{self.get_container_ip(container, network)}:{P2P_FEEDER_HTTP_PORT}"

    ### Grafana K6
    def get_k6_container_name(self) -> str:
        return self.get_container_name("k6")

    def get_k6_container_image(self) -> str:
        return self.docker_images.k6

    def get_k6_volumes(self) -> dict[str, dict[str, str]]:
        return {
            str(self.jwt_secret_file.resolve()): {
                "bind": self._k6_container_jwt_secret_file,
                "mode": "rw",
            },
            str(self.outputs_dir.resolve()): {
                "bind": self._k6_container_work_dir,
                "mode": "rw",
            },
        }

    def get_k6_environment(self) -> dict[str, str]:
        environment = {}
        if self.exports and self.exports.prometheus_rw:
            environment["K6_PROMETHEUS_RW_TREND_STATS"] = (
                "min,max,avg,med,p(90),p(95),p(99)"
            )
            environment["K6_PROMETHEUS_RW_SERVER_URL"] = (
                self.exports.prometheus_rw.endpoint
            )
            if self.exports.prometheus_rw.basic_auth:
                environment["K6_PROMETHEUS_RW_USERNAME"] = (
                    self.exports.prometheus_rw.basic_auth.username
                )
                environment["K6_PROMETHEUS_RW_PASSWORD"] = (
                    self.exports.prometheus_rw.basic_auth.password
                )
        return environment

    def get_k6_command(
        self,
        execution_client_engine_url: str,
        payload_server_url: str,
        collect_per_payload_metrics: bool,
        enable_logging: bool,
        per_payload_metrics_logs: bool,
        p2p_feeder_url: str = "",
    ) -> list[str]:
        command = [
            "run",
            self._k6_container_script_file,
            "--summary-mode=full",
            f"--summary-export={self._k6_container_summary_file}",
            f"--env=EXPB_CONFIG_FILE_PATH={self._k6_container_config_file}",
        ]
        if p2p_feeder_url:
            command.append(f"--env=EXPB_P2P_FEEDER_URL={p2p_feeder_url}")
        else:
            command.extend(
                [
                    f"--env=EXPB_JWTSECRET_FILE_PATH={self._k6_container_jwt_secret_file}",
                    f"--env=EXPB_PAYLOAD_SERVER_URL={payload_server_url}",
                    f"--env=EXPB_ENGINE_ENDPOINT={execution_client_engine_url}",
                ]
            )
        command += [
            f"--env=EXPB_PAYLOADS_DELAY={self.k6_payloads_delay}",
            f"--env=EXPB_PAYLOADS_WARMUP_DELAY={self.k6_payloads_warmup_delay}",
            f"--env=EXPB_PAYLOADS_WARMUP={self.k6_payloads_warmup}",
            f"--env=EXPB_PER_PAYLOAD_METRICS={int(collect_per_payload_metrics)}",
            f"--env=EXPB_ENABLE_LOGGING={int(enable_logging)}",
            f"--env=EXPB_PER_PAYLOAD_METRICS_LOGS={int(per_payload_metrics_logs)}",
            f"--env=EXPB_WARMUP_WAIT={self.k6_warmup_wait}",
            f"--env=testid={self.test_id}",
        ]
        # Run-general tags: pass as output-level --tag so they attach to EVERY
        # exported series, including k6's self-emitted engine metrics
        # (k6_iterations_total, k6_vus, k6_data_*), which do not inherit the
        # script-side options.tags / scenario tags in the Prometheus
        # remote-write output.
        run_tags = {
            "testid": self.test_id,
            "tool": "expb",
            "client_type": self.execution_client.value.name,
        }
        for key, value in run_tags.items():
            command.append(f"--tag={key}={value}")
        if self.exports is not None and self.exports.prometheus_rw is not None:
            command.append("--out=experimental-prometheus-rw")
            for tag in self.exports.prometheus_rw.tags:
                command.append(f"--tag={tag}")
        else:
            k6_results_jsonl_file = f"{self._k6_container_work_dir}/k6-results.jsonl"
            command.append(f"--out=json={k6_results_jsonl_file}")
        return command
