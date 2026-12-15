# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

from __future__ import annotations

from pathlib import Path

import yaml
from typer.testing import CliRunner

from agent_server.__version__ import __version__
from agent_server.cli import app


def test_version() -> None:
    result = CliRunner().invoke(app, ["--version"])
    assert result.exit_code == 0
    assert result.output.strip() == __version__


def test_site_check_lists_documents_and_tools(tmp_path: Path, policy_file: Path, config) -> None:
    (tmp_path / "openapi.yaml").write_text(
        yaml.safe_dump(config.openapi_document), encoding="utf-8"
    )
    path = tmp_path / "agent-server.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "name": "Shop",
                "origin": "https://shop.example",
                "policy": str(policy_file),
                "openapi": "openapi.yaml",
            }
        ),
        encoding="utf-8",
    )
    result = CliRunner().invoke(app, ["site", "check", "--config", str(path)])
    assert result.exit_code == 0, result.output
    assert "https://shop.example/llms.txt" in result.output
    assert "https://shop.example/.well-known/mcp/server-card.json" in result.output
    assert "refundOrder  POST /api/orders/{id}/refund  [buy]" in result.output
    assert "gated: every request under https://shop.example/api" in result.output
    assert "markdown: pages served as Markdown to agents that ask" in result.output
    assert "reporting: off" in result.output
    assert "console: only with proxy --console-port, on 127.0.0.1" in result.output


def test_site_check_says_why_a_config_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "agent-server.yaml"
    path.write_text(
        yaml.safe_dump({"name": "Shop", "origin": "https://shop.example"}), encoding="utf-8"
    )
    result = CliRunner().invoke(app, ["site", "check", "--config", str(path)])
    assert result.exit_code == 1
    assert "policy: Field required" in result.output
