"""Helpers for the host-side `perf` sidecar.

`perf script` output is verbose and per-sample; folded stacks are one line per
unique stack with a sample count, which is what the reporting tooling consumes and
what stays readable when a profile covers millions of samples.
"""

import csv
import re
from collections.abc import Iterator
from pathlib import Path

# "	ffffb1c2d3e4 Namespace.Type.Method+0x2c (/tmp/perf-1.map)" — perf indents frame
# lines, leaf first. The address and the originating DSO are noise for folding.
_FRAME = re.compile(r"^\s+\S+\s+(?P<symbol>.*?)(?:\+0x[0-9a-fA-F]+)?\s+\((?P<dso>[^)]*)\)\s*$")

# Frames perf could not attribute at all. Keeping them collapses unrelated stacks
# together, so they are labelled with their DSO where one is known.
_UNKNOWN = "[unknown]"

# A perf sample header is commonly either
# ``comm pid/tid [cpu] timestamp: event:`` or the same without the CPU field.
# Matching from the PID/TID field keeps command names containing spaces intact.
_SAMPLE_HEADER = re.compile(
    r"^\s*(?P<comm>.+?)\s+"
    r"(?P<pid>\d+(?:/\d+)?)"
    r"(?:\s+\[(?P<cpu>\d+)\])?\s+"
    r"(?P<timestamp>\d+(?:\.\d+)?):(?:\s|$)"
)


def _frame_label(symbol: str, dso: str) -> str:
    if symbol and symbol != _UNKNOWN:
        return symbol
    if not dso or dso in ("[unknown]", ""):
        return _UNKNOWN
    return f"{_UNKNOWN} ({dso.rsplit('/', 1)[-1]})"


def _timestamp_ns(timestamp: str) -> int:
    seconds, _, fraction = timestamp.partition(".")
    # Perf prints decimal seconds. Integer arithmetic avoids float rounding at
    # the Unix-second bucket boundary and supports any decimal precision.
    fraction = (fraction + "000000000")[:9]
    return int(seconds) * 1_000_000_000 + int(fraction)


def _parse_sample_header(line: str) -> tuple[str, int | None]:
    """Return the existing comm prefix and a sample timestamp, if parseable."""
    match = _SAMPLE_HEADER.match(line)
    timestamp_ns = (
        _timestamp_ns(match.group("timestamp")) if match is not None else None
    )
    return line.split()[0] if line.split() else "", timestamp_ns


def _iter_perf_samples(
    text: str,
    parse_timestamps: bool = False,
) -> Iterator[tuple[str, int | None, list[str]]]:
    """Yield the command, timestamp and frames for each folded perf sample."""
    comm = ""
    timestamp_ns: int | None = None
    frames: list[str] = []

    def flush() -> tuple[str, int | None, list[str]] | None:
        nonlocal frames
        if not frames:
            return None
        sample = comm, timestamp_ns, frames
        frames = []
        return sample

    for line in text.splitlines():
        if not line.strip():
            sample = flush()
            if sample is not None:
                yield sample
            if parse_timestamps:
                comm = ""
                timestamp_ns = None
            continue
        if parse_timestamps and _SAMPLE_HEADER.match(line) is not None:
            sample = flush()
            if sample is not None:
                yield sample
            comm, timestamp_ns = _parse_sample_header(line)
            continue
        match = _FRAME.match(line)
        if match is not None:
            frames.append(_frame_label(match.group("symbol").strip(), match.group("dso")))
            continue
        if line[0].isspace():
            # An indented line perf formatted differently; do not silently drop it.
            frames.append(_UNKNOWN)
            continue
        sample = flush()
        if sample is not None:
            yield sample
        if parse_timestamps:
            comm, timestamp_ns = _parse_sample_header(line)
        else:
            comm = line.split()[0] if line.split() else ""
            timestamp_ns = None

    sample = flush()
    if sample is not None:
        yield sample


