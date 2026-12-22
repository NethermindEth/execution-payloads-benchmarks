import json
from pathlib import Path
from unittest.mock import Mock, patch

from expb.payloads.executor.container_stats import (
    ContainerStatsSampler,
    parse_docker_stats,
    summarize_container_stats,
)
from expb.payloads.executor.executor import Executor


def _stats(cpu_total: int, system: int, disk_read: int, disk_write: int, rx: int) -> dict:
    return {
        "cpu_stats": {
            "cpu_usage": {"total_usage": cpu_total},
            "system_cpu_usage": system,
            "online_cpus": 16,
        },
        "precpu_stats": {
            "cpu_usage": {"total_usage": cpu_total - 2_000_000_000},
            "system_cpu_usage": system - 16_000_000_000,
        },
        "memory_stats": {
            "usage": 9_000_000_000,
            "stats": {"inactive_file": 1_000_000_000, "file": 3_000_000_000},
        },
        "blkio_stats": {
            "io_service_bytes_recursive": [
                {"major": 8, "minor": 0, "op": "read", "value": disk_read},
                {"major": 8, "minor": 0, "op": "write", "value": disk_write},
            ]
        },
        "networks": {"eth0": {"rx_bytes": rx, "tx_bytes": 10}},
    }


def test_parses_cgroup_v2_stats():
    sample = parse_docker_stats(_stats(10_000_000_000, 100_000_000_000, 5, 7, 11), 1.0)

    assert sample.cpu_cores == 2.0
    assert sample.mem_bytes == 8_000_000_000
    assert sample.mem_cache_bytes == 3_000_000_000
    assert (sample.disk_read_bytes, sample.disk_write_bytes) == (5, 7)
    assert (sample.net_rx_bytes, sample.net_tx_bytes) == (11, 10)


def test_parses_cgroup_v1_stats_and_missing_fields():
    stats = {
        "cpu_stats": {"cpu_usage": {"total_usage": 0, "percpu_usage": [0, 0]}},
        "precpu_stats": {},
        "memory_stats": {"usage": 500, "stats": {"total_inactive_file": 100, "cache": 300}},
        "blkio_stats": {
            "io_service_bytes_recursive": [
                {"op": "Read", "value": 4},
                {"op": "Write", "value": 6},
                {"op": "Total", "value": 10},
            ]
        },
    }

    sample = parse_docker_stats(stats, 1.0)

    assert sample.cpu_cores is None
    assert (sample.mem_bytes, sample.mem_cache_bytes) == (400, 300)
    assert (sample.disk_read_bytes, sample.disk_write_bytes) == (4, 6)
    assert sample.net_rx_bytes is None


def test_counts_disk_bytes_as_zero_before_the_first_io():
    sample = parse_docker_stats({"blkio_stats": {"io_service_bytes_recursive": None}}, 1.0)

    assert (sample.disk_read_bytes, sample.disk_write_bytes) == (0, 0)
    assert parse_docker_stats({}, 1.0).disk_read_bytes is None


def test_summary_takes_totals_from_cumulative_counters():
    samples = [
        parse_docker_stats(_stats(10_000_000_000, 100_000_000_000, 100, 50, 0), 10.0),
        parse_docker_stats(_stats(10_000_000_000, 100_000_000_000, 400, 250, 30), 12.5),
    ]

    summary = summarize_container_stats(samples)

    assert summary["samples"] == 2
    assert summary["duration_s"] == 2.5
    assert summary["cpu_cores_mean"] == 2.0
    assert summary["disk_read_bytes"] == 300
    assert summary["disk_write_bytes"] == 200
    assert summary["net_rx_bytes"] == 30
    assert summarize_container_stats([])["cpu_cores_mean"] is None


def test_sampler_writes_one_line_per_stats_document(tmp_path: Path):
    container = Mock()
    container.stats.return_value = iter(
        [_stats(10_000_000_000, 100_000_000_000, i, i, i) for i in range(3)]
    )
    output_file = tmp_path / "container-stats.jsonl"

    sampler = ContainerStatsSampler(container, output_file)
    sampler.start()
    sampler._thread.join(5)
    summary = sampler.stop()

    lines = [json.loads(line) for line in output_file.read_text().splitlines()]
    assert [line["disk_read_bytes"] for line in lines] == [0, 1, 2]
    assert summary["samples"] == 3
    container.stats.assert_called_once_with(stream=True, decode=True)


def test_cleanup_stops_stats_sampling_before_the_client_shuts_down(tmp_path: Path):
    config = Mock(executor_name="scenario", outputs_dir=tmp_path, docker_client=Mock())
    config.get_execution_client_container_name.return_value = "nethermind"
    executor = Executor(config=config, logger=Mock())
    lifecycle: list[str] = []
    sampler = Mock()
    sampler.stop.side_effect = lambda: lifecycle.append("stats") or {"samples": 0}
    executor._container_stats = sampler

    def teardown(name: str, **kwargs):
        lifecycle.append(name)
        return []

    with (
        patch.object(executor, "stop_extra_commands"),
        patch.object(executor, "_teardown_container", side_effect=teardown),
        patch.object(executor, "_finalize_perf"),
        patch.object(executor, "_stop_dotnet_trace_collector"),
        patch.object(executor, "_save_client_block_metrics"),
        patch.object(executor, "remove_directories"),
    ):
        executor.cleanup_scenario()

    assert lifecycle.index("stats") < lifecycle.index("nethermind")
    assert json.loads((tmp_path / "container-stats-summary.json").read_text()) == {
        "samples": 0
    }
