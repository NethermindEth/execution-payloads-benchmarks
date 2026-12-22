# Running on a remote bench host

Benchmarks belong on a dedicated host with local disks and nothing else running. Your laptop
is fine for a smoke test, not for numbers.

## Access

Use whatever access the host provides (plain SSH, a cloud CLI's SSH or tunnel, a bastion). Ask
the user if it is not clear; do not guess hostnames or credentials, and do not log in to
accounts or switch cloud projects yourself. If several commands go through a long wrapper
command, put it in a small script in your scratch directory rather than a shell variable (zsh
does not word-split variables).

## Checklist

1. **Free disk space** where `paths.work` lives: an overlay or copy grows with every block the
   client writes. Old Docker images can fill the root filesystem; check `df -h` and
   `docker system df` before a long run.
2. **Code**: the host needs the same expb revision as the analysis. Copy a `git archive` of the
   commit (or check it out) and note the commit in the analysis. Run with `uv run expb`.
3. **Images**: pull client images first, and build `expb-p2p-feeder:latest` for p2p networks.
4. **Data**: copy the payloads/blocks file and compare its checksum with the original.
5. **Snapshots**: confirm `snapshot_source` exists, is at the expected head and is not used by a
   running node. Stop any node using that database first, and keep a backup.
6. **Privileges**: expb manages Docker, CPU frequency and timers, so remote runs usually need
   `sudo`.

## Launching

A long run must survive the SSH session ending. Detach it fully and record the exit code:

```bash
sudo bash -c 'cd <expb checkout> && setsid nohup bash -c "uv run expb execute-scenario \
  --scenario-name <name> --config-file <config> --per-payload-metrics \
  > /root/run-<tag>.log 2>&1; echo \$? > /root/run-<tag>.exit" > /dev/null 2>&1 < /dev/null &'
```

Without `setsid` and the stdin/stdout redirects, the SSH command can hang until the run ends.
Poll the `.exit` file and the log tail instead of keeping a session open.

## Collecting results

- The run directory is `<paths.outputs>/expb-executor-<scenario>-<timestamp>/`.
  `k6-results.jsonl` can be large; to compare on another machine, copy
  `k6-summary.json`, `client-block-metrics.jsonl`, `container-stats*.json*` and only the
  `expb_slowest_payloads` lines of `k6-results.jsonl`
  (`grep '"expb_slowest_payloads"' k6-results.jsonl > slowest.jsonl`, renamed back to
  `k6-results.jsonl` next to the others).
- Host metrics: if the host ships node-exporter (or similar) metrics to a Prometheus, query it
  for the run window. Ask the user which Prometheus and which instance label apply.

## Afterwards

Leave the host as you found it: no expb containers or networks left behind (`docker ps -a
--filter label=expb`), the live database restored if a run or an alignment changed it, and any
node you stopped started again if the user wants it running.