def fold_perf_script(text: str, comm_prefix: bool = True) -> list[str]:
    """Fold `perf script` output into "frame;frame;... count" lines.

    Args:
        text: raw `perf script` output.
        comm_prefix: prefix each stack with the sampled command, matching the
            convention of stackcollapse-perf so flame graphs group by process.

    Returns:
        Folded lines sorted by descending sample count, then by stack for stability.
    """
    counts = _fold_counts(_iter_perf_samples(text), comm_prefix=comm_prefix)
    return _format_folded(counts)


def _fold_counts(
    samples: Iterator[tuple[str, int | None, list[str]]],
    *,
    comm_prefix: bool = True,
) -> dict[str, int]:
    counts: dict[str, int] = {}
    for comm, _, frames in samples:
        folded_stack = _folded_stack(comm, frames, comm_prefix)
        counts[folded_stack] = counts.get(folded_stack, 0) + 1
    return counts


def _folded_stack(comm: str, frames: list[str], comm_prefix: bool = True) -> str:
    stack = list(reversed(frames))
    if comm_prefix and comm:
        stack.insert(0, comm)
    return ";".join(stack)


def _format_folded(counts: dict[str, int]) -> list[str]:
    return [
        f"{stack} {count}"
        for stack, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]


def fold_perf_script_with_timeline(
    text: str, anchor_ns: int
) -> tuple[list[str], list[tuple[int, int, str]], int]:
    """Fold samples and bin their stacks by UTC Unix second.

    ``anchor_ns`` converts the monotonic timestamps emitted by ``perf`` when
    recording with ``--clockid mono`` to Unix nanoseconds. The third return value
    is the number of samples whose timestamp could not be parsed; callers should
    refuse the optional timeline artifact when it is non-zero rather than invent
    a timestamp.
    """
    counts: dict[str, int] = {}
    bins: dict[tuple[int, str], int] = {}
    missing_timestamps = 0
    for comm, timestamp_ns, frames in _iter_perf_samples(text, parse_timestamps=True):
        folded_stack = _folded_stack(comm, frames)
        counts[folded_stack] = counts.get(folded_stack, 0) + 1
        if timestamp_ns is None:
            missing_timestamps += 1
            continue
        unix_second = (anchor_ns + timestamp_ns) // 1_000_000_000
        key = unix_second, folded_stack
        bins[key] = bins.get(key, 0) + 1

    folded = _format_folded(counts)
    timeline = [
        (unix_second, count, stack)
        for (unix_second, stack), count in sorted(bins.items())
    ]
    return folded, timeline, missing_timestamps


def write_perf_timeline(path: Path, rows: list[tuple[int, int, str]]) -> None:
    """Write timestamped folded stacks as a quoted, tab-delimited artifact."""
    with path.open("w", encoding="utf-8", newline="") as output:
        writer = csv.writer(
            output,
            delimiter="\t",
            lineterminator="\n",
            quoting=csv.QUOTE_MINIMAL,
        )
        writer.writerow(("unix_second", "count", "folded_stack"))
        writer.writerows(rows)


def summarize_folded(folded: list[str]) -> dict[str, object]:
    """Sample totals and symbolization coverage, for logging after a capture.

    A profile that recorded fine but symbolized badly looks identical to a good one
    until someone opens it, so the unresolved share is worth reporting up front.
    """
    total = 0
    unresolved = 0
    leaves: dict[str, int] = {}
    for line in folded:
        stack, _, count_text = line.rpartition(" ")
        try:
            count = int(count_text)
        except ValueError:
            continue
        total += count
        leaf = stack.rsplit(";", 1)[-1]
        leaves[leaf] = leaves.get(leaf, 0) + count
        if leaf.startswith(_UNKNOWN):
            unresolved += count
    top = sorted(leaves.items(), key=lambda kv: -kv[1])[:5]
    return {
        "stacks": len(folded),
        "samples": total,
        "unresolved_pct": round(unresolved * 100 / total, 2) if total else 0.0,
        "top_leaves": [f"{name}={count}" for name, count in top],
    }
