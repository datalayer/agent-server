# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""The Agent Server's commands: ``agent-server …`` and ``agent server …``.

The same commands under three names: the ``agent-server`` script, ``agent
server …`` in the ``agent`` CLI, and ``datalayer agent-server …`` (or
``reactor agent-server …``) where those CLIs are installed::

    agent-server proxy --config agent-server.yaml [--host 0.0.0.0] [--port 8770]
                       [--console-port 8771 [--console-host 127.0.0.1] [--console-token …]]
    agent-server site check --config agent-server.yaml
    agent-server --version

Imports beyond Typer wait for the command that needs them: a host CLI loads
this module to list its commands, and its start-up stays fast.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Optional

import typer
from reactor.cli import Typer

from agent_server.__version__ import __version__

app = Typer(
    name="agent-server",
    help=(
        "Agent Server: put agent addresses (llms.txt, an MCP endpoint, the OpenAPI "
        "description, Markdown pages) and a policy Gate in front of your website and API. "
        "The same commands run as `agent-server …` and `agent server …`."
    ),
    short_help="Put an agent server in front of your website and API.",
    no_args_is_help=True,
    # A crash never prints the values a command held (a key, a token).
    pretty_exceptions_show_locals=False,
)

site_app = Typer(
    name="site",
    help="Read an agent-server.yaml and say what it serves.",
    no_args_is_help=True,
    # A crash never prints the values a command held (a key, a token).
    pretty_exceptions_show_locals=False,
)
app.add_typer(site_app)


def _version(value: bool) -> None:
    if value:
        typer.echo(__version__)
        raise typer.Exit()


@app.callback()
def _main(
    version: Optional[bool] = typer.Option(
        None, "--version", callback=_version, is_eager=True, help="Print the version and exit."
    ),
) -> None:
    """Agent Server: put agent addresses and a policy Gate in front of your website and API.

    The same commands run as `agent-server …` and `agent server …`.
    """


def _load(config: Path):
    from agent_server.site.config import ConfigRefused, load_config

    try:
        return load_config(config)
    except ConfigRefused as refused:
        typer.echo(str(refused), err=True)
        raise typer.Exit(1) from None


@app.command()
def proxy(
    config: Path = typer.Option(..., "--config", "-c", help="The agent-server.yaml to read."),
    host: str = typer.Option("0.0.0.0", help="Bind address."),  # noqa: S104 - a proxy listens for the site's visitors
    port: int = typer.Option(8770, help="Port number."),
    console_port: Optional[int] = typer.Option(
        None, help="Serve the console on this port, beside the proxy. Without it, no console."
    ),
    console_host: str = typer.Option("127.0.0.1", help="The console's bind address."),
    console_token: Optional[str] = typer.Option(
        None,
        envvar="AGENT_SERVER_CONSOLE_TOKEN",
        help="The token every console request carries; required off this machine.",
    ),
) -> None:
    """Run the Agent Server as a proxy in front of the configuration's upstream site.

    `agent-server proxy --config agent-server.yaml`, or `agent server proxy --config …`.
    """
    from agent_server.site.config import ConfigRefused
    from agent_server.site.console import create_console_app, is_loopback
    from agent_server.site.gate import gate_from_config
    from agent_server.site.proxy import create_proxy_app
    from agent_server.site.report import reporter_from_config

    local = is_loopback(console_host)
    if console_port is not None and not local and not console_token:
        typer.echo(
            f"The console on {console_host} would be reachable from other machines: give it "
            "--console-token (or AGENT_SERVER_CONSOLE_TOKEN), or bind it to 127.0.0.1.",
            err=True,
        )
        raise typer.Exit(2)
    loaded = _load(config)
    gate = gate_from_config(loaded)
    reporter = reporter_from_config(loaded)
    try:
        application = create_proxy_app(loaded, gate=gate, reporter=reporter)
    except ConfigRefused as refused:
        typer.echo(f"{config}: {refused}", err=True)
        raise typer.Exit(1) from None
    typer.echo(f"Agent Server for {loaded.origin} in front of {loaded.upstream}, on {host}:{port}")
    if reporter is not None:
        typer.echo(f"Reporting what agents do to {reporter.host}")
    apps = [(application, host, port)]
    if console_port is not None:
        console = create_console_app(
            loaded, gate, token=console_token or None, local_only=local, reporter=reporter
        )
        apps.append((console, console_host, console_port))
        shown = "localhost" if local else console_host
        typer.echo(f"Console on http://{shown}:{console_port}/ (never on the public site)")
        if not local:
            typer.echo(
                f"The console listens on {console_host}: other machines can reach it. Every "
                "request needs the token, and whoever has it can grant approvals. It speaks "
                "plain HTTP: put TLS in front of it.",
                err=True,
            )
    asyncio.run(_serve(apps))


