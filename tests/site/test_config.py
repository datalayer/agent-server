# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from agent_server.site.config import DEFAULT_FORWARD_HEADERS, ConfigRefused, load_config


def write(tmp_path: Path, data: object, name: str = "agent-server.yaml") -> Path:
    path = tmp_path / name
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def test_a_missing_file_is_refused_naming_it(tmp_path: Path) -> None:
    with pytest.raises(ConfigRefused, match=r"nowhere\.yaml: no Agent Server configuration file"):
        load_config(tmp_path / "nowhere.yaml")


def test_a_file_that_is_not_a_mapping_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "agent-server.yaml"
    path.write_text("- a\n- list\n", encoding="utf-8")
    with pytest.raises(ConfigRefused, match=r"agent-server\.yaml: a configuration is a mapping"):
        load_config(path)


def test_no_policy_no_start(tmp_path: Path) -> None:
    path = write(tmp_path, {"name": "Shop", "origin": "https://shop.example"})
    with pytest.raises(ConfigRefused, match=r"agent-server.yaml: policy: Field required"):
        load_config(path)


def test_a_policy_file_that_is_not_there_is_refused(tmp_path: Path) -> None:
    path = write(
        tmp_path, {"name": "Shop", "origin": "https://shop.example", "policy": "missing.yaml"}
    )
    with pytest.raises(ConfigRefused, match="no policy file"):
        load_config(path)


def test_an_unknown_key_is_refused(tmp_path: Path, policy_file: Path) -> None:
    path = write(
        tmp_path,
        {"name": "Shop", "origin": "https://shop.example", "policy": str(policy_file), "polcy": 1},
    )
    with pytest.raises(ConfigRefused, match="polcy: Extra inputs are not permitted"):
        load_config(path)


def test_the_origin_is_https(tmp_path: Path, policy_file: Path) -> None:
    path = write(
        tmp_path, {"name": "Shop", "origin": "http://shop.example", "policy": str(policy_file)}
    )
    with pytest.raises(ConfigRefused, match="origin is the site's public https URL"):
        load_config(path)


def test_an_invalid_x_agent_action_is_refused_at_load(tmp_path: Path, policy_file: Path) -> None:
    openapi = {
        "openapi": "3.0.3",
        "paths": {"/api/pay": {"post": {"operationId": "pay", "x-agent-action": "spend"}}},
    }
    (tmp_path / "openapi.json").write_text(json.dumps(openapi), encoding="utf-8")
    path = write(
        tmp_path,
        {
            "name": "Shop",
            "origin": "https://shop.example",
            "policy": str(policy_file),
            "openapi": "openapi.json",
        },
    )
    with pytest.raises(
        ConfigRefused, match="x-agent-action is one of read, write, send, buy, delete, execute"
    ):
        load_config(path)


def test_relative_paths_are_read_from_the_files_folder(tmp_path: Path, policy_file: Path) -> None:
    (tmp_path / "policy-here.yaml").write_text(policy_file.read_text(), encoding="utf-8")
    (tmp_path / "openapi.yaml").write_text(
        yaml.safe_dump({"openapi": "3.1.0", "paths": {"/api/x": {"get": {"operationId": "x"}}}}),
        encoding="utf-8",
    )
    path = write(
        tmp_path,
        {
            "name": "Shop",
            "origin": "https://shop.example/",
            "policy": "policy-here.yaml",
            "openapi": "openapi.yaml",
            "activity_log": "logs/activity.jsonl",
        },
    )
    config = load_config(path)
    assert config.origin == "https://shop.example"
    assert config.policy == str(tmp_path / "policy-here.yaml")
    assert config.activity_log == str(tmp_path / "logs" / "activity.jsonl")
    assert config.openapi_document is not None
    assert [policy.scope for policy in config.policies] == ["organization"]


def test_defaults(make_config) -> None:
    config = make_config(openapi=None)
    assert config.channels.web and config.channels.api and config.channels.mcp
    assert config.api_prefix == "/api"
    assert config.mcp_path == "/mcp"
    assert config.forward_headers == list(DEFAULT_FORWARD_HEADERS)
    assert "authorization" not in config.forward_headers
    assert "cookie" not in config.forward_headers
    assert "ClaudeBot" not in config.crawlers.allow
    assert "Claude-SearchBot" in config.crawlers.allow
    assert config.proxy.trusted_proxies == []
    assert config.proxy.max_body == 25 * 1024 * 1024
    assert config.proxy.max_connections == 100
    assert (config.proxy.timeouts.connect, config.proxy.timeouts.total) == (5.0, 300.0)
    assert config.gate.max_body == 10 * 1024 * 1024
    assert config.gate.max_buffered == 64 * 1024 * 1024


def test_a_root_api_prefix_is_refused(make_config) -> None:
    with pytest.raises(ValidationError, match="would gate every page"):
        make_config(api_prefix="/")


def test_a_crawler_both_allowed_and_denied_is_refused(make_config) -> None:
    with pytest.raises(ValidationError, match="GPTBot under both allow and deny"):
        make_config(crawlers={"allow": ["GPTBot"], "deny": ["GPTBot"]})
