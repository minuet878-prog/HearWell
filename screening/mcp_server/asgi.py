"""Serve the Tingpal MCP tools over HTTP."""

import os

from mcp.server.transport_security import TransportSecuritySettings
from starlette.datastructures import MutableHeaders
from starlette.middleware.cors import CORSMiddleware

from screening.mcp_server.server import mcp
from screening.mcp_server.tools import get_site_url

MCP_PATH = "/mcp"
LOCAL_HOSTS = "127.0.0.1,127.0.0.1:*,localhost,localhost:*"


class MCPEndpointHeaders:
    def __init__(self, app, origins):
        self.app = app
        self.browser_app = CORSMiddleware(
            app,
            allow_origins=origins,
            allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
            allow_headers=["Mcp-Protocol-Version", "Mcp-Session-Id"],
            expose_headers=["Mcp-Session-Id"],
        )

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] != MCP_PATH:
            await self.app(scope, receive, send)
            return

        async def send_with_noindex(message):
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["X-Robots-Tag"] = "noindex"
            await send(message)

        await self.browser_app(scope, receive, send_with_noindex)


def create_app():
    hosts = [value.strip() for value in os.environ.get("ALLOWED_HOSTS", LOCAL_HOSTS).split(",")]
    extra_origins = os.environ.get("MCP_ALLOWED_ORIGINS", "").split(",")
    origins = [get_site_url(), *(value.strip() for value in extra_origins if value.strip())]
    app = mcp.streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            allowed_hosts=[host for host in hosts if host],
            allowed_origins=origins,
        ),
    )
    app.add_middleware(MCPEndpointHeaders, origins=origins)
    return app


app = create_app()
