# p2p networks (XDC)

XDC has no Engine API. On `network: xdc` expb starts the `p2p-feeder` sidecar instead of the
payload server: the client peers only with the feeder, k6 calls `POST /next` once per block, and
the feeder sends one real block as `NewBlock` and answers when the client reports it as head.
`p2p-feeder/README.md` documents the protocol; `docs/USAGE.md` has the XDC walkthrough.

## Setup

1. Build the feeder image on every host that runs XDC scenarios:
   `docker build -t expb-p2p-feeder:latest p2p-feeder`. It is not published to a registry.
2. Generate a blocks file whose first line is the snapshot head (`data.md`).
3. Scenarios: `payloads` is the blocks file, no `fcus`, no `skip`. `warmup` and `amount` count
   blocks. Clients: `nethermind` and `xdposchain`.
4. If the blocks file has fewer blocks after the snapshot head than `warmup + amount`, the run
   stops when the file runs out; that is not an error, but fewer blocks are measured.

## Aligning two snapshots over p2p

When one client's snapshot is behind the other's, feed it the blocks in between with
`send-blocks`. The node must not be able to reach the real network while you do this, or it
syncs past the target from real peers:

```bash
# A network with no route outside the host. Unpublished ports alone are not enough: they block
# inbound connections, not the client dialling out.
docker network create --internal align-net

docker run -d --name align-node --network align-net -v <db>:/execution-data <client image> \
  <client's datadir flags> <JSON-RPC HTTP+WS with admin> <discovery off> <no sync / static peers only>

uv run expb send-blocks --client <nethermind|xdposchain> \
  --rpc-url http://<node ip on align-net>:8545 --ws-url ws://<node ip on align-net>:8546 \
  --blocks-file <file starting at the node's current head> --stop-at <target head> \
  --docker-network align-net
```

- Client flags: Nethermind `--config=xdc --Init.BaseDbPath=xdc --Init.DiscoveryEnabled=false
  --Network.OnlyStaticPeers=true --Network.MaxActivePeers=1 --Sync.SynchronizationEnabled=false`
  (plus the JSON-RPC and WebSocket flags with the `Admin` module); XDPoSChain `--nodiscover
  --maxpeers=1` with `admin` in `--http-api`. Mirror what `src/expb/clients/` passes so the
  database is opened the same way the benchmark will open it.
- Check the result: the node's `eth_getBlockByNumber("latest")` hash must equal the other
  snapshot's head hash. Stop the container cleanly (`docker stop -t 120`) so the client
  persists its state, then remove the container and the network.
- Some clients (Nethermind) persist state in batches and replay the blocks above it on the next
  start. That is expected; expb waits for the head to settle before feeding.

## Reading the measurements

- **k6 time** per block: from the feeder sending the block to the client announcing the new
  head. Includes p2p and notification overhead, identical for both clients.
- **Client time** (`client-block-metrics.jsonl`): each client's own log of block processing.
  Nethermind's `Slow block` line (`timing.total_ms` plus phases) and XDPoSChain's `Imported new
  chain segment` `elapsed`. They do not time exactly the same phases; compare with that caveat.
- XDC blocks: about half carry ~25 free validator-signing transactions and use 0 gas, and every
  900-block epoch has a gap block (`number % 900 == 450`) that some clients process much more
  slowly than the blocks around it. Report gas ranges and gap blocks separately rather than one
  mean.
