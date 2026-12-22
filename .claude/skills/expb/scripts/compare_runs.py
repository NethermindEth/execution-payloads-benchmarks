#!/usr/bin/env python3
"""Compare expb runs per gas range: python3 compare_runs.py <label>=<output-dir> [...] [--edges ...]

Reads each run's k6-results.jsonl (needs --per-payload-metrics and no Prometheus remote-write
export), plus client-block-metrics.jsonl and container-stats-summary.json when present.
Only blocks measured in every run are compared, so the ranges hold the same blocks for all runs.
"""

import argparse
import json
import statistics
from pathlib import Path

DEFAULT_EDGES_MGAS = [1, 5, 10, 20, 50]


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(fraction * len(ordered)))]


def load_k6(output_dir: Path) -> dict[int, tuple[float, int]]:
    """Block id -> (k6 request ms, gas used), from the expb_slowest_payloads points."""
    blocks: dict[int, tuple[float, int]] = {}
    with (output_dir / "k6-results.jsonl").open() as results:
        for line in results:
            if '"expb_slowest_payloads"' not in line or '"Point"' not in line:
                continue
            data = json.loads(line)["data"]
            tags = data.get("tags", {})
            if "jrpc_id" in tags and "gas_used" in tags:
                blocks[int(tags["jrpc_id"])] = (float(data["value"]), int(tags["gas_used"]))
    return blocks


def load_client_metrics(output_dir: Path) -> dict[int, float]:
    path = output_dir / "client-block-metrics.jsonl"
    if not path.exists():
        return {}
    metrics = {}
    for line in path.read_text().splitlines():
        record = json.loads(line)
        if not record.get("warmup"):
            metrics[record["number"]] = record["processing_ms"]
    return metrics


def ranges(edges_mgas: list[float]) -> list[tuple[str, float, float]]:
    bounds = [0.0] + [e * 1e6 for e in edges_mgas] + [float("inf")]
    named = [("0 gas", 0.0, 0.0)]
    for low, high in zip(bounds, bounds[1:]):
        low_label = f"{low / 1e6:g}M" if low else "0"
        name = f"≥{low / 1e6:g}M" if high == float("inf") else f"{low_label}–{high / 1e6:g}M"
        named.append((name, max(low, 1.0), high))
    return named


def in_range(gas: int, low: float, high: float) -> bool:
    return gas == 0 if high == 0 else low <= gas < high


def summarize(times: list[float], gas: int) -> list[str]:
    return [
        f"{statistics.mean(times):.1f} / {percentile(times, 0.5):.1f} / {percentile(times, 0.99):.1f}",
        f"{gas / 1e3 / sum(times):,.0f}" if gas else "–",
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("runs", nargs="+", help="label=output-dir")
    parser.add_argument(
        "--edges", default=",".join(map(str, DEFAULT_EDGES_MGAS)),
        help="Gas range edges in MGas (default: %(default)s)",
    )
    args = parser.parse_args()

    runs = {}
    for spec in args.runs:
        label, _, directory = spec.partition("=")
        output_dir = Path(directory)
        runs[label] = (load_k6(output_dir), load_client_metrics(output_dir), output_dir)
        if not runs[label][0]:
            parser.error(f"{output_dir}: no expb_slowest_payloads points in k6-results.jsonl")

    common = set.intersection(*(set(k6) for k6, _, _ in runs.values()))
    reference = next(iter(runs.values()))[0]
    for label, (k6, _, _) in runs.items():
        mismatched = [b for b in common if k6[b][1] != reference[b][1]]
        if mismatched:
            parser.error(f"{label}: gas differs from the first run for {len(mismatched)} blocks")
    with_client = all(client for _, client, _ in runs.values())
    print(f"{len(common)} blocks measured in every run\n")

    columns = ["Range", "Blocks", "Avg MGas"]
    for label in runs:
        columns += [f"{label} k6 mean / p50 / p99 ms", f"{label} k6 MGas/s"]
        if with_client:
            columns += [f"{label} client mean / p50 / p99 ms", f"{label} client MGas/s"]
    print("| " + " | ".join(columns) + " |")
    print("|" + "---|" * len(columns))
    for name, low, high in ranges([float(e) for e in args.edges.split(",")]):
        blocks = [b for b in common if in_range(reference[b][1], low, high)]
        if not blocks:
            continue
        gas = sum(reference[b][1] for b in blocks)
        cells = [name, str(len(blocks)), f"{gas / len(blocks) / 1e6:.2f}"]
        for k6, client, _ in runs.values():
            cells += summarize([k6[b][0] for b in blocks], gas)
            if with_client:
                measured = [client[b] for b in blocks if b in client]
                cells += summarize(measured, gas) if len(measured) == len(blocks) else ["n/a"] * 2
        print("| " + " | ".join(cells) + " |")

    stats = {
        label: json.loads((d / "container-stats-summary.json").read_text())
        for label, (_, _, d) in runs.items()
        if (d / "container-stats-summary.json").exists()
    }
    if stats:
        print("\n| Run | Duration s | CPU cores mean / max | Mem GB mean / max | Disk read GB | Disk write GB |")
        print("|---|---|---|---|---|---|")
        for label, s in stats.items():
            def gb(value):
                return f"{value / 1e9:.2f}" if value is not None else "n/a"

            def num(value):
                return f"{value:.2f}" if value is not None else "n/a"

            print(
                f"| {label} | {s['duration_s']:.0f} | {num(s['cpu_cores_mean'])} / "
                f"{num(s['cpu_cores_max'])} | {gb(s['mem_bytes_mean'])} / {gb(s['mem_bytes_max'])} | "
                f"{gb(s['disk_read_bytes'])} | {gb(s['disk_write_bytes'])} |"
            )


if __name__ == "__main__":
    main()
