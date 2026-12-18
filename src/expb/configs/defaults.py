from pathlib import Path

# Images
## Grafana K6
K6_DEFAULT_IMAGE = "grafana/k6:2.1.0"
## Grafana Alloy
ALLOY_DEFAULT_IMAGE = "grafana/alloy:v1.13.2"
## Payload Server
PAYLOAD_SERVER_DEFAULT_IMAGE = "python:3.12-slim"
## P2P feeder, built from p2p-feeder/ (not published to a registry)
P2P_FEEDER_DEFAULT_IMAGE = "expb-p2p-feeder:latest"

# Directories
## Payloads
PAYLOADS_DEFAULT_FILE = Path("payloads.jsonl")
## Forkchoice Updated
FCUS_DEFAULT_FILE = Path("fcus.jsonl")
## Work
WORK_DEFAULT_DIR = Path("work")
## Logs
OUTPUTS_DEFAULT_DIR = Path("outputs")

# Resources
## Docker container
DOCKER_CONTAINER_DEFAULT_CPUS = 4
DOCKER_CONTAINER_DEFAULT_MEM_LIMIT = "32g"
DOCKER_CONTAINER_DEFAULT_DOWNLOAD_SPEED = "50mbit"
DOCKER_CONTAINER_DEFAULT_UPLOAD_SPEED = "15mbit"
