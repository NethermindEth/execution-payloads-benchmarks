import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import requests
import rlp
from eth_utils import keccak

from expb.logging import Logger


class RPCError(Exception):
    pass


class BlockGenerator:
    """Writes the blocks file the p2p feeder replays: one JSON line per block, from the head the
    snapshot must be at (``start_block - 1``) to ``end_block``, with the block's exact RLP as the
    source node stores it.

    Raw blocks come from ``debug_getRawBlock`` (Nethermind) or, failing that,
    ``debug_getBlockRlp`` (XDPoSChain).
    """

    def __init__(
        self,
        rpc_url: str,
        start_block: int,
        end_block: int,
        output_file: Path,
        threads: int = 10,
        logger=Logger(),
    ):
        if start_block < 1:
            raise ValueError("start_block must be at least 1: its parent is the starting head")
        if end_block < start_block:
            raise ValueError("end_block must not be lower than start_block")
        self.rpc_url = rpc_url
        self.start_block = start_block
        self.end_block = end_block
        self.output_file = output_file
        self.threads = threads
        self.log = logger
        self._local = threading.local()
        self._raw_block_method: str | None = None
        self._raw_block_method_lock = threading.Lock()

    def _session(self) -> requests.Session:
        session = getattr(self._local, "session", None)
        if session is None:
            session = requests.Session()
            self._local.session = session
        return session

    def rpc(self, method: str, params: list[Any]) -> Any:
        response = self._session().post(
            self.rpc_url,
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
            timeout=60,
        )
        response.raise_for_status()
        body = response.json()
        if "error" in body:
            raise RPCError(f"{method}: {body['error']}")
        return body.get("result")

    def _raw_block_by_method(self, method: str, number: int) -> str | None:
        if method == "debug_getRawBlock":
            return self.rpc(method, [hex(number)])
        return self.rpc(method, [number])

    def fetch_raw_block(self, number: int) -> bytes:
        with self._raw_block_method_lock:
            method = self._raw_block_method
        if method is None:
            for candidate in ("debug_getRawBlock", "debug_getBlockRlp"):
                try:
                    raw = self._raw_block_by_method(candidate, number)
                except RPCError as e:
                    self.log.debug("Raw block method unavailable", method=candidate, error=str(e))
                    continue
                with self._raw_block_method_lock:
                    self._raw_block_method = candidate
                self.log.info("Using raw block method", method=candidate)
                break
            else:
                raise RPCError(
                    "The RPC serves neither debug_getRawBlock nor debug_getBlockRlp; "
                    "enable the debug namespace"
                )
        else:
            raw = self._raw_block_by_method(method, number)
        if not isinstance(raw, str) or not raw:
            raise RPCError(f"No raw block returned for block {number}")
        return bytes.fromhex(raw.removeprefix("0x"))

    def fetch_block(self, number: int) -> dict:
        block = self.rpc("eth_getBlockByNumber", [hex(number), False])
        if block is None:
            raise RPCError(f"Block {number} not found")
        if block.get("totalDifficulty") is None:
            raise RPCError(f"Block {number} has no totalDifficulty")
        raw = self.fetch_raw_block(number)
        block_hash = block["hash"]
        header_hash = "0x" + keccak(rlp.encode(rlp.decode(raw)[0])).hex()
        if header_hash != block_hash.lower():
            raise RPCError(
                f"Raw block {number} hashes to {header_hash}, eth_getBlockByNumber says {block_hash}"
            )
        self.log.debug("Fetched block", block_number=number)
        return {
            "number": number,
            "hash": block_hash,
            "totalDifficulty": block["totalDifficulty"],
            "gasUsed": int(block["gasUsed"], 16),
            "txCount": len(block.get("transactions", [])),
            "rlp": "0x" + raw.hex(),
        }

    def generate(self) -> None:
        numbers = range(self.start_block - 1, self.end_block + 1)
        self.log.info(
            "Generating blocks file",
            head_block=numbers[0],
            first_fed_block=self.start_block,
            last_fed_block=self.end_block,
            output_file=self.output_file,
        )
        self.output_file.parent.mkdir(parents=True, exist_ok=True)
        tmp_file = self.output_file.with_name(self.output_file.name + ".tmp")
        with (
            ThreadPoolExecutor(max_workers=self.threads) as executor,
            tmp_file.open("w", encoding="utf-8") as f,
        ):
            for record in executor.map(self.fetch_block, numbers):
                f.write(json.dumps(record) + "\n")
                if record["number"] % 1000 == 0:
                    self.log.info("Blocks written", block_number=record["number"])
        tmp_file.replace(self.output_file)
        self.log.info("Blocks file generated", blocks=len(numbers), output_file=self.output_file)
