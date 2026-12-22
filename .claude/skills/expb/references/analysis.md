# Analyzing runs

## What each output holds

| File | Content |
|---|---|
| `k6-summary.json` | Totals: `checks` and `http_req_failed` (validity), request duration trend, iterations. |
| `k6-results.jsonl` | Every k6 point. With `--per-payload-metrics`, `expb_slowest_payloads` points carry the per-block request time tagged with `jrpc_id` (the block) and `gas_used`. Not written when Prometheus remote-write is on. |
| `client-block-metrics.jsonl` | p2p networks: the client's own per-block time from its logs, exact gas and tx count, a `warmup` flag. |
| `container-stats.jsonl` | The execution client container, about once a second: CPU cores, memory without page cache, page cache, cumulative disk and network bytes. |
| `container-stats-summary.json` | Mean/max CPU and memory, total disk and network bytes for the run. |
| `<client>.log`, `k6.log`, `p2p-feeder.log` | Raw logs; check them for errors, restarts and warnings. |

## Validity first

Before any number: every k6 check passed, `http_req_failed` is 0, the measured block count
equals `amount` (or what was left in the file), and both clients measured the same blocks with
the same gas. `scripts/compare_runs.py` refuses runs whose gas differs per block.

## Comparing clients

```bash
python3 .claude/skills/expb/scripts/compare_runs.py a=<run dir> b=<run dir> [--edges 1,5,10,20,50]
```

- Per gas range: block count, average gas, k6 mean / p50 / p99 ms and MGas/s, and the
  client-reported equivalents when every run has `client-block-metrics.jsonl`.
- MGas/s per range is total gas over total time for that range. It is meaningless for 0-gas
  blocks, which only show per-block overhead.
- Pick edges from the gas distribution: the defaults suit blocks of a few to tens of MGas. With
  many near-empty blocks, keep the 0-gas and <1M ranges separate; they are dominated by fixed
  per-block cost.
- Ranges with few blocks (tens or fewer) are indications, not results. Say so.
- Look at outliers separately (top 10 slowest blocks per client, and whether they are the same
  blocks): one slow block can move a mean.

## Resource usage

- `container-stats-summary.json` covers the client container only, from start to cleanup, so it
  includes startup. For the measured window only, filter `container-stats.jsonl` by timestamp
  against the first and last measured k6 points.
- Per-block cost beats rates: divide disk bytes and CPU-seconds by the number of blocks, since
  one client may take five times longer and show lower rates for more total work.
- Host metrics (node-exporter through Prometheus) add the whole host's view but include k6, the
  feeder and anything else on the host, at the scrape interval (often 15 s, too coarse for runs
  of a few minutes). State the source and the resolution.

## Writing ANALYSIS.md

Include, in this order:

1. Headline: which client is faster, by how much, on which block sizes, in two or three
   sentences.
2. Run context: client images, network, snapshot head, block range and count, warmup, resources,
   host hardware, expb commit, dates.
3. Per-range table and the resource table from `compare_runs.py`.
4. Anomalies and caveats: outliers, gap/special blocks, differing measurement scopes (k6 vs
   client-reported), host-level vs container-level metrics.
