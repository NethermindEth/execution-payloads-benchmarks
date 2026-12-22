# Scenario configuration

`example-expb.yaml` in the repository root is the annotated reference for every key. This file
covers what matters when setting up a comparison.

## Shape

```yaml
pull_images: false        # true pulls every image first; locally built images (the p2p feeder) are used if not pullable
images:
  k6: grafana/k6:<tag>
  alloy: grafana/alloy:<tag>
  payload_server: python:3.12-slim
  p2p_feeder: expb-p2p-feeder:latest
paths:
  work: <scratch dir; overlays and copies live here, so it needs space>
  outputs: <where run directories are written>
resources:                # defaults for every scenario; a scenario can override
  cpu: 8
  mem: 32g
  # cpuset: "0-7"         # pin the client; infra_cpuset pins k6/feeder/alloy away from it
scenarios:
  <client>-<label>:
    client: nethermind
    network: mainnet       # or xdc
    image: <client image with a pinned tag>
    snapshot_source: <db path, or zfs snapshot name>
    snapshot_backend: overlay
    payloads: <payloads.jsonl, or the blocks file on p2p networks>
    fcus: <fcus.jsonl>     # Engine API networks only
    warmup: 50
    amount: 1000
    startup_wait: 900
    duration: 2h
    warmup_duration: 10m
```

## Keys that decide whether a comparison is fair

- **`image`**: pin a tag or digest. Record it in the analysis.
- **`snapshot_source`**: each client's own database format. Check every client's snapshot is at
  the head the payloads/blocks file starts from (see `data.md`).
- **`snapshot_backend`**: `overlay` (default, Linux, fastest to set up), `zfs` (needs a ZFS
  dataset; `snapshot_source` is the snapshot name), `copy` (portable, slow and needs a full
  copy's worth of disk). All three give each run a fresh copy; overlay writes go to `paths.work`.
- **`warmup` / `amount` / `skip`**: warmup blocks are fed but excluded from measurements. Keep
  them identical across clients. `skip` is Engine API only.
- **`resources`**: identical for every client. `cpuset` + `infra_cpuset` keep k6 and sidecars
  off the client's cores; `--stable-cpu` then offlines SMT siblings for cache isolation.
- **`startup_wait`**: seconds expb waits for the client's RPC. Set `startup_block` (or
  `startup_wait_for_head: true`) when the client must reach a head before feeding starts.
- **`duration` / `warmup_duration`**: k6 limits. A run that hits them is cut short, so the
  number of measured blocks differs from `amount`; size them generously.
- **`extra_flags` / `extra_env`**: client-specific tuning. Any flag applied to one client and not
  the other must be stated in the analysis.

## Multiple clients, multiple hosts

One config can hold every client's scenario (`execute-scenarios --filter <regex>` runs a
subset). When clients run on different hosts, keep one config per host that differs only in
paths and `snapshot_source`, and make sure the hosts have the same hardware.

## Exports

- No `export` section: k6 writes `k6-results.jsonl` (per-point data, used by
  `scripts/compare_runs.py`) and `k6-summary.json`.
- `export.prometheus_remote_write`: k6 metrics and client metrics (via Grafana Alloy) are sent to
  Prometheus for Grafana dashboards, and `k6-results.jsonl` is not written.
- `export.pyroscope`: continuous profiling where the client supports it.
