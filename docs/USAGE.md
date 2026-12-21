# Execution Payloads Benchmark

**Usage**:

```console
expb [OPTIONS] COMMAND [ARGS]...
```

**Options**:

* `--install-completion`: Install completion for the current shell.
* `--show-completion`: Show completion for the current shell, to copy it or customize the installation.
* `--help`: Show this message and exit.

**Commands**:

* `generate-payloads`: Generate execution payloads requests for a given block range.
* `execute-scenario`: Execute payloads for a given execution client using Grafana K6.
* `execute-scenarios`: Execute payloads for multiple execution clients using Grafana K6.
* `compress-payloads`: Compress execution payloads transactions for a given block range into bigger blocks.
* `send-payloads`: Send payloads to an Ethereum Execution Engine endpoint.

## `expb generate-payloads`

Generate `engine_newPayload` / `engine_forkchoiceUpdated` requests for a given block range.

The requests are sourced from the Consensus client's Beacon API so the generated
`ExecutionPayload`, `executionRequests` (EIP-7685), blob versioned hashes and parent beacon
block root exactly match what a consensus client sends the execution client — including
post-Deneb forks (Prague/Electra, Osaka). The execution RPC is used only to map block numbers
to beacon slots and to resolve the latest block.

Both endpoints must serve the requested block range (an archive node is required for older
ranges).

**Usage**:

```console
expb generate-payloads [OPTIONS]
```

**Options**:

* `--rpc-url TEXT`: Ethereum execution RPC URL  [required]
* `--beacon-url TEXT`: Ethereum consensus (Beacon) API URL  [required]
* `--network [mainnet]`: Network  [default: mainnet]
* `--start-block INTEGER`: Start block  [default: 0]
* `--end-block INTEGER`: End block
* `--output-dir PATH`: Output directory  [default: payloads]
* `--join-payloads / --no-join-payloads`: Join payloads and FCUs into a single file (payloads.jsonl and fcus.jsonl)  [default: join-payloads]
* `--log-level TEXT`: Log level (e.g., DEBUG, INFO, WARNING)  [default: INFO]
* `--threads INTEGER`: Number of threads for parallel processing  [default: 10]
* `--help`: Show this message and exit.

**Example**:

```bash
expb generate-payloads \
  --rpc-url http://localhost:8545 \
  --beacon-url http://localhost:5052 \
  --network mainnet \
  --start-block 21000000 \
  --end-block 21001000 \
  --output-dir ./payloads
```

## `expb execute-scenario`

Execute payloads for a given execution client using Grafana K6.

**Usage**:

```console
expb execute-scenario [OPTIONS]
```

**Options**:

* `--scenario-name TEXT`: Scenario name  [required]
* `--config-file PATH`: Config file  [default: expb.yaml]
* `--log-level TEXT`: Log level (e.g., DEBUG, INFO, WARNING)  [default: INFO]
* `--per-payload-metrics / --no-per-payload-metrics`: Collect per-payload metric. This generates a metric for each payload, which can overload the configured outputs.  [default: no-per-payload-metrics]
* `--per-payload-metrics-logs / --no-per-payload-metrics-logs`: Collect per-payload metric rows and print a table after execution completes (after execution client logs). Also accepts `--per-payloads-metrics-logs`.  [default: no-per-payload-metrics-logs]
* `--print-logs / --no-print-logs`: Print K6 and Execution Client logs to console.  [default: no-print-logs]
* `--help`: Show this message and exit.

## `expb execute-scenarios`

Execute payloads for multiple execution clients using Grafana K6.

**Usage**:

```console
expb execute-scenarios [OPTIONS]
```

**Options**:

* `--loop / --no-loop`: Run in infinite loop  [default: no-loop]
* `--config-file PATH`: Config file  [default: expb.yaml]
* `--log-level TEXT`: Log level (e.g., DEBUG, INFO, WARNING)  [default: INFO]
* `--per-payload-metrics / --no-per-payload-metrics`: Collect per-payload metric. This generates a metric for each payload, which can overload the configured outputs.  [default: no-per-payload-metrics]
* `--per-payload-metrics-logs / --no-per-payload-metrics-logs`: Collect per-payload metric rows and print a table after execution completes (after execution client logs). Also accepts `--per-payloads-metrics-logs`.  [default: no-per-payload-metrics-logs]
* `--filter TEXT`: Filter scenarios by name using a Python regex pattern. Only scenarios matching the pattern will be executed.
* `--print-logs / --no-print-logs`: Print K6 and Execution Client logs to console.  [default: no-print-logs]
* `--help`: Show this message and exit.

