from pathlib import Path
from unittest.mock import patch

import pytest

from expb.payloads.executor.services.snapshots.overlay import OverlaySnapshotService


@pytest.mark.parametrize("value,expected", [(None, True), ("1", True), ("0", False)])
def test_overlay_sync_policy_is_explicit_and_source_is_unchanged(
    tmp_path: Path, monkeypatch, value, expected
):
    source = tmp_path / "source"
    source.mkdir()
    (source / "data").write_bytes(b"source remains immutable")
    if value is None:
        monkeypatch.delenv("EXPB_OVERLAY_VOLATILE", raising=False)
    else:
        monkeypatch.setenv("EXPB_OVERLAY_VOLATILE", value)
    service = OverlaySnapshotService(
        tmp_path / "work", tmp_path / "upper", tmp_path / "merged"
    )
    with (
        patch("subprocess.run") as mount,
        patch(
            "subprocess.check_output",
            return_value="overlay rw,relatime,lowerdir=source,upperdir=upper\n",
        ) as findmnt,
    ):
        assert service.create_snapshot("owned", str(source)) == tmp_path / "merged"
    options = mount.call_args.args[0].split(" -o ")[1].split(" ")[0].split(",")
    assert ("volatile" in options) is expected
    assert findmnt.call_count == (0 if expected else 1)
    assert (source / "data").read_bytes() == b"source remains immutable"


@pytest.mark.parametrize("kernel", ["overlay rw,volatile", "ext4 rw", ""])
def test_nonvolatile_overlay_requires_actual_kernel_mount_proof(
    tmp_path: Path, monkeypatch, kernel
):
    monkeypatch.setenv("EXPB_OVERLAY_VOLATILE", "0")
    source = tmp_path / "source"
    source.mkdir()
    service = OverlaySnapshotService(
        tmp_path / "work", tmp_path / "upper", tmp_path / "merged"
    )
    with (
        patch("subprocess.run"),
        patch("subprocess.check_output", return_value=kernel),
        pytest.raises(RuntimeError),
    ):
        service.create_snapshot("owned", str(source))


def test_invalid_overlay_policy_fails_before_mount(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("EXPB_OVERLAY_VOLATILE", "false")
    source = tmp_path / "source"
    source.mkdir()
    service = OverlaySnapshotService(
        tmp_path / "work", tmp_path / "upper", tmp_path / "merged"
    )
    with patch("subprocess.run") as mount, pytest.raises(ValueError):
        service.create_snapshot("owned", str(source))
    mount.assert_not_called()
