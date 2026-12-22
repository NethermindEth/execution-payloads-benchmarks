---
name: expb
description: >-
  Benchmark Ethereum and XDC execution clients with this repository's `expb` CLI by replaying real
  historical blocks (Engine API payloads, or devp2p blocks on XDC) against a snapshot. Use this
  skill whenever the user wants to run, set up, repeat or analyze an expb benchmark: generate
  payloads or blocks, write a scenario config, align two clients' snapshot heads, execute
  scenarios locally or on a remote bench host, or compare clients' block processing time,
  MGas/s or resource usage — even if they only say "benchmark Nethermind against Geth",
  "how fast does client X process these blocks" or "replay these blocks".
---

# Benchmark execution clients with expb

expb replays real blocks against a client started from a snapshot, drives it with k6, and writes
per-run outputs (k6 summary and points, client logs, client-reported block timings, container
resource usage). Every comparison is only as good as its inputs: **the same blocks, from the same
starting head, under the same resources**. Most of the work below protects that.

The user's instructions take precedence over these defaults. If they name a config, host,
scenario or workflow, follow it.

## Step 1: Frame the benchmark

Pin down, asking only about what is genuinely unspecified and consequential:

- **Clients and images**: which clients (`nethermind`, `geth`, `besu`, `reth`, `erigon`,
  `ethrex`, `nimbusel`, `xdposchain`), and the exact image tags. Prefer pinned tags over `latest`
  so the run is reproducible.
- **Network**: `mainnet` (Engine API) or `xdc` (p2p, see `references/p2p-networks.md`).
- **Snapshots**: where each client's database is, and its head block. A benchmark mutates state,
  so the snapshot backend (`overlay`, `zfs`, `copy`) must give each run a fresh copy. Never point
  a scenario at a live node's only copy of its database without a backup.
- **Blocks**: range and count. More blocks give stabler numbers; check how heavy they are (gas
  per block, file size) before committing to a large range.
- **Where it runs**: locally or on a dedicated bench host (`references/remote-runs.md`).
- **Metrics export**: Prometheus remote-write for Grafana, or local files only. If unsaid, ask.
  With remote-write on, k6 does not write `k6-results.jsonl`, which the bundled comparison
  script reads.

## Step 2: Prepare the data

Read `references/data.md`. In short:

- Engine API networks: `expb generate-payloads` (needs an execution RPC **and** a Beacon API that
  both serve the range) → `payloads.jsonl` + `fcus.jsonl`.
- p2p networks: `expb generate-blocks` → a blocks file with exact block RLP. It works on
  rate-limited public RPCs with `--threads 1 --request-delay <s>`.
- The first payload/block must follow the snapshot head. If two clients' snapshots are at
  different heads, align them first (Engine API: `send-payloads`; p2p: `send-blocks`, see
  `references/p2p-networks.md`), or every client starts from a different state.

Generate once and reuse the same files for every client and repeat; copy them (with a checksum)
to each host rather than regenerating.

## Step 3: Write the scenario config

Read `references/configuration.md` before writing one; `example-expb.yaml` is the annotated
reference. Rules that bite:

- `warmup` blocks are fed but not measured; `amount` blocks are measured. Use the same values for
  every client being compared.
- Give each client the same `resources` (`cpu`, `mem`, optionally `cpuset`), or the comparison
  is about the box, not the client.
- `startup_wait` must cover the client opening the database and, for some clients, replaying
  blocks above their persisted state. Large snapshots can take many minutes.
- Generated configs for a specific run belong next to its outputs or in a scratch path, not in
  the repository.

## Step 4: Execute

```bash
uv run expb execute-scenario --scenario-name <name> --config-file <config> --per-payload-metrics
```

- **Always pass `--per-payload-metrics`.** Without it there is no per-block k6 timing and the
  gas-range comparison is impossible. Add `--per-payload-metrics-logs` to also print a table.
- Run clients one after another, not in parallel on the same host: they compete for CPU, disk
  and page cache. expb's lock enforces this by default.
- `--stable-cpu` (default on) pins frequency and stops noisy timers; it needs root. Runs that
  manage Docker, `tc` or CPU settings generally need `sudo`.
- Sanity-check with a short run (a few hundred blocks) before a long one: it catches a wrong
  snapshot head, a missing image or a too-short `startup_wait` in minutes.
- A run is valid only if every k6 check passed. Read `k6-summary.json` (`checks`,
  `http_req_failed`) and the end of the expb log before using the numbers.

## Step 5: Analyze

Read `references/analysis.md`. Deliver an `ANALYSIS.md` next to the outputs that states the run
context (images, snapshot head, block range, resources, host, dates) and compares clients:

```bash
python3 .claude/skills/expb/scripts/compare_runs.py \
  clientA=<outputs>/expb-executor-<scenario-a>-<ts> \
  clientB=<outputs>/expb-executor-<scenario-b>-<ts>
```

It compares the blocks measured in all runs, per gas range: k6 time, client-reported time,
MGas/s and container resource usage. Report per-range numbers, not just the overall mean: on
chains where most blocks are nearly empty, fixed per-block costs dominate the overall average and
hide how clients scale with load. Call out anomalies (outliers, failed checks, warmup effects)
and the limits of the data.

Finish by telling the user where the outputs and the analysis are, and summarize the headline
comparison in a few sentences.
