from unittest.mock import Mock, patch

import pytest

from expb.payloads.executor.executor import Executor
from expb.payloads.executor.perf import (
    fold_perf_script,
    fold_perf_script_with_timeline,
    summarize_folded,
    write_perf_timeline,
)

# Two samples sharing a prefix, one native leaf and one managed leaf, plus a sample
# with an unresolvable frame — the shape `perf script` emits for a containerized
# .NET process with a perf map.
PERF_SCRIPT = """\
nethermind 12345/12350 1234.567890:  10101010 cycles:
\tffffb1c2d300 __memmove_aarch64+0x40 (/usr/lib/aarch64-linux-gnu/libc.so.6)
\tffffb1c2d200 rocksdb::BlockBasedTable::Get+0x1a4 (/nethermind/librocksdb.so)
\tffffb1c2d100 Nethermind.Db.Rocks.DbOnTheRocks.Get+0x2c (/tmp/perf-1.map)
\tffffb1c2d000 Nethermind.Blockchain.BlockProcessor.Process+0x88 (/tmp/perf-1.map)

nethermind 12345/12350 1234.667890:  10101010 cycles:
\tffffb1c2d200 rocksdb::BlockBasedTable::Get+0x1a4 (/nethermind/librocksdb.so)
\tffffb1c2d100 Nethermind.Db.Rocks.DbOnTheRocks.Get+0x2c (/tmp/perf-1.map)
\tffffb1c2d000 Nethermind.Blockchain.BlockProcessor.Process+0x88 (/tmp/perf-1.map)

nethermind 12345/12351 1234.767890:  10101010 cycles:
\tffffb1c2d400 [unknown] ([unknown])
\tffffb1c2d000 Nethermind.Blockchain.BlockProcessor.Process+0x88 (/tmp/perf-1.map)

nethermind 12345/12350 1234.867890:  10101010 cycles:
\tffffb1c2d300 __memmove_aarch64+0x40 (/usr/lib/aarch64-linux-gnu/libc.so.6)
\tffffb1c2d200 rocksdb::BlockBasedTable::Get+0x1a4 (/nethermind/librocksdb.so)
\tffffb1c2d100 Nethermind.Db.Rocks.DbOnTheRocks.Get+0x2c (/tmp/perf-1.map)
\tffffb1c2d000 Nethermind.Blockchain.BlockProcessor.Process+0x88 (/tmp/perf-1.map)
"""


def test_finalize_perf_before_start_is_a_noop():
    executor = Executor(config=Mock(), logger=Mock())

    executor._finalize_perf(None)

    assert executor._perf_process is None
    assert executor._perf_dir is None
    assert executor._perf_host_pid is None


def test_finalize_perf_after_start_failure_is_a_noop(tmp_path):
    executor = Executor(config=Mock(outputs_dir=tmp_path), logger=Mock())

    with (
        patch.object(executor, "_client_host_pid", return_value=12345),
        patch(
            "expb.payloads.executor.executor.subprocess.Popen",
            side_effect=OSError("perf unavailable"),
        ),
        pytest.raises(OSError, match="perf unavailable"),
    ):
        executor._start_perf(Mock(), frequency=99)

    assert executor._perf_process is None
    assert executor._perf_dir == tmp_path / "perf"
    assert executor._perf_host_pid == 12345

    executor._finalize_perf(None)

    assert executor._perf_process is None
    assert executor._perf_dir is None
    assert executor._perf_host_pid is None


def test_fold_orders_frames_root_first_and_counts_duplicates():
    folded = fold_perf_script(PERF_SCRIPT)
    assert folded[0] == (
        "nethermind;Nethermind.Blockchain.BlockProcessor.Process;"
        "Nethermind.Db.Rocks.DbOnTheRocks.Get;rocksdb::BlockBasedTable::Get;"
        "__memmove_aarch64 2"
    )
    # Every sample is accounted for exactly once.
    assert sum(int(line.rsplit(" ", 1)[1]) for line in folded) == 4


def test_fold_keeps_native_and_managed_frames_in_one_stack():
    stack = fold_perf_script(PERF_SCRIPT)[0]
    assert "Nethermind.Db.Rocks.DbOnTheRocks.Get" in stack  # managed, from the perf map
    assert "rocksdb::BlockBasedTable::Get" in stack  # native, from the DSO
    assert "__memmove_aarch64" in stack  # libc


