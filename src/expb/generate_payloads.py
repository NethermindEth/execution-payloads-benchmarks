import os
from pathlib import Path

import typer
from typing_extensions import Annotated

from expb.configs.networks import Network
from expb.logging import setup_logging
from expb.payloads import Generator

app = typer.Typer()


@app.command()
def generate_payloads(
    rpc_url: Annotated[str, typer.Option(help="Ethereum execution RPC URL")],
    beacon_url: Annotated[
        str, typer.Option(help="Ethereum consensus (Beacon) API URL")
    ],
    network: Annotated[Network, typer.Option(help="Network")] = Network.MAINNET,
    start_block: Annotated[int, typer.Option(help="Start block")] = 0,
    end_block: Annotated[int | None, typer.Option(help="End block")] = None,
    output_dir: Annotated[Path, typer.Option(help="Output directory")] = Path(
        "payloads",
    ),
    join_payloads: Annotated[
        bool,
        typer.Option(
            help="Join payloads and FCUs into a single file (payloads.jsonl and fcus.jsonl)"
        ),
    ] = True,
    log_level: Annotated[
        str, typer.Option(help="Log level (e.g., DEBUG, INFO, WARNING)")
    ] = "INFO",
    threads: Annotated[
        int, typer.Option(help="Number of threads for parallel processing")
    ] = 10,
) -> None:
    """
    Generate execution payloads requests for a given block range.
    """
    logger = setup_logging(log_level)
    if network.value.uses_p2p:
        raise typer.BadParameter(
            f"{network.value.name} has no Engine API; use generate-blocks",
            param_hint="--network",
        )

    logger.info(
        "Creating output directory",
        output_dir=output_dir,
    )
    os.makedirs(output_dir, exist_ok=True)

    generator = Generator(
        rpc_url=rpc_url,
        beacon_url=beacon_url,
        network=network,
        start_block=start_block,
        end_block=end_block,
        output_dir=output_dir,
        join_payloads=join_payloads,
        threads=threads,
        logger=logger,
    )

    logger.info(
        "Starting payloads generation",
        network=network.value,
        rpc_url=rpc_url,
        beacon_url=beacon_url,
        start_block=start_block,
        end_block=end_block,
    )
    generator.generate_payloads()
