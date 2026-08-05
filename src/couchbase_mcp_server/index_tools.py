"""Index management tool implementations for the Couchbase MCP server."""

import logging
from typing import Any, Dict, List, Optional
from couchbase.cluster import Cluster
from couchbase.exceptions import CouchbaseException


class IndexTools:
    """Handles all index management operations."""

    def __init__(self, cluster: Cluster, config: Dict[str, Any], http_wrapper=None):
        """Initialize index tools with a cluster instance and configuration.

        Args:
            cluster: Couchbase cluster instance
            config: Server configuration dictionary
            http_wrapper: Optional HTTP wrapper for faster operations
        """
        self.cluster = cluster
        self.config = config
        self.http_wrapper = http_wrapper
        self.logger = logging.getLogger(__name__)

    def list_indexes(
        self,
        bucket_name: str,
        scope_name: Optional[str] = None,
        collection_name: Optional[str] = None,
        index_type: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        List all indexes in a bucket, scope, or collection.

        Args:
            bucket_name: Name of the bucket
            scope_name: Name of the scope (optional)
            collection_name: Name of the collection (optional, requires scope_name)
            index_type: Filter by type: 'primary' or 'secondary' (optional)

        Returns:
            Dictionary containing list of indexes with details
        """
        try:
            self.logger.info(f"Listing indexes for bucket: {bucket_name}")

            # Build query based on filters
            # Note: 'partition' is a reserved word, so use `partition` with backticks
            if collection_name and scope_name:
                query = f"""
                SELECT name, is_primary, index_key, state, type, `partition`
                FROM system:indexes
                WHERE bucket_id = '{bucket_name}'
                  AND scope_id = '{scope_name}'
                  AND keyspace_id = '{collection_name}'
                """
            elif scope_name:
                query = f"""
                SELECT name, is_primary, index_key, state, type, `partition`, keyspace_id
                FROM system:indexes
                WHERE bucket_id = '{bucket_name}'
                  AND scope_id = '{scope_name}'
                """
            else:
                query = f"""
                SELECT name, is_primary, index_key, state, type, `partition`, scope_id, keyspace_id
                FROM system:indexes
                WHERE bucket_id = '{bucket_name}'
                """

            # Add index type filter
            if index_type:
                if index_type.lower() == 'primary':
                    query += " AND is_primary = true"
                elif index_type.lower() == 'secondary':
                    query += " AND is_primary = false"

            query += " ORDER BY name"

            # Use HTTP wrapper if available 
            if self.http_wrapper:
                try:
                    self.logger.debug("Using HTTP wrapper for index query")
                    http_result = self.http_wrapper.execute_query(query, timeout=30)

                    if http_result.get('status') == 'success':
                        indexes = http_result.get('results', [])
                    else:
                        # HTTP query failed, fall back to SDK
                        self.logger.debug(f"HTTP query failed: {http_result.get('errors')}, falling back to SDK")
                        raise Exception("HTTP query failed")
                except Exception as e:
                    # HTTP wrapper failed, fall back to SDK
                    self.logger.debug(f"HTTP wrapper failed ({e}), falling back to SDK")
                    result = self.cluster.query(query)
                    indexes = list(result.rows())
            else:
                # Fallback to SDK
                self.logger.debug("Using SDK for index query")
                result = self.cluster.query(query)
                indexes = list(result.rows())

            # Format index information
            formatted_indexes = []
            for idx in indexes:
                index_info = {
                    'name': idx.get('name'),
                    'type': 'primary' if idx.get('is_primary') else 'secondary',
                    'state': idx.get('state'),
                    'storage_type': idx.get('type'),
                }

                # Add scope/collection info if available
                if 'scope_id' in idx:
                    index_info['scope'] = idx['scope_id']
                if 'keyspace_id' in idx:
                    index_info['collection'] = idx['keyspace_id']

                # Add index keys for secondary indexes
                if not idx.get('is_primary') and 'index_key' in idx:
                    index_info['index_key'] = idx['index_key']

                # Add partition info if available
                if 'partition' in idx:
                    index_info['partition'] = idx['partition']

                formatted_indexes.append(index_info)

            return {
                'success': True,
                'bucket_name': bucket_name,
                'scope_name': scope_name,
                'collection_name': collection_name,
                'index_count': len(formatted_indexes),
                'indexes': formatted_indexes,
                'message': f'Found {len(formatted_indexes)} index(es)'
            }

        except CouchbaseException as e:
            self.logger.error(f"Error listing indexes: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__,
                'message': 'Failed to list indexes'
            }
        except Exception as e:
            self.logger.error(f"Unexpected error: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__
            }

    def get_index_advisor_recommendations(
        self,
        bucket_name: str,
        query_workload: List[str]
    ) -> Dict[str, Any]:
        """
        Analyze query workload and get index recommendations for optimization.

        Args:
            bucket_name: Name of the bucket
            query_workload: Array of SQL++ queries to analyze

        Returns:
            Dictionary containing index recommendations
        """
        try:
            self.logger.info(f"Getting index recommendations for bucket: {bucket_name}")

            if not query_workload:
                return {
                    'success': False,
                    'error': 'Query workload cannot be empty',
                    'message': 'Please provide at least one query for analysis'
                }

            recommendations = []

            # Analyze each query in the workload
            for query_text in query_workload:
                try:
                    # Use EXPLAIN to get query plan
                    explain_query = f"EXPLAIN {query_text}"

                    # Use HTTP wrapper if available
                    if self.http_wrapper:
                        self.logger.debug("Using HTTP wrapper for EXPLAIN query")
                        http_result = self.http_wrapper.execute_query(explain_query, timeout=30)

                        if http_result.get('status') == 'success':
                            plan = http_result.get('results', [])
                        else:
                            self.logger.warning(f"EXPLAIN query failed: {http_result.get('errors')}")
                            continue
                    else:
                        # Fallback to SDK
                        result = self.cluster.query(explain_query)
                        plan = list(result.rows())

                    if plan:
                        plan_data = plan[0]

                        # Extract index usage information from plan
                        recommendation = {
                            'query': query_text,
                            'analysis': {}
                        }

                        # Check if query uses primary index (inefficient)
                        plan_str = str(plan_data).lower()
                        if '#primary' in plan_str or 'primaryscan' in plan_str:
                            recommendation['analysis']['issue'] = 'Using primary index scan'
                            recommendation['analysis']['impact'] = 'High performance impact - full bucket scan'
                            recommendation['analysis']['recommendation'] = 'Create a secondary index on fields used in WHERE, JOIN, or ORDER BY clauses'

                        # Try to suggest specific index based on query structure
                        query_upper = query_text.upper()

                        # Simple pattern matching for WHERE clauses
                        if 'WHERE' in query_upper:
                            where_start = query_upper.find('WHERE')
                            where_clause = query_text[where_start:].split('ORDER BY')[0].split('GROUP BY')[0]

                            # Extract field names (basic pattern)
                            # This is a simplified approach - production code would use proper SQL parsing
                            import re
                            fields = re.findall(r'`?(\w+)`?\s*[=<>]', where_clause)

                            if fields:
                                unique_fields = list(set(fields))
                                suggested_index = f"CREATE INDEX idx_{bucket_name}_{'_'.join(unique_fields[:3])} " \
                                                f"ON `{bucket_name}`({', '.join([f'`{f}`' for f in unique_fields[:3]])})"

                                recommendation['analysis']['suggested_index'] = suggested_index
                                recommendation['analysis']['indexed_fields'] = unique_fields[:3]

                        recommendations.append(recommendation)

                except Exception as query_error:
                    self.logger.warning(f"Could not analyze query: {query_error}")
                    recommendations.append({
                        'query': query_text,
                        'error': f'Could not analyze: {str(query_error)}'
                    })

            # Generate summary
            primary_index_count = sum(
                1 for r in recommendations
                if 'analysis' in r and 'issue' in r['analysis'] and 'primary' in r['analysis']['issue'].lower()
            )

            summary = {
                'total_queries_analyzed': len(query_workload),
                'queries_using_primary_index': primary_index_count,
                'optimization_potential': 'High' if primary_index_count > 0 else 'Low'
            }

            return {
                'success': True,
                'bucket_name': bucket_name,
                'summary': summary,
                'recommendations': recommendations,
                'message': f'Analyzed {len(query_workload)} queries ({primary_index_count} need optimization)'
            }

        except CouchbaseException as e:
            self.logger.error(f"Error getting index recommendations: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__,
                'message': 'Failed to get index recommendations'
            }
        except Exception as e:
            self.logger.error(f"Unexpected error: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__
            }
