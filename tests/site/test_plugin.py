# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""`agent server …`, `datalayer agent-server …` and `agent-server …`: one app, three names."""

from __future__ import annotations

import re
from importlib.metadata import entry_points

import pytest
import typer
from reactor.cli import help_style_violations
from typer.testing import CliRunner

from agent_server.cli import app
from agent_server.reactor_extension import agent_plugin, manifest, plugin

runner = CliRunner()
ENV = {"COLUMNS": "200", "NO_COLOR": "1", "TERM": "dumb"}


def plain(text: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


def test_the_plugins_return_the_manifest() -> None:
    assert plugin()[0] is manifest and agent_plugin()[0] is manifest
    assert manifest.name == "agent-server"


def test_help_lists_the_commands() -> None:
    result = runner.invoke(app, ["--help"], env=ENV)
    assert result.exit_code == 0
    output = plain(result.output)
    assert "proxy" in output and "site" in output
    assert "agent-server" in output and "agent server" in output


def test_help_follows_the_house_style() -> None:
    host = typer.Typer(name="datalayer")
    host.command("other", help="Do the other thing.")(lambda: None)
    plugin()[1].provide_cli(host)
    assert help_style_violations(host) == []


def test_server_is_a_group_of_the_agent_cli() -> None:
    host = typer.Typer(name="agent")
    host.command("other")(lambda: None)
    agent_plugin()[1].provide_cli(host)
    listing = runner.invoke(host, ["--help"], env=ENV)
    assert "Put an agent server in front of your website and API." in plain(listing.output)
    result = runner.invoke(host, ["server", "site", "--help"], env=ENV)
    assert result.exit_code == 0 and "check" in plain(result.output)


def test_agent_server_is_a_group_of_the_datalayer_cli() -> None:
    host = typer.Typer(name="datalayer")
    host.command("other")(lambda: None)
    plugin()[1].provide_cli(host)
    result = runner.invoke(host, ["agent-server", "--help"], env=ENV)
    assert result.exit_code == 0 and "proxy" in plain(result.output)


def test_the_entry_points_are_advertised() -> None:
    advertised = {
        group: {e.name: e.value for e in entry_points(group=group)}.get("agent-server")
        for group in ("agent.cli", "datalayer.cli", "datalayer.reactor.cli")
    }
    if not any(advertised.values()):
        pytest.skip("agent-server is not installed in this environment.")
    assert advertised == {
        "agent.cli": "agent_server.reactor_extension:agent_plugin",
        "datalayer.cli": "agent_server.reactor_extension:plugin",
        "datalayer.reactor.cli": "agent_server.reactor_extension:plugin",
    }
