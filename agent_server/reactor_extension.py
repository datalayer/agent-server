# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""agent-server as a reactor CLI plugin.

Two hosts, one Typer app:

- the `agent` CLI reads the `agent.cli` group and gets the commands as
  `agent server …` (so `datalayer agent server …` too, which runs the `agent` CLI);
- the `datalayer` and `reactor` CLIs read `datalayer.cli` and
  `datalayer.reactor.cli` and get them as `agent-server …`.

The `agent-server` script runs the same commands on its own.
"""

from __future__ import annotations

import typer
from reactor import PluginManifest

from agent_server.__version__ import __version__

manifest = PluginManifest(
    name="agent-server",
    version=__version__,
    description=(
        "Agent Server for the Datalayer CLIs: put llms.txt, an MCP endpoint, Markdown "
        "pages and a policy Gate in front of a website and its API."
    ),
    author="Datalayer",
    emoji="🛡️",
    tags=["cli", "agents", "proxy", "mcp", "agent-server"],
)


class AgentServerCliExtension:
    """Adds the agent-server commands to a host CLI, under the name it is given."""

    def __init__(self, name: str) -> None:
        self._name = name

    def provide_cli(self, cli: typer.Typer) -> None:
        # Imported here: a host loads every manifest at start-up, and only the
        # command that runs should pay for its imports.
        from agent_server.cli import app

        cli.add_typer(app, name=self._name)


def plugin() -> tuple[PluginManifest, AgentServerCliExtension]:
    """For the `datalayer` and `reactor` CLIs: `datalayer agent-server …`."""
    return manifest, AgentServerCliExtension("agent-server")


def agent_plugin() -> tuple[PluginManifest, AgentServerCliExtension]:
    """For the `agent` CLI: `agent server …`."""
    return manifest, AgentServerCliExtension("server")