async def _serve(apps: list) -> None:
    """Every app on its own uvicorn server, in this one event loop; one stopping stops all."""
    import uvicorn

    # proxy_headers off: the caller's address is the connection's, and the proxy alone
    # decides whose X-Forwarded-* to believe (`proxy.trusted_proxies`).
    servers = [
        uvicorn.Server(uvicorn.Config(app, host=host, port=port, proxy_headers=False))
        for app, host, port in apps
    ]

    async def run(server: uvicorn.Server) -> None:
        try:
            await server.serve()
        finally:
            for other in servers:
                other.should_exit = True

    await asyncio.gather(*(run(server) for server in servers))


@site_app.command("check")
def site_check(
    config: Path = typer.Option(..., "--config", "-c", help="The agent-server.yaml to read."),
) -> None:
    """Say which documents and tools a configuration yields, or why it is refused.

    `agent-server site check --config agent-server.yaml`, or `agent server site check …`.
    """
    from agent_server.site.discovery import served_documents
    from agent_server.site.openapi import toolset

    loaded = _load(config)
    channels = [name for name in ("web", "api", "mcp") if getattr(loaded.channels, name)]
    typer.echo(f"{loaded.name} at {loaded.origin}")
    typer.echo(f"  upstream: {loaded.upstream or '(none: middleware only)'}")
    scopes = ", ".join(policy.scope for policy in loaded.policies)
    typer.echo(f"  policy: {loaded.policy} ({scopes})")
    typer.echo(f"  channels: {', '.join(channels) or 'none'}")
    typer.echo("  documents:")
    for path in served_documents(loaded):
        typer.echo(f"    {loaded.origin}{path}")
    if loaded.channels.api:
        typer.echo(f"  gated: every request under {loaded.origin}{loaded.api_prefix}")
    typer.echo(
        "  markdown: "
        + (
            f"pages served as Markdown to agents that ask (up to {loaded.markdown_max_html} "
            "bytes of HTML)"
            if loaded.markdown
            else "off"
        )
    )
    if loaded.markdown_pages:
        typer.echo(
            f"  markdown written by you: {', '.join(sorted(loaded.markdown_pages))} "
            "(sent in place of the conversion)"
        )
    crawlers = loaded.crawlers
    denied = ", ".join(crawlers.deny) or "none"
    typer.echo(
        f"  crawlers: {len(crawlers.allow)} let in; denied: {denied} "
        + ("(refused with 403)" if crawlers.enforce else "(asked by robots.txt, not refused)")
    )
    typer.echo(f"  verification: {_verification_line(loaded)}")
    typer.echo(f"  enrichment: {_enrichment_line(loaded)}")
    proxy = loaded.proxy
    if loaded.upstream is not None:
        trusted = ", ".join(proxy.trusted_proxies) or "none (X-Forwarded-* from callers replaced)"
        typer.echo(
            f"  proxy: bodies up to {proxy.max_body} bytes, {proxy.max_connections} connections, "
            f"{proxy.timeouts.total:g} s a request; trusted proxies: {trusted}"
        )
    typer.echo(
        "  console: only with proxy --console-port, on 127.0.0.1 unless --console-host "
        "names another address, which needs --console-token"
    )
    if loaded.report is None:
        typer.echo("  reporting: off")
    else:
        # The host only, and whether the key is there: never the key.
        typer.echo(
            f"  reporting: to {loaded.report.host}, site key present in {loaded.report.key_env}"
        )
    if loaded.channels.mcp:
        operations = toolset(loaded.openapi_document, loaded.api_prefix)
        typer.echo(f"  mcp: {loaded.origin}{loaded.mcp_path}, {len(operations)} tool(s)")
        for name, operation in operations.items():
            typer.echo(
                f"    {name}  {operation.method} {operation.path}  [{operation.action_class}]"
            )


def _verification_line(loaded) -> str:
    """Verification in one line: off, or what is checked and what an impersonator is answered."""
    verification = loaded.verification
    if not verification.enabled:
        return "off"
    if loaded.report is None and not verification.refuse_impersonators:
        return "not run (nothing reads it: no reporting, impersonators not refused)"
    answered = "refused with 403" if verification.refuse_impersonators else "served and reported"
    return (
        "agents checked by signature, published addresses and reverse DNS "
        f"(at most {verification.timeout:g} s a request); impersonators {answered}"
    )


def _enrichment_line(loaded) -> str:
    """Agent enrichment in one line: off, or which agent's tag is added to which pages."""
    enrichment = loaded.enrichment
    if not enrichment.enabled:
        return "off"
    pages = ", ".join(enrichment.paths.include)
    if enrichment.paths.exclude:
        pages += f" except {', '.join(enrichment.paths.exclude)}"
    who = "people and agents" if enrichment.agents else "people's browsers only"
    agent = f"agent {enrichment.agent}" if enrichment.agent else "the configured tag"
    return (
        f"on, {agent} added before </body> of the pages {pages}; {who}; pages whose "
        f"Content-Security-Policy stops the tag: {enrichment.csp}"
    )


def main() -> None:
    """CLI entry point."""
    app()


if __name__ == "__main__":
    main()
