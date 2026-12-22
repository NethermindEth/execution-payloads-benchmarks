import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import requests
import rlp
from eth_utils import keccak

from expb.logging import Logger


class RPCError(Exception):
    pass


REBUILD_METHOD = "rebuild"
RETRIES = 5


def _bytes(value: str | None) -> bytes:
    return bytes.fromhex(value[2:]) if value else b""


def _int(value: str) -> int:
    return int(value, 16)


def encode_transaction(tx: dict) -> bytes:
    to = _bytes(tx.get("to"))
    tx_type = _int(tx.get("type", "0x0"))
    if tx_type == 0:
        return rlp.encode([
            _int(tx["nonce"]), _int(tx["gasPrice"]), _int(tx["gas"]), to, _int(tx["value"]),
            _bytes(tx["input"]), _int(tx["v"]), _int(tx["r"]), _int(tx["s"]),
        ])
    access_list = [
        [_bytes(entry["address"]), [_bytes(key) for key in entry["storageKeys"]]]
        for entry in tx.get("accessList", [])
    ]
    signature = [_int(tx.get("yParity", tx["v"])), _int(tx["r"]), _int(tx["s"])]
    if tx_type == 1:
        fields = [
            _int(tx["chainId"]), _int(tx["nonce"]), _int(tx["gasPrice"]), _int(tx["gas"]), to,
            _int(tx["value"]), _bytes(tx["input"]), access_list,
        ]
    elif tx_type == 2:
        fields = [
            _int(tx["chainId"]), _int(tx["nonce"]), _int(tx["maxPriorityFeePerGas"]),
            _int(tx["maxFeePerGas"]), _int(tx["gas"]), to, _int(tx["value"]),
            _bytes(tx["input"]), access_list,
        ]
    else:
        raise RPCError(f"Cannot rebuild transaction {tx['hash']} of type {tx_type}")
    return bytes([tx_type]) + rlp.encode(fields + signature)


def rebuild_raw_block(block: dict) -> bytes:
    """Rebuilds an XDC block's RLP from ``eth_getBlockByNumber`` with full transactions, for RPCs
    that serve no raw blocks. Every transaction is checked against its hash here and the header
    against the block hash by the caller, so a field the JSON drops cannot go unnoticed.
    """
    if block.get("uncles"):
        raise RPCError(f"Block {_int(block['number'])} has uncles, which cannot be rebuilt")
    header = [
        _bytes(block["parentHash"]), _bytes(block["sha3Uncles"]), _bytes(block["miner"]),
        _bytes(block["stateRoot"]), _bytes(block["transactionsRoot"]),
        _bytes(block["receiptsRoot"]), _bytes(block["logsBloom"]), _int(block["difficulty"]),
        _int(block["number"]), _int(block["gasLimit"]), _int(block["gasUsed"]),
        _int(block["timestamp"]), _bytes(block["extraData"]), _bytes(block["mixHash"]),
        _bytes(block["nonce"]), _bytes(block["validators"]), _bytes(block["validator"]),
        _bytes(block["penalties"]),
    ]
    if "baseFeePerGas" in block:
        header.append(_int(block["baseFeePerGas"]))
    transactions = []
    for tx in block["transactions"]:
        encoded = encode_transaction(tx)
        tx_hash = "0x" + keccak(encoded).hex()
        if tx_hash != tx["hash"].lower():
            raise RPCError(
                f"Transaction {tx['hash']} of block {_int(block['number'])} rebuilds to {tx_hash}"
            )
        # Typed transactions sit in the block body as byte strings, legacy ones as lists.
        transactions.append(encoded if encoded[0] <= 0x7F else rlp.decode(encoded))
    return rlp.encode([header, transactions, []])


