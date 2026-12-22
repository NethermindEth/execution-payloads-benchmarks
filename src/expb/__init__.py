import typer

from expb.compress_payloads import app as compress_payloads_app
from expb.execute_scenario import app as execute_scenario_app
from expb.execute_scenarios import app as execute_scenarios_app
from expb.generate_blocks import app as generate_blocks_app
from expb.generate_payloads import app as generate_payloads_app
from expb.send_blocks import app as send_blocks_app
from expb.send_payloads import app as send_payloads_app
from expb.version import app as version_app

# Locals in tracebacks would print RPC URLs, which may embed API keys.
app = typer.Typer(pretty_exceptions_show_locals=False)

typer_apps = [
    generate_payloads_app,
    generate_blocks_app,
    execute_scenario_app,
    execute_scenarios_app,
    compress_payloads_app,
    send_payloads_app,
    send_blocks_app,
    version_app,
]


for typer_app in typer_apps:
    app.add_typer(typer_app)
