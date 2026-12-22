"""Per-container resource usage, sampled from the Docker stats stream (about once a second).

Host-wide exporters cannot separate the client from k6, the feeder or anything else on the host,
and usually scrape too coarsely for runs that last a couple of minutes.
"""

import json
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from docker.models.containers import Container

from expb.logging import Logger


@dataclass
class ContainerStatsSample:
    timestamp: float
    cpu_cores: float | None
    mem_bytes: int | None
    mem_cache_bytes: int | None
    disk_read_bytes: int | None
    disk_write_bytes: int | None
    net_rx_bytes: int | None
    net_tx_bytes: int | None


def _cpu_cores(stats: dict) -> float | None:
    cpu = stats.get("cpu_stats") or {}
    precpu = stats.get("precpu_stats") or {}
    try:
        usage_delta = cpu["cpu_usage"]["total_usage"] - precpu["cpu_usage"]["total_usage"]
        system_delta = cpu["system_cpu_usage"] - precpu["system_cpu_usage"]
    except (KeyError, TypeError):
        return None
    online_cpus = cpu.get("online_cpus") or len(cpu["cpu_usage"].get("percpu_usage") or [])
    if system_delta <= 0 or online_cpus <= 0:
        return None
    return usage_delta / system_delta * online_cpus


def _memory(stats: dict) -> tuple[int | None, int | None]:
    memory = stats.get("memory_stats") or {}
    usage = memory.get("usage")
    if usage is None:
        return None, None
    detail = memory.get("stats") or {}
    # Same working-set definition as `docker stats`: page cache the kernel can drop is not counted.
    inactive_file = detail.get("inactive_file", detail.get("total_inactive_file", 0))
    cache = detail.get("file", detail.get("cache"))
    return usage - inactive_file, cache


def _disk_bytes(stats: dict) -> tuple[int | None, int | None]:
    blkio = stats.get("blkio_stats")
    if blkio is None:
        return None, None
    # Docker sends an empty list, not zeros, until the container does its first I/O.
    entries = blkio.get("io_service_bytes_recursive") or []
    totals = {"read": 0, "write": 0}
    for entry in entries:
        op = str(entry.get("op", "")).lower()
        if op in totals:
            totals[op] += int(entry.get("value", 0))
    return totals["read"], totals["write"]


def _network_bytes(stats: dict) -> tuple[int | None, int | None]:
    networks = stats.get("networks")
    if not networks:
        return None, None
    rx = sum(int(n.get("rx_bytes", 0)) for n in networks.values())
    tx = sum(int(n.get("tx_bytes", 0)) for n in networks.values())
    return rx, tx


def parse_docker_stats(stats: dict, timestamp: float) -> ContainerStatsSample:
    """Turn one Docker stats document into a sample; fields the platform does not report are None."""
    mem_bytes, mem_cache_bytes = _memory(stats)
    disk_read, disk_write = _disk_bytes(stats)
    net_rx, net_tx = _network_bytes(stats)
    return ContainerStatsSample(
        timestamp=timestamp,
        cpu_cores=_cpu_cores(stats),
        mem_bytes=mem_bytes,
        mem_cache_bytes=mem_cache_bytes,
        disk_read_bytes=disk_read,
        disk_write_bytes=disk_write,
        net_rx_bytes=net_rx,
        net_tx_bytes=net_tx,
    )


def summarize_container_stats(samples: list[ContainerStatsSample]) -> dict[str, float | int | None]:
    """Mean/max CPU and memory, and disk/network totals (counters are cumulative)."""

    def values(name: str) -> list[float]:
        return [v for s in samples if (v := getattr(s, name)) is not None]

    def delta(name: str) -> int | None:
        series = values(name)
        return int(series[-1] - series[0]) if len(series) >= 2 else None

    cpu = values("cpu_cores")
    mem = values("mem_bytes")
    return {
        "samples": len(samples),
        "duration_s": samples[-1].timestamp - samples[0].timestamp if samples else 0.0,
        "cpu_cores_mean": sum(cpu) / len(cpu) if cpu else None,
        "cpu_cores_max": max(cpu) if cpu else None,
        "mem_bytes_mean": int(sum(mem) / len(mem)) if mem else None,
        "mem_bytes_max": int(max(mem)) if mem else None,
        "disk_read_bytes": delta("disk_read_bytes"),
        "disk_write_bytes": delta("disk_write_bytes"),
        "net_rx_bytes": delta("net_rx_bytes"),
        "net_tx_bytes": delta("net_tx_bytes"),
    }


class ContainerStatsSampler:
    """Writes one JSON line per Docker stats sample to ``output_file`` from a background thread."""

    def __init__(self, container: Container, output_file: Path, logger: Logger = Logger()):
        self._container = container
        self._output_file = output_file
        self._log = logger
        self._stop = threading.Event()
        self._samples: list[ContainerStatsSample] = []
        self._thread = threading.Thread(target=self._run, name="container-stats", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _run(self) -> None:
        try:
            with self._output_file.open("w") as output:
                for stats in self._container.stats(stream=True, decode=True):
                    if self._stop.is_set():
                        break
                    sample = parse_docker_stats(stats, time.time())
                    self._samples.append(sample)
                    output.write(json.dumps(asdict(sample)) + "\n")
                    output.flush()
        except Exception as e:
            if not self._stop.is_set():
                self._log.warning("Container stats sampling stopped", error=type(e).__name__)

    def stop(self, timeout: float = 5.0) -> dict[str, float | int | None]:
        self._stop.set()
        self._thread.join(timeout)
        return summarize_container_stats(self._samples)
