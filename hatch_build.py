# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""Refuse to package agent-server without its console.

The console's page is a JavaScript bundle built by `npm run build` into
`agent_server/static`. It is not in git, so a build from a bare checkout would
ship a proxy whose `--console-port` serves no page: this hook stops that
build and says what to run. An editable install (a developer's checkout) is
let through; the console itself says what is missing when its page is asked for.
"""

from __future__ import annotations

from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

ASSETS = ("console.agent-server.js", "agent-server.css")


class ConsoleBuildHook(BuildHookInterface):
    PLUGIN_NAME = "custom"

    def initialize(self, version: str, build_data: dict) -> None:
        if version == "editable":
            return
        static = Path(self.root) / "agent_server" / "static"
        missing = [name for name in ASSETS if not (static / name).is_file()]
        if missing:
            raise RuntimeError(
                "The console is not built: "
                + ", ".join(str(static / name) for name in missing)
                + " missing. Run `npm install && npm run build` first."
            )
