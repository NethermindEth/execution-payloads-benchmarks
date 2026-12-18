from pathlib import Path

import typer
from typing_extensions import Annotated

from expb.logging import setup_logging
from expb.payloads.block_generator import BlockGenerator

app = typer.Typer()


@app.command()
def generate_blocks(
    rpc_url: Annotated[
        str,
        typer.Option(
            help="RPC URL of a synced node exposing debug_getRawBlock or debug_getBlockRlp"
        ),
    ],
    start_block: Annotated[
        int, typer.Option(help="First block to feed; the file also holds its parent, the starting head")
    ],
    end_block: Annotated[int, typer.Option(help="Last block to feed")],
    output_file: Annotated[Path, typer.Option(help="Blocks file to write")] = Path(
        "blocks/blocks.jsonl"
    ),
    threads: Annotated[int, typer.Option(help="Parallel RPC requests")] = 10,
    log_level: Annotated[
        str, typer.Option(help="Log level (e.g., DEBUG, INFO, WARNING)")
    ] = "INFO",
) -> None:
    """
    Write the blocks file that p2p networks (xdc) replay over devp2p, from real blocks.
    """
    logger = setup_logging(log_level)
    BlockGenerator(
        rpc_url=rpc_url,
        start_block=start_block,
        end_block=end_block,
        output_file=output_file,
        threads=threads,
        logger=logger,
    ).generate()
