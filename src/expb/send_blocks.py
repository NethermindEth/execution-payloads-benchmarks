from pathlib import Path

import docker
import typer
from typing_extensions import Annotated

from expb.clients import Client
from expb.configs.defaults import P2P_FEEDER_DEFAULT_IMAGE
from expb.logging import setup_logging

app = typer.Typer()

FEEDER_BLOCKS_FILE = "/blocks/blocks.jsonl"
FEEDER_SEND_P2P_PORT = 30313


def build_send_command(
    client: Client,
    rpc_url: str,
    ws_url: str,
    stop_at: int | None,
    advertise_ip: str | None,
    p2p_port: int,
) -> list[str]:
    command = [
        "-mode=send",
        f"-blocks={FEEDER_BLOCKS_FILE}",
        f"-client={client.value.name}",
        f"-rpc-url={rpc_url}",
        f"-ws-url={ws_url}",
        f"-p2p-port={p2p_port}",
    ]
    if stop_at is not None:
        command.append(f"-stop-at={stop_at}")
    if advertise_ip:
        command.append(f"-advertise-ip={advertise_ip}")
    return command


@app.command()
def send_blocks(
    client: Annotated[str, typer.Option(help="Client of the node: nethermind or xdposchain")],
    rpc_url: Annotated[str, typer.Option(help="Node JSON-RPC HTTP URL (admin namespace enabled)")],
    ws_url: Annotated[str, typer.Option(help="Node JSON-RPC WebSocket URL")],
    blocks_file: Annotated[
        Path, typer.Option(help="Blocks file from generate-blocks; it must contain the node's head")
    ],
    stop_at: Annotated[
        int | None, typer.Option(help="Last block to feed (default: end of the file)")
    ] = None,
    advertise_ip: Annotated[
        str | None,
        typer.Option(help="IP the node dials the feeder at (default: the address routing to the node)"),
    ] = None,
    p2p_port: Annotated[
        int, typer.Option(help="Feeder p2p port; must differ from the node's when on host networking")
    ] = FEEDER_SEND_P2P_PORT,
    docker_network: Annotated[
        str | None,
        typer.Option(help="Docker network to run the feeder in (default: host networking)"),
    ] = None,
    feeder_image: Annotated[str, typer.Option(help="P2P feeder image")] = P2P_FEEDER_DEFAULT_IMAGE,
    log_level: Annotated[
        str, typer.Option(help="Log level (e.g., DEBUG, INFO, WARNING)")
    ] = "INFO",
) -> None:
    """
    Feed real blocks to a running node over devp2p until it reaches --stop-at, e.g. to bring a
    snapshot to the same head as another client's. The P2P counterpart of send-payloads.
    """
    logger = setup_logging(log_level)
    client_kind = Client.from_name(client)
    if not blocks_file.is_file():
        raise typer.BadParameter(f"{blocks_file} does not exist", param_hint="--blocks-file")

    docker_client = docker.from_env()
    run_kwargs: dict = dict(
        image=feeder_image,
        command=build_send_command(
            client=client_kind,
            rpc_url=rpc_url,
            ws_url=ws_url,
            stop_at=stop_at,
            advertise_ip=advertise_ip,
            p2p_port=p2p_port,
        ),
        volumes={str(blocks_file.resolve()): {"bind": FEEDER_BLOCKS_FILE, "mode": "ro"}},
        detach=True,
    )
    if docker_network:
        run_kwargs["network"] = docker_network
    else:
        run_kwargs["network_mode"] = "host"

    logger.info("Starting p2p feeder", image=feeder_image, blocks_file=blocks_file, stop_at=stop_at)
    container = docker_client.containers.run(**run_kwargs)
    try:
        for line in container.logs(stream=True, follow=True):
            print(line.decode("utf-8", errors="replace"), end="")
        status_code = container.wait().get("StatusCode", 1)
    finally:
        container.remove(force=True)
    if status_code != 0:
        logger.error("P2P feeder failed", exit_code=status_code)
        raise typer.Exit(code=status_code)
    logger.info("Blocks sent")
