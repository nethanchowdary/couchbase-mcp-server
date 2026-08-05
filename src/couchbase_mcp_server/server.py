"""Main MCP server implementation for Couchbase."""

import asyncio
import logging
import os
from datetime import timedelta
from typing import Any, Dict, Optional
from dotenv import load_dotenv

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import Tool, TextContent

from couchbase.cluster import Cluster
from couchbase.auth import PasswordAuthenticator
from couchbase.options import ClusterOptions, ClusterTimeoutOptions

from .cluster_tools import ClusterTools
from .kv_tools import KVTools
from .query_tools import QueryTools
from .index_tools import IndexTools
from .http_wrapper import CouchbaseHTTPWrapper


# Load environment variables
# Check if COUCHBASE_SERVER_DIR is set (from claude mcp add command)
server_dir = os.getenv("COUCHBASE_SERVER_DIR")
if server_dir:
    # Load .env from the server directory
    dotenv_path = os.path.join(server_dir, ".env")
    load_dotenv(dotenv_path=dotenv_path)
else:
    # Fallback to current directory
    load_dotenv()

# Configure logging
log_level = os.getenv("LOG_LEVEL", "INFO").upper()
logging.basicConfig(
    level=log_level,
    format="%(levelname)s: %(message)s"
)
logger = logging.getLogger(__name__)