class BlockGenerator:
    """Writes the blocks file the p2p feeder replays: one JSON line per block, from the head the
    snapshot must be at (``start_block - 1``) to ``end_block``, with the block's exact RLP as the
    source node stores it.

    Raw blocks come from ``debug_getRawBlock`` (Nethermind) or ``debug_getBlockRlp`` (XDPoSChain).
    If the RPC serves neither, as public ones do, blocks are rebuilt from ``eth_getBlockByNumber``.
    """

    def __init__(
        self,
        rpc_url: str,
        start_block: int,
        end_block: int,
        output_file: Path,
        threads: int = 10,
        request_delay: float = 0.0,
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
        self.request_delay = request_delay
        self.log = logger
        self._next_request_at = 0.0
        self._throttle_lock = threading.Lock()
        self._local = threading.local()
        self._raw_block_method: str | None = None
        self._raw_block_method_lock = threading.Lock()

    def _session(self) -> requests.Session:
        session = getattr(self._local, "session", None)
        if session is None:
            session = requests.Session()
            self._local.session = session
        return session

    def _throttle(self) -> None:
        if self.request_delay <= 0:
            return
        with self._throttle_lock:
            now = time.monotonic()
            wait = self._next_request_at - now
            self._next_request_at = max(now, self._next_request_at) + self.request_delay
        if wait > 0:
            time.sleep(wait)

    def _post(self, payload: dict) -> dict:
        method = payload.get("method")
        for attempt in range(1, RETRIES + 1):
            self._throttle()
            try:
                response = self._session().post(self.rpc_url, json=payload, timeout=60)
                response.raise_for_status()
                return response.json()
            except (requests.RequestException, ValueError) as e:
                # requests puts the URL, which may hold an API key, in its error messages.
                status = getattr(getattr(e, "response", None), "status_code", None)
                rejected = status is not None and 400 <= status < 500 and status != 429
                if rejected or attempt == RETRIES:
                    raise RPCError(
                        f"{method}: {type(e).__name__} (HTTP status {status})"
                    ) from None
                backoff = 2**attempt
                self.log.warning(
                    "RPC request failed, retrying",
                    method=method,
                    error=type(e).__name__,
                    status=status,
                    backoff_s=backoff,
                )
                time.sleep(backoff)
        raise AssertionError("unreachable")

    def rpc(self, method: str, params: list[Any]) -> Any:
        body = self._post({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        if "error" in body:
            raise RPCError(f"{method}: {body['error']}")
        return body.get("result")

    def _raw_block_by_method(self, method: str, number: int) -> str | None:
        if method == "debug_getRawBlock":
            return self.rpc(method, [hex(number)])
        return self.rpc(method, [number])

    def _detect_raw_block_method(self, number: int) -> str:
        with self._raw_block_method_lock:
            if self._raw_block_method is not None:
                return self._raw_block_method
            for candidate in ("debug_getRawBlock", "debug_getBlockRlp"):
                try:
                    self._raw_block_by_method(candidate, number)
                except RPCError as e:
                    self.log.debug("Raw block method unavailable", method=candidate, error=str(e))
                    continue
                self._raw_block_method = candidate
                break
            else:
                self._raw_block_method = REBUILD_METHOD
            self.log.info("Using raw block method", method=self._raw_block_method)
            return self._raw_block_method

    def fetch_block(self, number: int) -> dict:
        method = self._detect_raw_block_method(number)
        block = self.rpc("eth_getBlockByNumber", [hex(number), method == REBUILD_METHOD])
        if block is None:
            raise RPCError(f"Block {number} not found")
        if block.get("totalDifficulty") is None:
            raise RPCError(f"Block {number} has no totalDifficulty")
        if method == REBUILD_METHOD:
            raw = rebuild_raw_block(block)
        else:
            raw_hex = self._raw_block_by_method(method, number)
            if not isinstance(raw_hex, str) or not raw_hex:
                raise RPCError(f"No raw block returned for block {number}")
            raw = bytes.fromhex(raw_hex.removeprefix("0x"))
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