def test_unresolved_frames_are_labelled_not_dropped():
    folded = fold_perf_script(PERF_SCRIPT)
    assert any(line.endswith("[unknown] 1") for line in folded)


def test_comm_prefix_can_be_disabled():
    assert not fold_perf_script(PERF_SCRIPT, comm_prefix=False)[0].startswith("nethermind;")


def test_summary_reports_coverage():
    summary = summarize_folded(fold_perf_script(PERF_SCRIPT))
    assert summary["samples"] == 4
    assert summary["stacks"] == 3
    assert summary["unresolved_pct"] == 25.0  # one of four samples


def test_perf_timeline_is_disabled_by_default(tmp_path, monkeypatch):
    executor = Executor(config=Mock(outputs_dir=tmp_path), logger=Mock())
    process = Mock()
    process.poll.return_value = None

    with (
        patch.object(executor, "_client_host_pid", return_value=12345),
        patch(
            "expb.payloads.executor.executor.subprocess.Popen",
            return_value=process,
        ) as popen,
        patch("expb.payloads.executor.executor.time.sleep"),
    ):
        monkeypatch.delenv("EXPB_PERF_TIMELINE", raising=False)
        executor._start_perf(Mock(), frequency=99)

    command = popen.call_args.args[0]
    assert "--clockid" not in command
    assert executor._perf_timeline_anchor_ns is None


def test_perf_timeline_adds_monotonic_clock_only_when_enabled(tmp_path, monkeypatch):
    executor = Executor(config=Mock(outputs_dir=tmp_path), logger=Mock())
    process = Mock()
    process.poll.return_value = None

    with (
        patch.object(executor, "_client_host_pid", return_value=12345),
        patch(
            "expb.payloads.executor.executor.subprocess.Popen",
            return_value=process,
        ) as popen,
        patch("expb.payloads.executor.executor.time.sleep"),
        patch(
            "expb.payloads.executor.executor.time.time_ns",
            return_value=1_700_000_000_000_000_000,
        ),
        patch(
            "expb.payloads.executor.executor.time.monotonic_ns",
            return_value=700_000_000_000_000_000,
        ),
    ):
        monkeypatch.setenv("EXPB_PERF_TIMELINE", "1")
        executor._start_perf(Mock(), frequency=99)

    command = popen.call_args.args[0]
    assert command[-2:] == ["--clockid", "mono"]
    assert executor._perf_timeline_anchor_ns == 1_000_000_000_000_000_000


def test_finalize_perf_writes_timeline_after_regular_folded_artifact(tmp_path):
    executor = Executor(config=Mock(outputs_dir=tmp_path), logger=Mock())
    recorder = Mock()
    executor._perf_process = recorder
    executor._perf_dir = tmp_path
    executor._perf_host_pid = 12345
    executor._perf_timeline_anchor_ns = 0
    (tmp_path / "perf.data").write_bytes(b"perf")

    with patch(
        "expb.payloads.executor.executor.subprocess.run",
        return_value=Mock(returncode=0, stdout=PERF_SCRIPT, stderr=""),
    ):
        executor._finalize_perf(None)

    assert (tmp_path / "perf.folded").exists()
    assert (tmp_path / "perf-timeline.tsv").read_text().startswith(
        "unix_second\tcount\tfolded_stack\n"
    )


def test_finalize_perf_removes_stale_timeline_when_timestamp_is_unparseable(tmp_path):
    executor = Executor(config=Mock(outputs_dir=tmp_path), logger=Mock())
    recorder = Mock()
    executor._perf_process = recorder
    executor._perf_dir = tmp_path
    executor._perf_host_pid = 12345
    executor._perf_timeline_anchor_ns = 0
    (tmp_path / "perf.data").write_bytes(b"perf")
    stale = tmp_path / "perf-timeline.tsv"
    stale.write_text("stale\n")
    script = """\
not a perf header:
\t1 frame+0x1 (/tmp/app)
"""

    with patch(
        "expb.payloads.executor.executor.subprocess.run",
        return_value=Mock(returncode=0, stdout=script, stderr=""),
    ):
        executor._finalize_perf(None)

    assert (tmp_path / "perf.folded").exists()
    assert not stale.exists()
    assert any(
        call.args[0]
        == "perf timeline omitted because sample timestamps could not be parsed"
        for call in executor.log.warning.call_args_list
    )