`EXPB_SKIP_OVERRIDE` sets the number of payloads skipped before the configured
warmup and measured payloads. It must be a nonnegative integer; for example,
`EXPB_SKIP_OVERRIDE=10 EXPB_WARMUP_OVERRIDE=0` starts measurement at the
eleventh payload without changing the scenario file. `EXPB_WARMUP_OVERRIDE`
continues to override the number of unmeasured warmup payloads.

`EXPB_CLIENT_IO_URING=1` runs the execution client container with
`seccomp=unconfined`. Docker's default seccomp profile blocks the io_uring
syscalls, so use it to benchmark clients that read with io_uring. It cannot be
combined with a `seccomp` entry in the scenario's `security_opt`. Without the
seccomp filter, every syscall is slightly cheaper, so compare only runs that
use the same setting.

By default, the runner starts after a valid `eth_blockNumber` reply. It does not
require a particular head number or read the first payload during startup.

Set `startup_wait_for_head: true` in a scenario to opt into automatic head
readiness. The runner reads the first payload after the effective skip and waits
until the head reaches its parent and two consecutive successful polls one second
apart return the same head. Enable this only when the client reports its processed
head before receiving payloads or forkchoice updates. This is a heuristic: a pause
during replay can satisfy it before replay finishes.

Set a scenario's `startup_block` to a trusted processed snapshot checkpoint
when the client replays stored blocks during startup. The runner waits for the
higher of that checkpoint and the first payload parent. It returns as soon as
that target is reached, without the extra confirmation poll. Use the snapshot's
processed checkpoint, not a block that the warmup must import.

RPC availability and head readiness share one bounded retry loop. Transient
HTTP failures and invalid RPC replies use the same attempt budget. A failed
reply resets head confirmation. If no payload is selected, the runner checks
RPC availability and any explicit checkpoint.

Pass `--startup-block NUMBER` to `execute-scenario` or `execute-scenarios` to
override the configured checkpoint. The option accepts nonnegative integers.
With `execute-scenarios`, this override requires exactly one selected scenario;
use `--filter` to select it. To run several snapshots together, set each scenario's
`startup_block` in the configuration instead.

## `expb compress-payloads`

Compress execution payloads txs for a given block range into bigger blocks.

**Usage**:

```console
expb compress-payloads [OPTIONS]
```

**Options**:

* `--nethermind-snapshot-dir PATH`: Nethermind snapshot directory  [required]
* `--nethermind-docker-image TEXT`: Nethermind docker image  [required]
* `--input-payloads-file PATH`: Input payloads jsonl file  [required]
* `--output-payloads-dir PATH`: Output directory to use for compressed payloads and forkchoice messages  [required]
* `--network [mainnet]`: Network  [default: mainnet]
* `--compression-factor INTEGER`: Compress factor  [default: 2]
* `--target-gas-limit INTEGER`: Target Gas limit for compressed blocks  [default: 4000000000]
* `--cpu-count INTEGER`: CPU count for the Nethermind container  [default: 4]
* `--mem-limit TEXT`: Memory limit for the Nethermind container  [default: 32g]
* `--include-blobs / --no-include-blobs`: Include blobs in the compressed payloads transactions  [default: no-include-blobs]
* `--log-level TEXT`: Log level (e.g., DEBUG, INFO, WARNING)  [default: INFO]
* `--help`: Show this message and exit.

## `expb send-payloads`

Send payloads to an Ethereum Execution Engine endpoint.

**Usage**:

```console
expb send-payloads [OPTIONS]
```

**Options**:

* `--engine-url TEXT`: Ethereum Execution Engine URL  [required]
* `--payloads-file PATH`: Payloads file  [required]
* `--fcus-file PATH`: FCUs file  [required]
* `--jwt-secret-file PATH`: JWT secret file  [required]
* `--log-level TEXT`: Log level (e.g., DEBUG, INFO, WARNING)  [default: INFO]
* `--help`: Show this message and exit.
