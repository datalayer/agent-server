# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""The console's page: the server's state as JSON in the HTML, and the bundle that draws it."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

#: Where `npm run build` writes the bundle (not in git).
STATIC = Path(__file__).resolve().parent.parent / "static"
BUNDLE = "console.agent-server.js"
STYLES = "agent-server.css"

NOT_BUILT = (
    "The console is not built here ({missing} is missing). From a checkout, run "
    "`npm install && npm run build` in the agent-server folder. The console's JSON routes "
    "under /api answer without it."
)

CONSOLE_PAGE = """<!DOCTYPE html>
<html lang="en">
  <head>
    <meta charset="UTF-8"/>
    <meta name="viewport" content="width=device-width, initial-scale=1"/>
    <meta name="referrer" content="no-referrer"/>
    <title>__TITLE__</title>
    <script id="agent-server-console-data" type="application/json">
      __AGENT_SERVER_JSON__
    </script>
    <link rel="stylesheet" href="/static/__STYLES__" />
    <script>
      globalThis.process = globalThis.process || { env: { NODE_ENV: 'production' } };
    </script>
    <script defer src="/static/__BUNDLE__"></script>
  </head>
  <body>
    <div id="root"></div>
  </body>
</html>"""


def bundle_built(static: Path = STATIC) -> bool:
    return (static / BUNDLE).is_file()


def not_built_sentence(static: Path = STATIC) -> str:
    return NOT_BUILT.format(missing=static / BUNDLE)


def console_page(data: dict[str, Any], title: str) -> str:
    """The page, the state injected where the bundle reads it."""
    # "</" never appears raw in the script element, whatever a configuration says.
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    escaped = title.replace("&", "&amp;").replace("<", "&lt;")
    return (
        CONSOLE_PAGE.replace("__TITLE__", escaped)
        .replace("__STYLES__", STYLES)
        .replace("__BUNDLE__", BUNDLE)
        .replace("__AGENT_SERVER_JSON__", payload)
    )
