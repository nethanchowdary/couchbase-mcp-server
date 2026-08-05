#!/bin/bash
# Wrapper script to run Couchbase MCP server with virtual environment
cd "$(dirname "$0")"
source .venv/bin/activate
exec python -m couchbase_mcp_server.server
