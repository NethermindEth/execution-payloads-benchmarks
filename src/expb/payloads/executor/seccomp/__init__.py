import json
import os
from pathlib import Path

# Docker's default profile (github.com/moby/profiles, seccomp/default.json) blocks the
# io_uring syscalls, so a client that reads with io_uring silently falls back to
# synchronous I/O inside the container.
IO_URING_SYSCALLS = ["io_uring_enter", "io_uring_register", "io_uring_setup"]

_DOCKER_DEFAULT_PROFILE = Path(__file__).with_name("docker-default.json")


def io_uring_profile() -> dict:
    """Docker's default seccomp profile with the io_uring syscalls allowed."""
    profile = json.loads(_DOCKER_DEFAULT_PROFILE.read_text())
    profile["syscalls"].append(
        {"names": IO_URING_SYSCALLS, "action": "SCMP_ACT_ALLOW"}
    )
    return profile


def client_security_opt(scenario_security_opt: list[str]) -> list[str]:
    """
    Security options of the execution client container.

    EXPB_CLIENT_IO_URING=1 adds a seccomp profile that is Docker's default plus
    the io_uring syscalls. The Docker API takes the profile JSON itself after
    "seccomp=", not a file path.
    """
    security_opt = list(scenario_security_opt)
    if os.environ.get("EXPB_CLIENT_IO_URING", "0") != "1":
        return security_opt
    if any(opt.startswith("seccomp") for opt in security_opt):
        raise ValueError(
            "EXPB_CLIENT_IO_URING=1 conflicts with the scenario's own seccomp security_opt"
        )
    security_opt.append(
        "seccomp=" + json.dumps(io_uring_profile(), separators=(",", ":"))
    )
    return security_opt