def test_finalize_perf_keeps_regular_artifact_when_timeline_write_fails(tmp_path):
    executor = Executor(config=Mock(outputs_dir=tmp_path), logger=Mock())
    recorder = Mock()
    executor._perf_process = recorder
    executor._perf_dir = tmp_path
    executor._perf_host_pid = 12345
    executor._perf_timeline_anchor_ns = 0
    (tmp_path / "perf.data").write_bytes(b"perf")

    with (
        patch(
            "expb.payloads.executor.executor.subprocess.run",
            return_value=Mock(returncode=0, stdout=PERF_SCRIPT, stderr=""),
        ),
        patch(
            "expb.payloads.executor.executor.write_perf_timeline",
            side_effect=OSError("read-only filesystem"),
        ),
    ):
        executor._finalize_perf(None)

    assert (tmp_path / "perf.folded").exists()
    assert any(
        call.args[0] == "could not write perf timeline"
        for call in executor.log.warning.call_args_list
    )


def test_perf_timeline_parses_header_variants_and_second_boundaries():
    script = """\
worker process 123/456 [007] 1.999999999: cycles:
\t1 frame+0x1 (/tmp/app)

worker process 123/456 2.000000001: cycles:
\t1 frame+0x1 (/tmp/app)

worker process 123/456 [007] 2: cycles:
\t1 frame+0x1 (/tmp/app)
"""

    folded, timeline, missing = fold_perf_script_with_timeline(
        script, anchor_ns=999_999_999
    )

    assert missing == 0
    assert sum(int(line.rsplit(" ", 1)[1]) for line in folded) == 3
    assert timeline == [
        (2, 2, "worker;frame"),
        (3, 1, "worker;frame"),
    ]
    assert sum(row[1] for row in timeline) == sum(
        int(line.rsplit(" ", 1)[1]) for line in folded
    )


def test_perf_timeline_reports_unparseable_sample_without_inventing_timestamp():
    script = """\
not a perf header:
\t1 frame+0x1 (/tmp/app)

worker 123/456 1.5: cycles:
\t1 frame+0x1 (/tmp/app)
"""

    folded, timeline, missing = fold_perf_script_with_timeline(script, anchor_ns=0)

    assert sum(int(line.rsplit(" ", 1)[1]) for line in folded) == 2
    assert missing == 1
    assert timeline == [(1, 1, "worker;frame")]


def test_perf_timeline_handles_aligned_headers_without_blank_separators():
    script = """\
  .NET TP Worker 1234/5678 [003] 12345.6789:  999 cycles:
\t1 frame+0x1 (/tmp/app)
  .NET TP Worker 1234/5678 12346.6789:  999 cycles:
\t1 frame+0x1 (/tmp/app)
"""

    folded, timeline, missing = fold_perf_script_with_timeline(script, anchor_ns=0)

    assert missing == 0
    assert folded == [".NET;frame 2"]
    assert timeline == [
        (12345, 1, ".NET;frame"),
        (12346, 1, ".NET;frame"),
    ]


def test_perf_timeline_does_not_inherit_timestamp_after_blank_sample():
    script = """\
worker 123/456 1.5: cycles:
\t1 frame+0x1 (/tmp/app)

  malformed sample header
\t1 frame+0x1 (/tmp/app)
"""

    folded, timeline, missing = fold_perf_script_with_timeline(script, anchor_ns=0)

    assert sum(int(line.rsplit(" ", 1)[1]) for line in folded) == 2
    assert missing == 1
    assert timeline == [(1, 1, "worker;frame")]


def test_write_perf_timeline_quotes_delimiters(tmp_path):
    output = tmp_path / "perf-timeline.tsv"

    write_perf_timeline(output, [(1_700_000_000, 2, "nethermind;frame\twith-tab")])

    assert output.read_text() == (
        "unix_second\tcount\tfolded_stack\n"
        "1700000000\t2\t\"nethermind;frame\twith-tab\"\n"
    )
