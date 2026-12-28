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
* `generate-blocks`: Write the blocks file that p2p networks (xdc) replay over devp2p, from real blocks.
* `execute-scenario`: Execute payloads for a given execution client using Grafana K6.
* `execute-scenarios`: Execute payloads for multiple execution clients using Grafana K6.
* `compress-payloads`: Compress execution payloads transactions for a given block range into bigger blocks.
* `send-payloads`: Send payloads to an Ethereum Execution Engine endpoint.
* `send-blocks`: Feed real blocks to a running node over devp2p, e.g. to align snapshots.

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

## `expb generate-blocks`

Write the blocks file that p2p networks (`xdc`) replay over devp2p, from real blocks.

Each line holds one block's number, hash, total difficulty, gas used, transaction count and its
exact RLP. The file starts with the parent of `--start-block`, the head the snapshot must be at.
Raw blocks come from `debug_getRawBlock` (Nethermind) or `debug_getBlockRlp` (XDPoSChain). Public
RPCs serve neither, so on them each block is rebuilt from `eth_getBlockByNumber` with full
transactions, and every transaction is checked against its hash. In both cases each header is
checked against the block hash the RPC reports. Use `--request-delay` on rate-limited RPCs, for
example `--threads 1 --request-delay 0.1` on `https://rpc.xinfin.network`.

**Usage**:

```console
expb generate-blocks [OPTIONS]
```

**Options**:

* `--rpc-url TEXT`: RPC URL of a synced node; without debug_getRawBlock or debug_getBlockRlp, blocks are rebuilt from eth_getBlockByNumber  [required]
* `--start-block INTEGER`: First block to feed; the file also holds its parent, the starting head  [required]
* `--end-block INTEGER`: Last block to feed  [required]
* `--output-file PATH`: Blocks file to write  [default: blocks/blocks.jsonl]
* `--threads INTEGER`: Parallel RPC requests  [default: 10]
* `--request-delay FLOAT`: Minimum seconds between RPC requests, for rate-limited RPCs  [default: 0.0]
* `--log-level TEXT`: Log level (e.g., DEBUG, INFO, WARNING)  [default: INFO]
* `--help`: Show this message and exit.

## `expb send-blocks`

Feed real blocks to a running node over devp2p until it reaches `--stop-at`, then exit. It is the
P2P counterpart of `send-payloads`: use it to bring a client's snapshot to the same head as another
client's. The blocks file must contain the node's current head. It runs the p2p feeder image, so
build that first (see [XDC](#xdc-p2p-networks)).

**Usage**:

```console
expb send-blocks [OPTIONS]
```

**Options**:

* `--client TEXT`: Client of the node: nethermind or xdposchain  [required]
* `--rpc-url TEXT`: Node JSON-RPC HTTP URL (admin namespace enabled)  [required]
* `--ws-url TEXT`: Node JSON-RPC WebSocket URL  [required]
* `--blocks-file PATH`: Blocks file from generate-blocks; it must contain the node's head  [required]
* `--stop-at INTEGER`: Last block to feed (default: end of the file)
* `--advertise-ip TEXT`: IP the node dials the feeder at (default: the address routing to the node)
* `--p2p-port INTEGER`: Feeder p2p port; must differ from the node's when on host networking  [default: 30313]
* `--docker-network TEXT`: Docker network to run the feeder in (default: host networking)
* `--feeder-image TEXT`: P2P feeder image  [default: expb-p2p-feeder:latest]
* `--log-level TEXT`: Log level (e.g., DEBUG, INFO, WARNING)  [default: INFO]
* `--help`: Show this message and exit.

The node must allow the feeder to connect: discovery off, no other peers, the `admin` namespace
over HTTP and `newHeads` over WebSocket. For Nethermind, also pass
`--Sync.SynchronizationEnabled=false --Network.OnlyStaticPeers=true`. For XDPoSChain, pass
`--nodiscover`.

## XDC (p2p networks)

XDC (XDPoS 2.0) has no Engine API, so scenarios on `network: xdc` hand blocks to the client over
devp2p instead.

- **Feeder:** a sidecar ([p2p-feeder](../p2p-feeder/README.md)) peers with the client and pushes
  each block as a `NewBlock` message.
- **Pacing:** k6 drives the run by calling the feeder once per block.
- **Clients:** `nethermind` (`--config=xdc`) and `xdposchain` (XDPoSChain, default image
  `xinfinorg/xdposchain:v2.7.1`).

1. Build the feeder image once:

   ```bash
   docker build -t expb-p2p-feeder:latest p2p-feeder
   ```

2. Generate a blocks file from a synced node. The range must start right after the head both
   snapshots are at:

   ```bash
   expb generate-blocks --rpc-url http://xdc-node:8545 \
     --start-block 109000001 --end-block 109010000 --output-file blocks/xdc.jsonl
   ```

3. Bring both snapshots to the same head, if they differ. Start the client that is behind on its
   snapshot and run `send-blocks --stop-at <head>`, using a blocks file that starts at its current
   head.
4. Point the scenario's `payloads` at the blocks file. Set no `fcus` and no `skip`; feeding
   starts at the snapshot's head. `warmup` and `amount` count blocks.

   ```yaml
   scenarios:
     nethermind-xdc:
       client: nethermind
       network: xdc
       payloads: ./blocks/xdc.jsonl
       snapshot_source: /snapshots/nethermind-xdc
       warmup: 100
       amount: 1000
     xdposchain-xdc:
       client: xdposchain
       network: xdc
       payloads: ./blocks/xdc.jsonl
       snapshot_source: /snapshots/xdposchain  # the datadir containing XDC/chaindata
       warmup: 100
       amount: 1000
   ```

**Measuring per-block time:**

- The k6 request time includes the feeder's P2P send and the head notification. Most XDC blocks
  are nearly empty, so it is mainly a pacing signal.
- The feeder reports `elapsed_ms` from sending the block to the client reporting the new head. It
  is logged as the per-payload `processing_ms` and exported as `expb_slowest_processing`.
- The clients' own per-block measurements are parsed from their logs into
  `client-block-metrics.jsonl`:
  - Nethermind: the `Slow block` JSON line (`timing.total_ms` plus its phase breakdown), enabled
    with `Blocks.SlowBlockThresholdMs=0`.
  - XDPoSChain: `elapsed` of the per-block `Imported new chain segment` line.

The two clients don't time exactly the same phases, so compare them with that in mind.

**Not supported on p2p networks:** `skip` is rejected at config load. `--evm-warmup`,
`--drop-caches` and SSE client metrics are ignored, with a warning.
