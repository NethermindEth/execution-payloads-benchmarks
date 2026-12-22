# Preparing payloads and blocks

All benchmark input is real chain data. Never synthesize blocks: a block that was not on the
chain is either rejected or measures something no client does in production.

## Engine API networks (mainnet): `generate-payloads`

```bash
uv run expb generate-payloads --rpc-url <execution RPC> --beacon-url <beacon API> \
  --start-block <first> --end-block <last> --output-dir <dir> --threads 10
```

- Both endpoints must serve the range: an archive/history-serving execution node and a beacon
  node that still has those slots.
- Writes `payloads.jsonl` and `fcus.jsonl`: the exact `engine_newPayload` and
  `engine_forkchoiceUpdated` requests a consensus client would send.
- `compress-payloads` merges several blocks into bigger ones for stress tests. Its output is
  derived, not historical; report it as such.

## p2p networks (xdc): `generate-blocks`

```bash
uv run expb generate-blocks --rpc-url <RPC> --start-block <first to feed> --end-block <last> \
  --output-file blocks/<name>.jsonl
```

- The file also holds the parent of `--start-block`: that block must be the snapshot head.
- Uses `debug_getRawBlock` / `debug_getBlockRlp` when the RPC has them. Public RPCs usually do
  not; expb then rebuilds each block's RLP from `eth_getBlockByNumber` and checks that the header
  and every transaction hash to the values the RPC reported, so a rebuilt file is still exact.
- Rate-limited RPCs: `--threads 1 --request-delay 0.1` (or whatever spacing the provider
  requires). Requests are retried with backoff; 4xx errors other than 429 are not retried.
- Keep API keys out of shared logs: expb does not log the RPC URL, but shell history and
  process lists still show it.

## Checks before using a file

- Count and range: `wc -l`, and the first/last block numbers.
- Weight: the gas distribution (many chains have a large share of near-empty blocks) and the file
  size. That decides how many blocks a run needs and how long it takes.
- Same bytes everywhere: copy one generated file to each host and compare a checksum
  (`sha256sum`), instead of regenerating per host.

## Aligning snapshot heads

Each client's snapshot must sit at the block right before the first fed one. When snapshots
were taken at different heights, move the lower one forward with the real blocks in between:

- Engine API: start the client on its snapshot and `expb send-payloads` the missing payloads.
- p2p: `expb send-blocks` (see `p2p-networks.md`).

Then confirm both heads have the same block hash. Keep a backup of the database before mutating
it; aligning is not reversible.
