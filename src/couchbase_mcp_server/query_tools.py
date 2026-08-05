"""Query operation tool implementations for the Couchbase MCP server."""

import json
import logging
import os
import tempfile
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from couchbase.cluster import Cluster
from couchbase.exceptions import CouchbaseException
from couchbase.options import QueryOptions


class QueryTools:
    """Handles all SQL++ query operations."""

    def __init__(self, cluster: Cluster, config: Dict[str, Any], http_wrapper=None):
        """Initialize query tools with a cluster instance and configuration.

        Args:
            cluster: Couchbase cluster instance
            config: Server configuration dictionary
            http_wrapper: Optional HTTP wrapper for faster query execution
        """
        self.cluster = cluster
        self.config = config
        self.http_wrapper = http_wrapper
        self.logger = logging.getLogger(__name__)

        # Setup export directory for large results in temp directory
        self.export_dir = os.path.join(tempfile.gettempdir(), 'couchbase_mcp_query_exports')
        os.makedirs(self.export_dir, exist_ok=True)

    def _validate_query_read_only(self, query: str) -> tuple[bool, Optional[str]]:
        """
        Validate if query is read-only (no mutations).

        Args:
            query: SQL++ query string

        Returns:
            Tuple of (is_valid, error_message)
        """
        if not self.config['read_only_mode']:
            return True, None

        # Keywords that indicate write operations
        mutation_keywords = [
            'INSERT', 'UPDATE', 'DELETE', 'MERGE', 'UPSERT',
            'CREATE', 'DROP', 'ALTER', 'BUILD', 'GRANT', 'REVOKE'
        ]

        query_upper = query.upper()

        for keyword in mutation_keywords:
            if keyword in query_upper:
                return False, f'Query contains {keyword} operation which is not allowed in read-only mode'

        return True, None

    def _handle_large_query_result(
        self,
        rows: List[Dict[str, Any]],
        execution_time: float,
        metrics_data: Dict[str, Any],
        max_content_length: int,
        export_to_file: bool,
        auto_export_threshold: int,
        query_type: str = "query"
    ) -> Dict[str, Any]:
        """Handle large query results with truncation or export options.

        Args:
            rows: Query result rows
            execution_time: Query execution time in seconds
            metrics_data: Query metrics
            max_content_length: Maximum string length before truncation
            export_to_file: If True, save to file
            auto_export_threshold: Auto-export threshold in bytes
            query_type: Type of query for filename

        Returns:
            Dictionary with results or export info
        """
        # Calculate result size
        result_str = json.dumps(rows, indent=2)
        result_size = len(result_str)
        is_large = result_size > max_content_length
        should_auto_export = result_size > auto_export_threshold

        # Export to file if requested or auto-export for large results
        if export_to_file or should_auto_export:
            timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
            filename = f"{timestamp}_{query_type}_results.json"
            filepath = os.path.join(self.export_dir, filename)

            # Write to file
            with open(filepath, 'w') as f:
                json.dump({'rows': rows, 'row_count': len(rows), 'metrics': metrics_data}, f, indent=2)

            # Generate preview (first 500 chars)
            preview = result_str[:500] + '...' if len(result_str) > 500 else result_str

            return {
                'success': True,
                'exported_to_file': True,
                'file_path': filepath,
                'row_count': len(rows),
                'result_size_bytes': result_size,
                'execution_time_seconds': round(execution_time, 3),
                'preview': preview,
                'metrics': metrics_data,
                'message': f'Results exported to file: {filepath} ({len(rows)} rows, {result_size} bytes)',
                'note': 'Full results saved to file due to large size'
            }

        # Truncate if large but below auto-export threshold
        if is_large:
            truncated_str = result_str[:max_content_length]
            return {
                'success': True,
                'row_count': len(rows),
                'rows': f"[TRUNCATED - {result_size} bytes]\n{truncated_str}",
                'truncated': True,
                'result_size_bytes': result_size,
                'execution_time_seconds': round(execution_time, 3),
                'metrics': metrics_data,
                'message': f'Query executed successfully - TRUNCATED ({result_size} bytes → {max_content_length} bytes)',
                'warning': f'Results truncated at {max_content_length} bytes to avoid token limits',
                'suggestion': 'Use export_to_file=True or reduce result size with LIMIT clause'
            }

        # Normal response
        return {
            'success': True,
            'row_count': len(rows),
            'rows': rows,
            'execution_time_seconds': round(execution_time, 3),
            'metrics': metrics_data,
            'message': f'Query executed successfully ({len(rows)} rows in {round(execution_time, 3)}s)'
        }

    def _handle_large_schema_result(
        self,
        schema: Dict[str, Any],
        bucket_name: str,
        scope_name: str,
        collection_name: str,
        documents_sampled: int,
        max_content_length: int,
        export_to_file: bool,
        auto_export_threshold: int
    ) -> Dict[str, Any]:
        """Handle large schema results with truncation or export options.

        Args:
            schema: Inferred schema dictionary
            bucket_name: Bucket name
            scope_name: Scope name
            collection_name: Collection name
            documents_sampled: Number of documents sampled
            max_content_length: Maximum string length before truncation
            export_to_file: If True, save to file
            auto_export_threshold: Auto-export threshold in bytes

        Returns:
            Dictionary with schema or export info
        """
        # Calculate schema size
        schema_str = json.dumps(schema, indent=2)
        schema_size = len(schema_str)
        is_large = schema_size > max_content_length
        should_auto_export = schema_size > auto_export_threshold

        # Export to file if requested or auto-export for large schema
        if export_to_file or should_auto_export:
            timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
            safe_collection = collection_name.replace('/', '_').replace(':', '_')
            filename = f"{timestamp}_{bucket_name}_{scope_name}_{safe_collection}_schema.json"
            filepath = os.path.join(self.export_dir, filename)

            # Write to file
            with open(filepath, 'w') as f:
                json.dump({
                    'bucket': bucket_name,
                    'scope': scope_name,
                    'collection': collection_name,
                    'documents_sampled': documents_sampled,
                    'field_count': len(schema),
                    'schema': schema
                }, f, indent=2)

            # Generate preview (first 500 chars of schema)
            preview = schema_str[:500] + '...' if len(schema_str) > 500 else schema_str

            return {
                'success': True,
                'exported_to_file': True,
                'file_path': filepath,
                'bucket': bucket_name,
                'scope': scope_name,
                'collection': collection_name,
                'documents_sampled': documents_sampled,
                'field_count': len(schema),
                'schema_size_bytes': schema_size,
                'preview': preview,
                'message': f'Schema exported to file: {filepath} ({len(schema)} fields, {schema_size} bytes)',
                'note': 'Full schema saved to file due to large size'
            }

        # Truncate if large but below auto-export threshold
        if is_large:
            truncated_str = schema_str[:max_content_length]
            return {
                'success': True,
                'bucket': bucket_name,
                'scope': scope_name,
                'collection': collection_name,
                'documents_sampled': documents_sampled,
                'field_count': len(schema),
                'schema': f"[TRUNCATED - {schema_size} bytes]\n{truncated_str}",
                'truncated': True,
                'schema_size_bytes': schema_size,
                'message': f'Schema inferred and TRUNCATED ({len(schema)} fields, {schema_size} bytes → {max_content_length} bytes)',
                'warning': f'Schema truncated at {max_content_length} bytes to avoid token limits',
                'suggestion': 'Use export_to_file=True to get full schema'
            }

        # Normal response
        return {
            'success': True,
            'bucket': bucket_name,
            'scope': scope_name,
            'collection': collection_name,
            'documents_sampled': documents_sampled,
            'field_count': len(schema),
            'schema': schema,
            'message': f'Schema inferred from {documents_sampled} documents ({len(schema)} fields)'
        }

    def run_sql_plus_plus_query(
        self,
        query: str,
        bucket_name: Optional[str] = None,
        scope_name: Optional[str] = None,
        parameters: Optional[Dict[str, Any]] = None,
        max_content_length: int = 5000,
        export_to_file: bool = False,
        auto_export_threshold: int = 8000
    ) -> Dict[str, Any]:
        """
        Execute a SQL++ (N1QL) query on Couchbase.

        Args:
            query: SQL++ query string
            bucket_name: Bucket name for query context (optional)
            scope_name: Scope name for query context (optional, requires bucket_name)
            parameters: Named parameters for parameterized query (optional)
            max_content_length: Maximum string length before truncation (default: 5000 chars)
            export_to_file: If True, save results to file (default: False)
            auto_export_threshold: Auto-export if results exceed this size in bytes (default: 8000)

        Returns:
            Dictionary containing query results and metadata
        """
        try:
            self.logger.info(f"Executing SQL++ query")

            # Validate read-only mode
            is_valid, error_msg = self._validate_query_read_only(query)
            if not is_valid:
                return {
                    'success': False,
                    'error': error_msg,
                    'message': 'Query blocked by read-only mode'
                }

            # Build query options with configured timeout
            sdk_timeout = self.config.get('timeout_seconds', 120)
            query_opts = QueryOptions(timeout=timedelta(seconds=sdk_timeout))
            if parameters:
                query_opts = QueryOptions(named_parameters=parameters, timeout=timedelta(seconds=sdk_timeout))

            # Set query context if bucket/scope provided
            if bucket_name:
                if scope_name:
                    query_opts = QueryOptions(
                        query_context=f'`{bucket_name}`.`{scope_name}`',
                        named_parameters=parameters or {},
                        timeout=timedelta(seconds=sdk_timeout)
                    )
                else:
                    query_opts = QueryOptions(
                        query_context=f'`{bucket_name}`',
                        named_parameters=parameters or {},
                        timeout=timedelta(seconds=sdk_timeout)
                    )

            # Execute query using HTTP wrapper if available 
            start_time = time.time()

            if self.http_wrapper:
                try:
                    self.logger.debug("Using HTTP wrapper for query execution")

                    # Build query parameters for HTTP
                    query_params = {}
                    if parameters:
                        # Convert named parameters to positional args for HTTP API
                        for key, value in parameters.items():
                            query_params[f'${key}'] = value

                    # NOTE: query_context is NOT supported by HTTP Query Service API
                    # Queries must be fully qualified (bucket.scope.collection)
                    # query_context is only used by SDK below

                    # Use config timeout for HTTP wrapper (with 30s buffer for SDK fallback)
                    http_timeout = max(75, self.config.get('timeout_seconds', 120) - 30)
                    http_result = self.http_wrapper.execute_query(query, timeout=http_timeout, **query_params)
                    execution_time = time.time() - start_time

                    if http_result.get('status') == 'success':
                        rows = http_result.get('results', [])
                        metrics = http_result.get('metrics', {})

                        # Apply large result handling
                        return self._handle_large_query_result(
                            rows, execution_time, metrics,
                            max_content_length, export_to_file, auto_export_threshold,
                            query_type="sql_query"
                        )
                    else:
                        # HTTP query failed, fall back to SDK
                        self.logger.debug(f"HTTP query failed: {http_result.get('errors')}, falling back to SDK")
                except Exception as e:
                    # HTTP wrapper failed (connection error, timeout, etc), fall back to SDK
                    self.logger.debug(f"HTTP wrapper failed ({e}), falling back to SDK")

            # Fallback to SDK
            self.logger.debug("Using SDK for query execution")
            result = self.cluster.query(query, query_opts)
            rows = list(result.rows())
            execution_time = time.time() - start_time

            # Get metadata
            metadata = result.metadata()
            metrics_data = {}

            if metadata and hasattr(metadata, 'metrics') and metadata.metrics():
                try:
                    metrics_obj = metadata.metrics()
                    metrics_data = {
                        'elapsed_time': getattr(metrics_obj, 'elapsed_time', None),
                        'execution_time': getattr(metrics_obj, 'execution_time', None),
                        'result_count': getattr(metrics_obj, 'result_count', None),
                        'result_size': getattr(metrics_obj, 'result_size', None),
                    }
                except:
                    pass

            # Apply large result handling
            return self._handle_large_query_result(
                rows, execution_time, metrics_data if metrics_data else {},
                max_content_length, export_to_file, auto_export_threshold,
                query_type="sql_query"
            )

        except CouchbaseException as e:
            self.logger.error(f"Error executing query: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__,
                'message': 'Query execution failed'
            }
        except Exception as e:
            self.logger.error(f"Unexpected error: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__
            }

    def run_cluster_query(
        self,
        query: str,
        parameters: Optional[Dict[str, Any]] = None,
        max_content_length: int = 5000,
        export_to_file: bool = False,
        auto_export_threshold: int = 8000
    ) -> Dict[str, Any]:
        """
        Execute a cluster-level SQL++ query without specific bucket context.

        Args:
            query: SQL++ query string
            parameters: Named parameters for parameterized query (optional)
            max_content_length: Maximum string length before truncation (default: 5000 chars)
            export_to_file: If True, save results to file (default: False)
            auto_export_threshold: Auto-export if results exceed this size in bytes (default: 8000)

        Returns:
            Dictionary containing query results and metadata
        """
        try:
            self.logger.info("Executing cluster-level SQL++ query")

            # Validate read-only mode
            is_valid, error_msg = self._validate_query_read_only(query)
            if not is_valid:
                return {
                    'success': False,
                    'error': error_msg,
                    'message': 'Query blocked by read-only mode'
                }

            # Use HTTP wrapper if available 
            if self.http_wrapper:
                try:
                    self.logger.debug("Using HTTP wrapper for cluster query")
                    query_params = {}
                    if parameters:
                        for key, value in parameters.items():
                            query_params[f'${key}'] = value

                    start_time = time.time()
                    # Use config timeout for HTTP wrapper (with 30s buffer for SDK fallback)
                    http_timeout = max(75, self.config.get('timeout_seconds', 120) - 30)
                    http_result = self.http_wrapper.execute_query(query, timeout=http_timeout, **query_params)
                    execution_time = time.time() - start_time

                    if http_result.get('status') == 'success':
                        rows = http_result.get('results', [])
                        metrics_data = http_result.get('metrics', {})

                        # Apply large result handling
                        return self._handle_large_query_result(
                            rows, execution_time, metrics_data,
                            max_content_length, export_to_file, auto_export_threshold,
                            query_type="cluster"
                        )
                    else:
                        # HTTP query failed, fall back to SDK
                        self.logger.debug(f"HTTP query failed: {http_result.get('errors')}, falling back to SDK")
                except Exception as e:
                    self.logger.debug(f"HTTP wrapper failed ({e}), falling back to SDK")

            # Fallback to SDK
            self.logger.debug("Using SDK for cluster query")
            # Build query options with configured timeout
            sdk_timeout = self.config.get('timeout_seconds', 120)
            query_opts = QueryOptions(timeout=timedelta(seconds=sdk_timeout))
            if parameters:
                query_opts = QueryOptions(named_parameters=parameters, timeout=timedelta(seconds=sdk_timeout))

            # Execute query
            start_time = time.time()
            result = self.cluster.query(query, query_opts)
            rows = list(result.rows())
            execution_time = time.time() - start_time

            # Get metadata
            metadata = result.metadata()
            metrics_data = {}

            if metadata and hasattr(metadata, 'metrics') and metadata.metrics():
                try:
                    metrics_obj = metadata.metrics()
                    metrics_data = {
                        'elapsed_time': getattr(metrics_obj, 'elapsed_time', None),
                        'execution_time': getattr(metrics_obj, 'execution_time', None),
                        'result_count': getattr(metrics_obj, 'result_count', None),
                        'result_size': getattr(metrics_obj, 'result_size', None),
                    }
                except:
                    pass

            # Apply large result handling
            return self._handle_large_query_result(
                rows, execution_time, metrics_data,
                max_content_length, export_to_file, auto_export_threshold,
                query_type="cluster"
            )

        except CouchbaseException as e:
            self.logger.error(f"Error executing cluster query: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__,
                'message': 'Query execution failed'
            }
        except Exception as e:
            self.logger.error(f"Unexpected error: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__
            }

    def get_schema_for_collection(
        self,
        bucket_name: str,
        scope_name: str = "_default",
        collection_name: str = "_default",
        sample_size: int = 100,
        max_content_length: int = 5000,
        export_to_file: bool = False,
        auto_export_threshold: int = 8000
    ) -> Dict[str, Any]:
        """
        Infer schema structure for a collection by sampling documents.

        Args:
            bucket_name: Name of the bucket
            scope_name: Name of the scope (default: '_default')
            collection_name: Name of the collection (default: '_default')
            sample_size: Number of documents to sample (default: 100)
            max_content_length: Maximum string length before truncation (default: 5000 chars)
            export_to_file: If True, save schema to file (default: False)
            auto_export_threshold: Auto-export if schema exceeds this size in bytes (default: 8000)

        Returns:
            Dictionary containing inferred schema and field statistics
        """
        try:
            self.logger.info(
                f"Inferring schema for: {bucket_name}.{scope_name}.{collection_name}"
            )

            # Query to sample documents and infer types
            query = f"""
            SELECT
                OBJECT_NAMES(t) AS fields,
                t AS sample_doc
            FROM `{bucket_name}`.`{scope_name}`.`{collection_name}` t
            LIMIT {sample_size}
            """

            # Use HTTP wrapper if available 
            if self.http_wrapper:
                try:
                    self.logger.debug("Using HTTP wrapper for schema query")
                    # Use config timeout for HTTP wrapper (with 30s buffer for SDK fallback)
                    http_timeout = max(75, self.config.get('timeout_seconds', 120) - 30)
                    http_result = self.http_wrapper.execute_query(query, timeout=http_timeout)

                    if http_result.get('status') == 'success':
                        rows = http_result.get('results', [])

                        if not rows:
                            return {
                                'success': True,
                                'bucket': bucket_name,
                                'scope': scope_name,
                                'collection': collection_name,
                                'schema': {},
                                'message': 'No documents found in collection'
                            }

                        # Analyze fields across sampled documents
                        field_stats = {}
                        for row in rows:
                            if 'fields' in row and 'sample_doc' in row:
                                fields = row['fields']
                                sample = row['sample_doc']

                                for field in fields:
                                    if field not in field_stats:
                                        field_stats[field] = {
                                            'count': 0,
                                            'types': set(),
                                            'sample_values': []
                                        }

                                    field_stats[field]['count'] += 1

                                    # Get field value and type
                                    if field in sample:
                                        value = sample[field]
                                        value_type = type(value).__name__
                                        field_stats[field]['types'].add(value_type)

                                        # Add sample value (limit to 5 samples)
                                        if len(field_stats[field]['sample_values']) < 5:
                                            field_stats[field]['sample_values'].append(value)

                        # Convert sets to lists for JSON serialization
                        schema = {}
                        for field, stats in field_stats.items():
                            schema[field] = {
                                'frequency': stats['count'],
                                'frequency_percent': round((stats['count'] / len(rows)) * 100, 1),
                                'types': list(stats['types']),
                                'sample_values': stats['sample_values']
                            }

                        # Apply large result handling
                        return self._handle_large_schema_result(
                            schema, bucket_name, scope_name, collection_name, len(rows),
                            max_content_length, export_to_file, auto_export_threshold
                        )
                    else:
                        # HTTP query failed, fall back to SDK
                        self.logger.debug(f"HTTP query failed: {http_result.get('errors')}, falling back to SDK")
                except Exception as e:
                    self.logger.debug(f"HTTP wrapper failed ({e}), falling back to SDK")

            # Fallback to SDK
            self.logger.debug("Using SDK for schema query")
            result = self.cluster.query(query)
            rows = list(result.rows())

            if not rows:
                return {
                    'success': True,
                    'bucket': bucket_name,
                    'scope': scope_name,
                    'collection': collection_name,
                    'schema': {},
                    'message': 'No documents found in collection'
                }

            # Analyze fields across sampled documents
            field_stats = {}
            for row in rows:
                if 'fields' in row and 'sample_doc' in row:
                    fields = row['fields']
                    sample = row['sample_doc']

                    for field in fields:
                        if field not in field_stats:
                            field_stats[field] = {
                                'count': 0,
                                'types': set(),
                                'sample_values': []
                            }

                        field_stats[field]['count'] += 1

                        # Get field value and type
                        if field in sample:
                            value = sample[field]
                            value_type = type(value).__name__
                            field_stats[field]['types'].add(value_type)

                            # Add sample value (limit to 5 samples)
                            if len(field_stats[field]['sample_values']) < 5:
                                field_stats[field]['sample_values'].append(value)

            # Convert sets to lists for JSON serialization
            schema = {}
            for field, stats in field_stats.items():
                schema[field] = {
                    'frequency': stats['count'],
                    'frequency_percent': round((stats['count'] / len(rows)) * 100, 1),
                    'types': list(stats['types']),
                    'sample_values': stats['sample_values']
                }

            # Apply large result handling
            return self._handle_large_schema_result(
                schema, bucket_name, scope_name, collection_name, len(rows),
                max_content_length, export_to_file, auto_export_threshold
            )

        except CouchbaseException as e:
            self.logger.error(f"Error inferring schema: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__,
                'message': 'Failed to infer schema'
            }
        except Exception as e:
            self.logger.error(f"Unexpected error: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__
            }

    def get_longest_running_queries(self, limit: int = 10) -> Dict[str, Any]:
        """
        Analyze query performance and return the longest-running queries.

        Note: Requires system:completed_requests access and may need admin privileges.

        Args:
            limit: Number of queries to return (default: 10)

        Returns:
            Dictionary containing longest-running queries
        """
        try:
            self.logger.info("Analyzing longest-running queries")

            query = f"""
            SELECT
                statement,
                elapsedTime,
                resultCount,
                resultSize,
                requestTime
            FROM system:completed_requests
            WHERE elapsedTime IS NOT MISSING
            ORDER BY elapsedTime DESC
            LIMIT {limit}
            """

            # Use HTTP wrapper if available 
            if self.http_wrapper:
                try:
                    self.logger.debug("Using HTTP wrapper for longest-running queries")
                    # Use config timeout for HTTP wrapper (with 30s buffer for SDK fallback)
                    http_timeout = max(75, self.config.get('timeout_seconds', 120) - 30)
                    http_result = self.http_wrapper.execute_query(query, timeout=http_timeout)

                    if http_result.get('status') == 'success':
                        rows = http_result.get('results', [])
                        return {
                            'success': True,
                            'query_count': len(rows),
                            'queries': rows,
                            'message': f'Found {len(rows)} longest-running queries'
                        }
                    else:
                        # HTTP query failed, fall back to SDK
                        self.logger.debug(f"HTTP query failed: {http_result.get('errors')}, falling back to SDK")
                except Exception as e:
                    self.logger.debug(f"HTTP wrapper failed ({e}), falling back to SDK")

            # Fallback to SDK
            self.logger.debug("Using SDK for longest-running queries")
            result = self.cluster.query(query)
            rows = list(result.rows())

            return {
                'success': True,
                'query_count': len(rows),
                'queries': rows,
                'message': f'Found {len(rows)} longest-running queries'
            }

        except CouchbaseException as e:
            self.logger.error(f"Error analyzing queries: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__,
                'message': 'Failed to analyze queries. Ensure you have access to system:completed_requests'
            }
        except Exception as e:
            self.logger.error(f"Unexpected error: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__
            }

    def get_most_frequent_queries(self, limit: int = 10) -> Dict[str, Any]:
        """
        Analyze query frequency and return the most commonly executed queries.

        Args:
            limit: Number of queries to return (default: 10)

        Returns:
            Dictionary containing most frequent queries
        """
        try:
            self.logger.info("Analyzing most frequent queries")

            query = f"""
            SELECT
                statement,
                COUNT(*) AS execution_count,
                AVG(elapsedTime) AS avg_elapsed_time,
                MIN(elapsedTime) AS min_elapsed_time,
                MAX(elapsedTime) AS max_elapsed_time
            FROM system:completed_requests
            WHERE statement IS NOT MISSING
            GROUP BY statement
            ORDER BY execution_count DESC
            LIMIT {limit}
            """

            # Use HTTP wrapper if available 
            if self.http_wrapper:
                try:
                    self.logger.debug("Using HTTP wrapper for most frequent queries")
                    # Use config timeout for HTTP wrapper (with 30s buffer for SDK fallback)
                    http_timeout = max(75, self.config.get('timeout_seconds', 120) - 30)
                    http_result = self.http_wrapper.execute_query(query, timeout=http_timeout)

                    if http_result.get('status') == 'success':
                        rows = http_result.get('results', [])
                        return {
                            'success': True,
                            'query_count': len(rows),
                            'queries': rows,
                            'message': f'Found {len(rows)} most frequent queries'
                        }
                    else:
                        # HTTP query failed, fall back to SDK
                        self.logger.debug(f"HTTP query failed: {http_result.get('errors')}, falling back to SDK")
                except Exception as e:
                    self.logger.debug(f"HTTP wrapper failed ({e}), falling back to SDK")

            # Fallback to SDK
            self.logger.debug("Using SDK for most frequent queries")
            result = self.cluster.query(query)
            rows = list(result.rows())

            return {
                'success': True,
                'query_count': len(rows),
                'queries': rows,
                'message': f'Found {len(rows)} most frequent queries'
            }

        except CouchbaseException as e:
            self.logger.error(f"Error analyzing queries: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__,
                'message': 'Failed to analyze queries'
            }
        except Exception as e:
            self.logger.error(f"Unexpected error: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__
            }

    def get_queries_with_largest_response_sizes(self, limit: int = 10) -> Dict[str, Any]:
        """
        Identify queries returning large datasets.

        Args:
            limit: Number of queries to return (default: 10)

        Returns:
            Dictionary containing queries with largest response sizes
        """
        try:
            self.logger.info("Analyzing queries with largest response sizes")

            query = f"""
            SELECT
                statement,
                resultSize,
                resultCount,
                elapsedTime,
                requestTime
            FROM system:completed_requests
            WHERE resultSize IS NOT MISSING
            ORDER BY resultSize DESC
            LIMIT {limit}
            """

            # Use HTTP wrapper if available 
            if self.http_wrapper:
                try:
                    self.logger.debug("Using HTTP wrapper for largest response sizes query")
                    # Use config timeout for HTTP wrapper (with 30s buffer for SDK fallback)
                    http_timeout = max(75, self.config.get('timeout_seconds', 120) - 30)
                    http_result = self.http_wrapper.execute_query(query, timeout=http_timeout)

                    if http_result.get('status') == 'success':
                        rows = http_result.get('results', [])
                        return {
                            'success': True,
                            'query_count': len(rows),
                            'queries': rows,
                            'message': f'Found {len(rows)} queries with largest response sizes'
                        }
                    else:
                        # HTTP query failed, fall back to SDK
                        self.logger.debug(f"HTTP query failed: {http_result.get('errors')}, falling back to SDK")
                except Exception as e:
                    self.logger.debug(f"HTTP wrapper failed ({e}), falling back to SDK")

            # Fallback to SDK
            self.logger.debug("Using SDK for largest response sizes query")
            result = self.cluster.query(query)
            rows = list(result.rows())

            return {
                'success': True,
                'query_count': len(rows),
                'queries': rows,
                'message': f'Found {len(rows)} queries with largest response sizes'
            }

        except CouchbaseException as e:
            self.logger.error(f"Error analyzing queries: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__,
                'message': 'Failed to analyze queries'
            }
        except Exception as e:
            self.logger.error(f"Unexpected error: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__
            }

    def get_queries_with_large_result_count(self, limit: int = 10) -> Dict[str, Any]:
        """
        Identify queries returning many rows.

        Args:
            limit: Number of queries to return (default: 10)

        Returns:
            Dictionary containing queries with large result counts
        """
        try:
            self.logger.info("Analyzing queries with large result counts")

            query = f"""
            SELECT
                statement,
                resultCount,
                resultSize,
                elapsedTime,
                requestTime
            FROM system:completed_requests
            WHERE resultCount IS NOT MISSING
            ORDER BY resultCount DESC
            LIMIT {limit}
            """

            # Use HTTP wrapper if available 
            if self.http_wrapper:
                try:
                    self.logger.debug("Using HTTP wrapper for large result count query")
                    # Use config timeout for HTTP wrapper (with 30s buffer for SDK fallback)
                    http_timeout = max(75, self.config.get('timeout_seconds', 120) - 30)
                    http_result = self.http_wrapper.execute_query(query, timeout=http_timeout)

                    if http_result.get('status') == 'success':
                        rows = http_result.get('results', [])
                        return {
                            'success': True,
                            'query_count': len(rows),
                            'queries': rows,
                            'message': f'Found {len(rows)} queries with large result counts'
                        }
                    else:
                        # HTTP query failed, fall back to SDK
                        self.logger.debug(f"HTTP query failed: {http_result.get('errors')}, falling back to SDK")
                except Exception as e:
                    self.logger.debug(f"HTTP wrapper failed ({e}), falling back to SDK")

            # Fallback to SDK
            self.logger.debug("Using SDK for large result count query")
            result = self.cluster.query(query)
            rows = list(result.rows())

            return {
                'success': True,
                'query_count': len(rows),
                'queries': rows,
                'message': f'Found {len(rows)} queries with large result counts'
            }

        except CouchbaseException as e:
            self.logger.error(f"Error analyzing queries: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__,
                'message': 'Failed to analyze queries'
            }
        except Exception as e:
            self.logger.error(f"Unexpected error: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__
            }

    def get_queries_using_primary_index(self, limit: int = 10) -> Dict[str, Any]:
        """
        Detect queries using primary index scans (performance issue).

        Args:
            limit: Number of queries to return (default: 10)

        Returns:
            Dictionary containing queries using primary indexes
        """
        try:
            self.logger.info("Analyzing queries using primary index")

            query = f"""
            SELECT
                statement,
                elapsedTime,
                resultCount,
                requestTime
            FROM system:completed_requests
            WHERE CONTAINS(LOWER(statement), 'primary')
               OR CONTAINS(LOWER(statement), '#primary')
            ORDER BY elapsedTime DESC
            LIMIT {limit}
            """

            # Use HTTP wrapper if available 
            if self.http_wrapper:
                try:
                    self.logger.debug("Using HTTP wrapper for primary index query")
                    # Use config timeout for HTTP wrapper (with 30s buffer for SDK fallback)
                    http_timeout = max(75, self.config.get('timeout_seconds', 120) - 30)
                    http_result = self.http_wrapper.execute_query(query, timeout=http_timeout)

                    if http_result.get('status') == 'success':
                        rows = http_result.get('results', [])
                        return {
                            'success': True,
                            'query_count': len(rows),
                            'queries': rows,
                            'recommendation': 'Consider creating secondary indexes for these queries to improve performance',
                            'message': f'Found {len(rows)} queries potentially using primary index'
                        }
                    else:
                        # HTTP query failed, fall back to SDK
                        self.logger.debug(f"HTTP query failed: {http_result.get('errors')}, falling back to SDK")
                except Exception as e:
                    self.logger.debug(f"HTTP wrapper failed ({e}), falling back to SDK")

            # Fallback to SDK
            self.logger.debug("Using SDK for primary index query")
            result = self.cluster.query(query)
            rows = list(result.rows())

            return {
                'success': True,
                'query_count': len(rows),
                'queries': rows,
                'recommendation': 'Consider creating secondary indexes for these queries to improve performance',
                'message': f'Found {len(rows)} queries potentially using primary index'
            }

        except CouchbaseException as e:
            self.logger.error(f"Error analyzing queries: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__,
                'message': 'Failed to analyze queries'
            }
        except Exception as e:
            self.logger.error(f"Unexpected error: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__
            }

    def get_queries_not_using_covering_index(self, limit: int = 10) -> Dict[str, Any]:
        """
        Identify queries not using covering indexes.

        Args:
            limit: Number of queries to return (default: 10)

        Returns:
            Dictionary containing queries without covering indexes
        """
        try:
            self.logger.info("Analyzing queries not using covering indexes")

            query = f"""
            SELECT
                statement,
                elapsedTime,
                resultCount,
                requestTime
            FROM system:completed_requests
            WHERE statement IS NOT MISSING
              AND NOT CONTAINS(LOWER(statement), 'covering')
            ORDER BY elapsedTime DESC
            LIMIT {limit}
            """

            # Use HTTP wrapper if available 
            if self.http_wrapper:
                try:
                    self.logger.debug("Using HTTP wrapper for covering index query")
                    # Use config timeout for HTTP wrapper (with 30s buffer for SDK fallback)
                    http_timeout = max(75, self.config.get('timeout_seconds', 120) - 30)
                    http_result = self.http_wrapper.execute_query(query, timeout=http_timeout)

                    if http_result.get('status') == 'success':
                        rows = http_result.get('results', [])
                        return {
                            'success': True,
                            'query_count': len(rows),
                            'queries': rows,
                            'recommendation': 'Consider creating covering indexes to avoid document fetches',
                            'message': f'Found {len(rows)} queries potentially not using covering indexes'
                        }
                    else:
                        # HTTP query failed, fall back to SDK
                        self.logger.debug(f"HTTP query failed: {http_result.get('errors')}, falling back to SDK")
                except Exception as e:
                    self.logger.debug(f"HTTP wrapper failed ({e}), falling back to SDK")

            # Fallback to SDK
            self.logger.debug("Using SDK for covering index query")
            result = self.cluster.query(query)
            rows = list(result.rows())

            return {
                'success': True,
                'query_count': len(rows),
                'queries': rows,
                'recommendation': 'Consider creating covering indexes to avoid document fetches',
                'message': f'Found {len(rows)} queries potentially not using covering indexes'
            }

        except CouchbaseException as e:
            self.logger.error(f"Error analyzing queries: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__,
                'message': 'Failed to analyze queries'
            }
        except Exception as e:
            self.logger.error(f"Unexpected error: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__
            }
