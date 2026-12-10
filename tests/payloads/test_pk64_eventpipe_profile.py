import pytest

from expb.payloads.executor.executor import Executor


def test_default_eventpipe_profiles_remain_unchanged(monkeypatch):
    monkeypatch.delenv("EXPB_DOTNET_TRACE_PROFILE", raising=False)
    assert Executor._dotnet_trace_capture_args(False) == ["--profile", "cpu-sampling"]
    assert Executor._dotnet_trace_capture_args(True) == [
        "--clrevents",
        "gc+contention+threading+exception",
        "--clreventlevel",
        "informational",
    ]


@pytest.mark.parametrize("profile", ["gc-verbose", "gc-collect", "cpu-sampling"])
def test_standalone_profile_is_explicit_and_does_not_start_second_profiler(
    monkeypatch, profile
):
    monkeypatch.setenv("EXPB_DOTNET_TRACE_PROFILE", profile)
    expected = ["--profile", profile]
    if profile.startswith("gc-"):
        expected += ["--providers", "System.Runtime:0:4:EventCounterIntervalSec=1"]
    assert Executor._dotnet_trace_capture_args(False) == expected
    with pytest.raises(ValueError):
        Executor._dotnet_trace_capture_args(True)


def test_arbitrary_profile_is_refused(monkeypatch):
    monkeypatch.setenv("EXPB_DOTNET_TRACE_PROFILE", "unknown --argument")
    with pytest.raises(ValueError):
        Executor._dotnet_trace_capture_args(False)