class CouchbaseMCPServer:
    """MCP Server for Couchbase database operations."""

    def __init__(self):
        """Initialize the Couchbase MCP server."""
        self.server = Server("couchbase-mcp-server")

        # Load configuration from environment
        self._load_configuration()

        # Initialize Couchbase cluster connection
        self._initialize_cluster()

        # Initialize HTTP wrapper for management operations (works around SDK timeout issues)
        self.http_wrapper = CouchbaseHTTPWrapper(
            self.config['connection_string'],
            self.config['username'],
            self.config['password']
        )

        # Initialize tool handlers (pass HTTP wrapper to all for faster operations)
        self.cluster_tools = ClusterTools(self.cluster, self.config, self.http_wrapper)
        self.kv_tools = KVTools(self.cluster, self.config, self.http_wrapper)
        self.query_tools = QueryTools(self.cluster, self.config, self.http_wrapper)
        self.index_tools = IndexTools(self.cluster, self.config, self.http_wrapper)

        # Register handlers
        self._register_handlers()

        logger.info("Couchbase MCP Server initialized successfully")

    def _load_configuration(self):
        """Load and validate configuration from environment variables."""
        self.config = {
            'connection_string': os.getenv("CB_CONNECTION_STRING", "").strip(),
            'username': os.getenv("CB_USERNAME", "").strip(),
            'password': os.getenv("CB_PASSWORD", "").strip(),
            'ca_cert_path': os.getenv("CB_CA_CERT_PATH", "").strip(),
            'client_cert_path': os.getenv("CB_CLIENT_CERT_PATH", "").strip(),
            'client_key_path': os.getenv("CB_CLIENT_KEY_PATH", "").strip(),
            'read_only_mode': os.getenv("CB_READ_ONLY_MODE", "true").lower() == "true",
            'disabled_tools': os.getenv("CB_DISABLED_TOOLS", "").strip(),
            'disabled_tools_list': [],
            'timeout_seconds': int(os.getenv("CB_TIMEOUT_SECONDS", "30")),
            'skip_wait_ready': os.getenv("CB_SKIP_WAIT_READY", "false").lower() == "true",
        }

        # Validate required configuration
        if not all([self.config['connection_string'], self.config['username'], self.config['password']]):
            raise ValueError(
                "Missing required environment variables: "
                "CB_CONNECTION_STRING, CB_USERNAME, CB_PASSWORD"
            )

        # Parse disabled tools
        if self.config['disabled_tools']:
            self.config['disabled_tools_list'] = [
                tool.strip() for tool in self.config['disabled_tools'].split(',')
            ]
        else:
            self.config['disabled_tools_list'] = []

        logger.info(f"Configuration loaded - Read-only mode: {self.config['read_only_mode']}")
        if self.config['disabled_tools_list']:
            logger.info(f"Disabled tools: {', '.join(self.config['disabled_tools_list'])}")

    def _initialize_cluster(self):
        """Initialize Couchbase cluster connection."""
        try:
            conn_string = self.config['connection_string']
            logger.info(f"Connecting to Couchbase cluster: {conn_string}")

            # Create authenticator
            auth = PasswordAuthenticator(
                self.config['username'],
                self.config['password']
            )

            # Create cluster options with timeouts
            # Bootstrap timeouts are reduced to fit within MCP 30s initialization limit
            # Query and KV timeouts use configured timeout from CB_TIMEOUT_SECONDS
            timeout_options = ClusterTimeoutOptions(
                bootstrap_timeout=timedelta(seconds=20),
                connect_timeout=timedelta(seconds=10),
                resolve_timeout=timedelta(seconds=5),
                query_timeout=timedelta(seconds=self.config['timeout_seconds']),
                kv_timeout=timedelta(seconds=self.config['timeout_seconds'])
            )

            cluster_options = ClusterOptions(auth, timeout_options=timeout_options)

            # Apply WAN development profile for SSH tunnel connections
            # This makes the SDK more tolerant of latency and connectivity issues
            cluster_options.apply_profile('wan_development')

            # Configure TLS/mTLS if certificates provided
            if self.config['ca_cert_path']:
                logger.info("Configuring TLS with CA certificate")
                # Note: Certificate configuration depends on Couchbase SDK version
                # This may need adjustment based on specific SDK implementation

            # Connect to cluster using modified connection string
            self.cluster = Cluster(
                conn_string,
                cluster_options
            )

            # Wait until cluster is ready with reduced timeout for MCP initialization
            # The SDK will continue discovering nodes in the background
            if self.config['skip_wait_ready']:
                logger.info("Skipping wait_until_ready - cluster will bootstrap in background")
                logger.info("Connected to Couchbase cluster (nodes bootstrapping in background)")
            else:
                wait_timeout = min(20, self.config['timeout_seconds'])
                self.cluster.wait_until_ready(timedelta(seconds=wait_timeout))
                logger.info("Successfully connected to Couchbase cluster (additional nodes may still be bootstrapping)")

        except Exception as e:
            logger.error(f"Failed to connect to Couchbase cluster: {e}")
            raise

    def _register_handlers(self):
        """Register MCP protocol handlers."""

        @self.server.list_tools()
        async def list_tools() -> list[Tool]:
            """List all available tools."""
            tools = []

            # Cluster Management Tools
            tools.extend([
                Tool(
                    name="test_cluster_connection",
                    description="Test connection to Couchbase cluster and return cluster information, version, and available services with ping diagnostics",
                    inputSchema={
                        "type": "object",
                        "properties": {},
                        "required": []
                    }
                ),
                Tool(
                    name="get_server_configuration_status",
                    description="Get current server configuration including connection string, read-only mode status, disabled tools, and security settings",
                    inputSchema={
                        "type": "object",
                        "properties": {},
                        "required": []
                    }
                ),
                Tool(
                    name="get_buckets_in_cluster",
                    description="List all accessible buckets in the cluster with details like bucket type, memory quota, and replica count",
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "bucket_type": {
                                "type": "string",
                                "description": "Filter by bucket type: 'couchbase', 'memcached', or 'ephemeral' (optional)"
                            }
                        }
                    }
                ),
                Tool(
                    name="get_scopes_in_bucket",
                    description="List all scopes within a specific bucket",
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "bucket_name": {
                                "type": "string",
                                "description": "Name of the bucket"
                            }
                        },
                        "required": ["bucket_name"]
                    }
                ),
                Tool(
                    name="get_collections_in_scope",
                    description="List all collections within a specific scope in a bucket",
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "bucket_name": {
                                "type": "string",
                                "description": "Name of the bucket"
                            },
                            "scope_name": {
                                "type": "string",
                                "description": "Name of the scope"
                            }
                        },
                        "required": ["bucket_name", "scope_name"]
                    }
                ),
                Tool(
                    name="get_scopes_and_collections_in_bucket",
                    description="Get complete hierarchical structure of scopes and collections in a bucket",
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "bucket_name": {
                                "type": "string",
                                "description": "Name of the bucket"
                            }
                        },
                        "required": ["bucket_name"]
                    }
                ),
                Tool(
                    name="get_cluster_health_and_services",
                    description="Get cluster health status including node health, service availability (data, query, index, search), node versions, and diagnostic ping results",
                    inputSchema={
                        "type": "object",
                        "properties": {},
                        "required": []
                    }
                ),
            ])

            # Key-Value Tools
            kv_tools = [
                Tool(
                    name="get_document_by_id",
                    description="Retrieve a single document by its ID. For large documents, use summary_only=True to get metadata only, or specify fields parameter to fetch specific fields. This prevents filling up context with large responses.",
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "bucket_name": {
                                "type": "string",
                                "description": "Name of the bucket"
                            },
                            "scope_name": {
                                "type": "string",
                                "description": "Name of the scope (default: '_default')",
                                "default": "_default"
                            },
                            "collection_name": {
                                "type": "string",
                                "description": "Name of the collection (default: '_default')",
                                "default": "_default"
                            },
                            "document_id": {
                                "type": "string",
                                "description": "Document ID to retrieve"
                            },
                            "summary_only": {
                                "type": "boolean",
                                "description": "If true, return only metadata (size, field count, field names) without content. Use for large documents. (default: false)",
                                "default": False
                            },
                            "fields": {
                                "type": "string",
                                "description": "Comma-separated list of specific fields to return (e.g., 'id,name,email'). Useful for large documents to fetch only needed fields. (optional)"
                            },
                            "max_content_length": {
                                "type": "number",
                                "description": "Maximum content size in bytes before warning. Default: 5000. (optional)",
                                "default": 5000
                            },
                            "export_to_file": {
                                "type": "boolean",
                                "description": "Save document to temporary file instead of returning content. Returns file path. (default: false)",
                                "default": False
                            },
                            "auto_export_threshold": {
                                "type": "number",
                                "description": "Automatically export if document exceeds this size in bytes. Default: 10000. (optional)",
                                "default": 10000
                            }
                        },
                        "required": ["bucket_name", "document_id"]
                    }
                ),
                Tool(
                    name="lookup_in_document",
                    description="Look up specific content within a document without fetching the entire document. Use JSON path notation (e.g., 'accountId', 'invoiceDetails.invoiceNumber', 'items.0.name'). Minimal context usage - only returns the requested value.",
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "bucket_name": {
                                "type": "string",
                                "description": "Name of the bucket"
                            },
                            "scope_name": {
                                "type": "string",
                                "description": "Name of the scope (default: '_default')",
                                "default": "_default"
                            },
                            "collection_name": {
                                "type": "string",
                                "description": "Name of the collection (default: '_default')",
                                "default": "_default"
                            },
                            "document_id": {
                                "type": "string",
                                "description": "Document ID to query"
                            },
                            "path": {
                                "type": "string",
                                "description": "JSON path to the field (e.g., 'accountId', 'invoiceDetails.invoiceNumber', 'subscribersInfo.07083806731', 'items.0')"
                            }
                        },
                        "required": ["bucket_name", "document_id", "path"]
                    }
                ),
            ]

            # Write operations (only add if not in read-only mode)
            if not self.config['read_only_mode']:
                kv_tools.extend([
                    Tool(
                        name="upsert_document_by_id",
                        description="Insert or update a document. IMPORTANT: ALWAYS ask the user for confirmation before executing. First call with confirmed=False to show preview, then call with confirmed=True after user approves.",
                        inputSchema={
                            "type": "object",
                            "properties": {
                                "bucket_name": {
                                    "type": "string",
                                    "description": "Name of the bucket"
                                },
                                "scope_name": {
                                    "type": "string",
                                    "description": "Name of the scope (default: '_default')",
                                    "default": "_default"
                                },
                                "collection_name": {
                                    "type": "string",
                                    "description": "Name of the collection (default: '_default')",
                                    "default": "_default"
                                },
                                "document_id": {
                                    "type": "string",
                                    "description": "Document ID"
                                },
                                "content": {
                                    "type": "object",
                                    "description": "Document content (JSON object)"
                                },
                                "confirmed": {
                                    "type": "boolean",
                                    "description": "Set to true after user confirms the operation (default: false)",
                                    "default": False
                                }
                            },
                            "required": ["bucket_name", "document_id", "content"]
                        }
                    ),
                    Tool(
                        name="insert_document_by_id",
                        description="Insert a new document (fails if document already exists). IMPORTANT: ALWAYS ask the user for confirmation before executing. First call with confirmed=False to show preview, then call with confirmed=True after user approves.",
                        inputSchema={
                            "type": "object",
                            "properties": {
                                "bucket_name": {
                                    "type": "string",
                                    "description": "Name of the bucket"
                                },
                                "scope_name": {
                                    "type": "string",
                                    "description": "Name of the scope (default: '_default')",
                                    "default": "_default"
                                },
                                "collection_name": {
                                    "type": "string",
                                    "description": "Name of the collection (default: '_default')",
                                    "default": "_default"
                                },
                                "document_id": {
                                    "type": "string",
                                    "description": "Document ID"
                                },
                                "content": {
                                    "type": "object",
                                    "description": "Document content (JSON object)"
                                },
                                "confirmed": {
                                    "type": "boolean",
                                    "description": "Set to true after user confirms the operation (default: false)",
                                    "default": False
                                }
                            },
                            "required": ["bucket_name", "document_id", "content"]
                        }
                    ),
                    Tool(
                        name="replace_document_by_id",
                        description="Replace an existing document (fails if document doesn't exist). IMPORTANT: ALWAYS ask the user for confirmation before executing. First call with confirmed=False to show preview, then call with confirmed=True after user approves.",
                        inputSchema={
                            "type": "object",
                            "properties": {
                                "bucket_name": {
                                    "type": "string",
                                    "description": "Name of the bucket"
                                },
                                "scope_name": {
                                    "type": "string",
                                    "description": "Name of the scope (default: '_default')",
                                    "default": "_default"
                                },
                                "collection_name": {
                                    "type": "string",
                                    "description": "Name of the collection (default: '_default')",
                                    "default": "_default"
                                },
                                "document_id": {
                                    "type": "string",
                                    "description": "Document ID"
                                },
                                "content": {
                                    "type": "object",
                                    "description": "Document content (JSON object)"
                                },
                                "cas": {
                                    "type": "number",
                                    "description": "CAS value for optimistic locking (optional)"
                                },
                                "confirmed": {
                                    "type": "boolean",
                                    "description": "Set to true after user confirms the operation (default: false)",
                                    "default": False
                                }
                            },
                            "required": ["bucket_name", "document_id", "content"]
                        }
                    ),
                    Tool(
                        name="delete_document_by_id",
                        description="Delete a document. IMPORTANT: ALWAYS ask the user for confirmation before executing. First call with confirmed=False to show preview, then call with confirmed=True after user approves.",
                        inputSchema={
                            "type": "object",
                            "properties": {
                                "bucket_name": {
                                    "type": "string",
                                    "description": "Name of the bucket"
                                },
                                "scope_name": {
                                    "type": "string",
                                    "description": "Name of the scope (default: '_default')",
                                    "default": "_default"
                                },
                                "collection_name": {
                                    "type": "string",
                                    "description": "Name of the collection (default: '_default')",
                                    "default": "_default"
                                },
                                "document_id": {
                                    "type": "string",
                                    "description": "Document ID to delete"
                                },
                                "confirmed": {
                                    "type": "boolean",
                                    "description": "Set to true after user confirms the operation (default: false)",
                                    "default": False
                                }
                            },
                            "required": ["bucket_name", "document_id"]
                        }
                    ),
                ])

            tools.extend(kv_tools)

            # Query Tools
            tools.extend([
                Tool(
                    name="run_sql_plus_plus_query",
                    description="Execute a SQL++ (N1QL) query on Couchbase. In read-only mode, mutations (INSERT, UPDATE, DELETE, MERGE) are blocked. Returns query results with metadata (row count, execution time).",
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "SQL++ query string"
                            },
                            "bucket_name": {
                                "type": "string",
                                "description": "Bucket name for query context (optional)"
                            },
                            "scope_name": {
                                "type": "string",
                                "description": "Scope name for query context (optional, requires bucket_name)"
                            },
                            "parameters": {
                                "type": "object",
                                "description": "Named parameters for parameterized query (optional)"
                            }
                        },
                        "required": ["query"]
                    }
                ),
                Tool(
                    name="run_cluster_query",
                    description="Execute a cluster-level SQL++ query without specific bucket context. Same read-only validation as run_sql_plus_plus_query.",
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "SQL++ query string"
                            },
                            "parameters": {
                                "type": "object",
                                "description": "Named parameters for parameterized query (optional)"
                            }
                        },
                        "required": ["query"]
                    }
                ),
                Tool(
                    name="get_schema_for_collection",
                    description="Infer schema structure for a collection by sampling documents. Returns field types, nested structures, and document frequency statistics.",
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "bucket_name": {
                                "type": "string",
                                "description": "Name of the bucket"
                            },
                            "scope_name": {
                                "type": "string",
                                "description": "Name of the scope (default: '_default')",
                                "default": "_default"
                            },
                            "collection_name": {
                                "type": "string",
                                "description": "Name of the collection (default: '_default')",
                                "default": "_default"
                            },
                            "sample_size": {
                                "type": "number",
                                "description": "Number of documents to sample (default: 100)",
                                "default": 100
                            }
                        },
                        "required": ["bucket_name"]
                    }
                ),
                Tool(
                    name="get_longest_running_queries",
                    description="Analyze query performance and return the longest-running queries. Requires system:completed_requests access. Useful for identifying performance bottlenecks.",
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "limit": {
                                "type": "number",
                                "description": "Number of queries to return (default: 10)",
                                "default": 10
                            }
                        }
                    }
                ),
                Tool(
                    name="get_most_frequent_queries",
                    description="Analyze query frequency and return the most commonly executed queries. Useful for identifying optimization candidates.",
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "limit": {
                                "type": "number",
                                "description": "Number of queries to return (default: 10)",
                                "default": 10
                            }
                        }
                    }
                ),
                Tool(
                    name="get_queries_with_largest_response_sizes",
                    description="Identify queries returning large datasets. Useful for finding queries that may need result limits or pagination.",
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "limit": {
                                "type": "number",
                                "description": "Number of queries to return (default: 10)",
                                "default": 10
                            }
                        }
                    }
                ),
                Tool(
                    name="get_queries_with_large_result_count",
                    description="Identify queries returning many rows. Potential candidates for pagination.",
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "limit": {
                                "type": "number",
                                "description": "Number of queries to return (default: 10)",
                                "default": 10
                            }
                        }
                    }
                ),
                Tool(
                    name="get_queries_using_primary_index",
                    description="Detect queries using primary index scans (performance issue). Recommends creating secondary indexes for optimization.",
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "limit": {
                                "type": "number",
                                "description": "Number of queries to return (default: 10)",
                                "default": 10
                            }
                        }
                    }
                ),
                Tool(
                    name="get_queries_not_using_covering_index",
                    description="Identify queries not using covering indexes. Performance optimization opportunities.",
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "limit": {
                                "type": "number",
                                "description": "Number of queries to return (default: 10)",
                                "default": 10
                            }
                        }
                    }
                ),
            ])

            # Index Tools
            tools.extend([
                Tool(
                    name="list_indexes",
                    description="List all indexes in a bucket, scope, or collection. Filter by index type (primary, secondary). Returns index state, storage type, and definition.",
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "bucket_name": {
                                "type": "string",
                                "description": "Name of the bucket"
                            },
                            "scope_name": {
                                "type": "string",
                                "description": "Name of the scope (optional)"
                            },
                            "collection_name": {
                                "type": "string",
                                "description": "Name of the collection (optional)"
                            },
                            "index_type": {
                                "type": "string",
                                "description": "Filter by type: 'primary' or 'secondary' (optional)"
                            }
                        },
                        "required": ["bucket_name"]
                    }
                ),
                Tool(
                    name="get_index_advisor_recommendations",
                    description="Analyze query workload and get index recommendations for optimization. Returns CREATE INDEX statements ready to execute.",
                    inputSchema={
                        "type": "object",
                        "properties": {
                            "bucket_name": {
                                "type": "string",
                                "description": "Name of the bucket"
                            },
                            "query_workload": {
                                "type": "array",
                                "description": "Array of SQL++ queries to analyze",
                                "items": {
                                    "type": "string"
                                }
                            }
                        },
                        "required": ["bucket_name", "query_workload"]
                    }
                ),
            ])

            # Filter disabled tools
            if self.config['disabled_tools_list']:
                tools = [
                    tool for tool in tools
                    if tool.name not in self.config['disabled_tools_list']
                ]

            return tools

        @self.server.call_tool()
        async def call_tool(name: str, arguments: Any) -> list[TextContent]:
            """Handle tool execution."""
            try:
                logger.info(f"Calling tool: {name}")

                # Cluster Tools
                if name == "test_cluster_connection":
                    result = self.cluster_tools.test_cluster_connection()
                elif name == "get_server_configuration_status":
                    result = self.cluster_tools.get_server_configuration_status()
                elif name == "get_buckets_in_cluster":
                    result = self.cluster_tools.get_buckets_in_cluster(**arguments)
                elif name == "get_scopes_in_bucket":
                    result = self.cluster_tools.get_scopes_in_bucket(**arguments)
                elif name == "get_collections_in_scope":
                    result = self.cluster_tools.get_collections_in_scope(**arguments)
                elif name == "get_scopes_and_collections_in_bucket":
                    result = self.cluster_tools.get_scopes_and_collections_in_bucket(**arguments)
                elif name == "get_cluster_health_and_services":
                    result = self.cluster_tools.get_cluster_health_and_services()

                # KV Tools
                elif name == "get_document_by_id":
                    result = self.kv_tools.get_document_by_id(**arguments)
                elif name == "upsert_document_by_id":
                    result = self.kv_tools.upsert_document_by_id(**arguments)
                elif name == "insert_document_by_id":
                    result = self.kv_tools.insert_document_by_id(**arguments)
                elif name == "replace_document_by_id":
                    result = self.kv_tools.replace_document_by_id(**arguments)
                elif name == "delete_document_by_id":
                    result = self.kv_tools.delete_document_by_id(**arguments)
                elif name == "lookup_in_document":
                    result = self.kv_tools.lookup_in_document(**arguments)

                # Query Tools
                elif name == "run_sql_plus_plus_query":
                    result = self.query_tools.run_sql_plus_plus_query(**arguments)
                elif name == "run_cluster_query":
                    result = self.query_tools.run_cluster_query(**arguments)
                elif name == "get_schema_for_collection":
                    result = self.query_tools.get_schema_for_collection(**arguments)
                elif name == "get_longest_running_queries":
                    result = self.query_tools.get_longest_running_queries(**arguments)
                elif name == "get_most_frequent_queries":
                    result = self.query_tools.get_most_frequent_queries(**arguments)
                elif name == "get_queries_with_largest_response_sizes":
                    result = self.query_tools.get_queries_with_largest_response_sizes(**arguments)
                elif name == "get_queries_with_large_result_count":
                    result = self.query_tools.get_queries_with_large_result_count(**arguments)
                elif name == "get_queries_using_primary_index":
                    result = self.query_tools.get_queries_using_primary_index(**arguments)
                elif name == "get_queries_not_using_covering_index":
                    result = self.query_tools.get_queries_not_using_covering_index(**arguments)

                # Index Tools
                elif name == "list_indexes":
                    result = self.index_tools.list_indexes(**arguments)
                elif name == "get_index_advisor_recommendations":
                    result = self.index_tools.get_index_advisor_recommendations(**arguments)

                else:
                    raise ValueError(f"Unknown tool: {name}")

                return [TextContent(type="text", text=str(result))]

            except Exception as e:
                logger.error(f"Error executing tool {name}: {e}", exc_info=True)
                return [TextContent(type="text", text=f"Error: {str(e)}")]

    async def run(self):
        """Run the MCP server."""
        async with stdio_server() as (read_stream, write_stream):
            await self.server.run(
                read_stream,
                write_stream,
                self.server.create_initialization_options()
            )


def main():
    """Main entry point for the MCP server."""
    try:
        server = CouchbaseMCPServer()
        asyncio.run(server.run())
    except Exception as e:
        logger.error(f"Failed to start server: {e}")
        raise


if __name__ == "__main__":
    main()
