# p2p-feeder

Replays real blocks into an isolated execution client over devp2p, for chains without an Engine
API. It targets XDC (XDPoS 2.0), where it drives both Nethermind (`--config=xdc`) and XDPoSChain.

expb runs it as a sidecar on p2p networks: k6 calls `POST /next`, the feeder pushes the next block
as a `NewBlock` message and answers once the node reports that block as its head.

## How it works

1. It loads a blocks file from `expb generate-blocks`. Each line holds one block's exact RLP,
   hash and total difficulty. The blocks must be contiguous, and every header must hash to its
   recorded hash.
2. It listens for devp2p connections on `-p2p-port` and asks the node to dial it:
   - Nethermind: `admin_addPeer`.
   - XDPoSChain: `admin_addTrustedPeer` + `admin_addPeer`. XDPoSChain refuses untrusted peers
     beyond `--maxpeers`.
3. It speaks XDC's `eth/100`, which is eth/63 without request ids or ForkId. It answers the
   node's status with the node's own network, genesis, head and total difficulty, so the node
   never sees a better chain to sync from.
4. The node's head must be one of the blocks in the file. Feeding starts with the block after it.
5. For each block it registers for the node's `newHeads` and sends `NewBlock(block, TD)`, then
   waits for the block to become head. `TD` is the block's own total difficulty, so the node
   imports the block directly instead of starting a sync.
   - It also checks `eth_getBlockByNumber("latest")` every `-head-poll-interval`, in case a
     `newHeads` event is lost.
6. It answers header and body requests from the file. Nethermind asks for its own head header
   right after connecting; if that header isn't in the file it comes from `debug_getRawHeader`.
   Receipt and node-data requests get empty answers. Transactions, block announcements and
   XDPoS votes, timeouts and sync info are discarded.

If the node rejects a block, it disconnects the feeder. The feed then fails and stays failed.

## Modes

- `-mode=serve` (default) is the benchmark sidecar. Endpoints:
  - `GET /ready`: 200 once the node is peered and its head is in the file; 503 while waiting;
    500 on failure.
  - `GET /status`: feed progress and the feeder's enode.
  - `POST /next`: feeds one block. Returns 200 with
    `{idx, number, hash, gas_used, tx_count, elapsed_ms}`, 404 when no blocks are left, and 502
    on failure.
  - `elapsed_ms` is the time from sending the block to the head notification.
- `-mode=send` feeds every block, or up to `-stop-at`, then exits. Use it to bring a snapshot
  forward to a target head (`expb send-blocks` wraps it).

## Build

```bash
docker build -t expb-p2p-feeder:latest p2p-feeder
```

## Run by hand

```bash
docker run --rm --network host -v "$PWD/blocks.jsonl:/blocks.jsonl:ro" expb-p2p-feeder:latest \
  -mode=send -blocks=/blocks.jsonl -client=xdposchain \
  -rpc-url=http://127.0.0.1:8545 -ws-url=ws://127.0.0.1:8546 -stop-at=109000000
```

- **`-advertise-ip`:** the node dials the feeder at this address. By default it is the local
  address on the route to `-rpc-url`. Set it when the node can't reach that address, for example
  a node in a Docker bridge network with its RPC published on the host's loopback.
- **Node requirements:** the node needs the `admin` and `eth` namespaces over HTTP and `newHeads`
  over WebSocket. Discovery must be off, and the node must not have other peers.
