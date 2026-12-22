"""Per-block processing times parsed from execution client logs.

On p2p networks the benchmark driver only sees when a block became head; these log lines are the
clients' own measurement of each block.
"""

import json
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from expb.clients import Client

_NETHERMIND_SLOW_BLOCK_MARKER = '"msg":"Slow block"'
# Nethermind's console colours numbers and hashes even inside JSON, with or without a TTY.
_ANSI_ESCAPE_PATTERN = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_XDPOSCHAIN_SEGMENT_PATTERN = re.compile(r"Imported new chain segment\s+(?P<fields>.*)$")
_LOGFMT_FIELD_PATTERN = re.compile(r'(?P<key>[A-Za-z_]+)=(?P<value>"(?:[^"\\]|\\.)*"|\S+)')
_GO_DURATION_PART_PATTERN = re.compile(r"(?P<value>\d+(?:\.\d+)?)(?P<unit>ns|us|µs|μs|ms|s|m|h)")
_GO_DURATION_UNITS_MS = {
    "ns": 1e-6,
    "us": 1e-3,
    "µs": 1e-3,
    "μs": 1e-3,
    "ms": 1.0,
    "s": 1e3,
    "m": 60e3,
    "h": 3600e3,
}


@dataclass
class ClientBlockMetric:
    number: int
    processing_ms: float
    gas_used: int | None = None
    tx_count: int | None = None
    source: str = ""
    timing: dict[str, float] = field(default_factory=dict)


def parse_go_duration_ms(value: str) -> float | None:
    """Parse a Go time.Duration string such as ``1.234ms``, ``850µs`` or ``1m2.5s``."""
    position = 0
    total = 0.0
    for match in _GO_DURATION_PART_PATTERN.finditer(value):
        if match.start() != position:
            return None
        total += float(match.group("value")) * _GO_DURATION_UNITS_MS[match.group("unit")]
        position = match.end()
    if position == 0 or position != len(value):
        return None
    return total


def parse_nethermind_slow_block(line: str) -> ClientBlockMetric | None:
    """Parse Nethermind's ``SlowBlocks`` JSON line (Blocks.SlowBlockThresholdMs=0 logs every block)."""
    marker = line.find(_NETHERMIND_SLOW_BLOCK_MARKER)
    if marker < 0:
        return None
    start = line.rfind("{", 0, marker)
    if start < 0:
        return None
    try:
        record, _ = json.JSONDecoder().raw_decode(line, start)
        block = record["block"]
        timing = {
            key: float(value)
            for key, value in record.get("timing", {}).items()
            if isinstance(value, int | float)
        }
        processing_ms = timing.get("total_ms", timing.get("execution_ms"))
        if processing_ms is None:
            return None
        return ClientBlockMetric(
            number=int(block["number"]),
            processing_ms=processing_ms,
            gas_used=int(block["gas_used"]),
            tx_count=int(block["tx_count"]),
            source="nethermind:slow_block.timing.total_ms",
            timing=timing,
        )
    except (ValueError, KeyError, TypeError):
        return None


def parse_xdposchain_chain_segment(line: str) -> ClientBlockMetric | None:
    """Parse XDPoSChain's ``Imported new chain segment`` line for a single imported block.

    Blocks pushed over p2p are inserted one at a time, so each import logs one segment whose
    ``elapsed`` covers that block's processing, validation and write.
    """
    match = _XDPOSCHAIN_SEGMENT_PATTERN.search(line.rstrip())
    if match is None:
        return None
    fields = {
        field_match.group("key"): field_match.group("value").strip('"')
        for field_match in _LOGFMT_FIELD_PATTERN.finditer(match.group("fields"))
    }
    try:
        if int(fields.get("blocks", "0").replace(",", "")) != 1:
            return None
        processing_ms = parse_go_duration_ms(fields["elapsed"])
        if processing_ms is None:
            return None
        mgas = float(fields["mgas"]) if "mgas" in fields else None
        return ClientBlockMetric(
            number=int(fields["number"].replace(",", "")),
            processing_ms=processing_ms,
            gas_used=round(mgas * 1_000_000) if mgas is not None else None,
            tx_count=int(fields["txs"].replace(",", "")) if "txs" in fields else None,
            source="xdposchain:imported_chain_segment.elapsed",
        )
    except (ValueError, KeyError):
        return None


_PARSERS: dict[Client, Callable[[str], ClientBlockMetric | None]] = {
    Client.NETHERMIND: parse_nethermind_slow_block,
    Client.XDPOSCHAIN: parse_xdposchain_chain_segment,
}


class ClientBlockMetricsCollector:
    """Accumulates per-block metrics from a client's log lines, keeping the last report of each block."""

    def __init__(self, client: Client):
        self._parser = _PARSERS.get(client)
        self._metrics: dict[int, ClientBlockMetric] = {}

    @property
    def supported(self) -> bool:
        return self._parser is not None

    def add_line(self, line: str) -> None:
        if self._parser is None:
            return
        if "\x1b" in line:
            line = _ANSI_ESCAPE_PATTERN.sub("", line)
        metric = self._parser(line)
        if metric is not None:
            self._metrics[metric.number] = metric

    def metrics(self, first_block: int | None = None) -> list[ClientBlockMetric]:
        return [
            metric
            for number, metric in sorted(self._metrics.items())
            if first_block is None or number >= first_block
        ]


def write_client_block_metrics(
    metrics: list[ClientBlockMetric],
    output_file: Path,
    first_measured_block: int | None = None,
) -> None:
    with output_file.open("w", encoding="utf-8") as f:
        for metric in metrics:
            record = asdict(metric)
            record["warmup"] = (
                first_measured_block is not None and metric.number < first_measured_block
            )
            f.write(json.dumps(record) + "\n")
