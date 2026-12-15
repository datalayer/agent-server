# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

# The Agent Server as a proxy in front of a site. Mount the configuration
# (agent-server.yaml, its policy and OpenAPI files) and name it:
#
#   docker run -p 8770:8770 -v $PWD/site:/config \
#     -e AGENT_SERVER_CONFIG=/config/agent-server.yaml datalayer/agent-server

# The console's bundle: a wheel is refused without it (hatch_build.py).
FROM node:22-slim AS console

WORKDIR /build
COPY package.json tsconfig.json vite.console.config.ts ./
COPY src/ src/
RUN npm install && npm run build

FROM python:3.10-slim

WORKDIR /app

COPY pyproject.toml pyproject.toml
COPY LICENSE LICENSE
COPY README.md README.md
# The directory itself, not its entries: `agent_server/*` would flatten the subpackages.
COPY agent_server/ agent_server/
COPY hatch_build.py hatch_build.py
COPY --from=console /build/agent_server/static/ agent_server/static/

RUN pip install --no-cache-dir .

ENV AGENT_SERVER_CONFIG=/config/agent-server.yaml

EXPOSE 8770

# --no-proxy-headers: the proxy decides whose X-Forwarded-* to believe (proxy.trusted_proxies).
CMD ["uvicorn", "--factory", "agent_server.site.proxy:app_from_env", "--host", "0.0.0.0", "--port", "8770", "--no-proxy-headers"]
