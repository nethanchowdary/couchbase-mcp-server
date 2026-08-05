"""Cluster management tool implementations for the Couchbase MCP server."""

import logging
from typing import Any, Dict, Optional
from couchbase.cluster import Cluster
from couchbase.exceptions import CouchbaseException


class ClusterTools:
    """Handles all cluster management operations."""

    def __init__(self, cluster: Cluster, config: Dict[str, Any], http_wrapper=None):
        """Initialize cluster tools with a cluster instance and configuration.

        Args:
            cluster: Couchbase cluster instance
            config: Server configuration dictionary
            http_wrapper: Optional HTTP wrapper for management operations
        """
        self.cluster = cluster
        self.config = config
        self.http_wrapper = http_wrapper
        self.logger = logging.getLogger(__name__)

    def test_cluster_connection(self) -> Dict[str, Any]:
        """
        Test connection to Couchbase cluster and return cluster information.

        Returns:
            Dictionary containing connection status, cluster info, and diagnostics
        """
        try:
            self.logger.info("Testing cluster connection")

            # Use HTTP wrapper if available 
            if self.http_wrapper:
                try:
                    self.logger.debug("Using HTTP wrapper for connection test")
                    cluster_info = self.http_wrapper.get_cluster_info(timeout=self.config.get("timeout_seconds", 30))

                    # Extract service information from cluster info
                    nodes = cluster_info.get('nodes', [])
                    services = {}

                    for node in nodes:
                        node_services = node.get('services', [])
                        for service in node_services:
                            if service not in services:
                                services[service] = []
                            services[service].append({
                                'state': 'ok' if node.get('status') == 'healthy' else node.get('status', 'unknown'),
                                'latency_us': None,
                                'remote': node.get('hostname', 'unknown'),
                            })

                    return {
                        'success': True,
                        'connected': True,
                        'connection_string': self.config['connection_string'],
                        'services': services,
                        'message': 'Successfully connected to Couchbase cluster'
                    }

                except Exception as e:
                    self.logger.debug(f"HTTP wrapper failed ({e}), falling back to SDK")

            # Fallback to SDK
            self.logger.debug("Using SDK for connection test")
            # Perform ping diagnostics
            ping_result = self.cluster.ping()

            # Get cluster version and info
            services = {}
            for endpoint_id, reports in ping_result.endpoints.items():
                for report in reports:
                    service_type = report.service_type.value if hasattr(report.service_type, 'value') else str(report.service_type)
                    if service_type not in services:
                        services[service_type] = []
                    services[service_type].append({
                        'state': report.state.value if hasattr(report.state, 'value') else str(report.state),
                        'latency_us': report.latency.microseconds if hasattr(report, 'latency') else None,
                        'remote': report.remote if hasattr(report, 'remote') else None,
                    })

            return {
                'success': True,
                'connected': True,
                'connection_string': self.config['connection_string'],
                'services': services,
                'message': 'Successfully connected to Couchbase cluster'
            }

        except CouchbaseException as e:
            self.logger.error(f"Cluster connection test failed: {e}", exc_info=True)
            return {
                'success': False,
                'connected': False,
                'error': str(e),
                'error_type': type(e).__name__,
                'message': 'Failed to connect to Couchbase cluster'
            }
        except Exception as e:
            self.logger.error(f"Unexpected error testing connection: {e}", exc_info=True)
            return {
                'success': False,
                'connected': False,
                'error': str(e),
                'error_type': type(e).__name__
            }

    def get_server_configuration_status(self) -> Dict[str, Any]:
        """
        Get current server configuration and status.

        Returns:
            Dictionary containing server configuration details
        """
        try:
            self.logger.info("Retrieving server configuration status")

            # Mask sensitive information
            masked_password = '*' * len(self.config['password']) if self.config['password'] else ''

            config_status = {
                'connection_string': self.config['connection_string'],
                'username': self.config['username'],
                'password': masked_password,
                'read_only_mode': self.config['read_only_mode'],
                'disabled_tools': self.config['disabled_tools_list'],
                'timeout_seconds': self.config['timeout_seconds'],
                'tls_enabled': bool(self.config.get('ca_cert_path')),
                'mtls_enabled': bool(self.config.get('client_cert_path') and self.config.get('client_key_path')),
            }

            return {
                'success': True,
                'configuration': config_status,
                'message': 'Configuration retrieved successfully'
            }

        except Exception as e:
            self.logger.error(f"Error retrieving configuration: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__
            }

    def get_buckets_in_cluster(self, bucket_type: Optional[str] = None) -> Dict[str, Any]:
        """
        List all accessible buckets in the cluster.

        Args:
            bucket_type: Filter by bucket type ('couchbase', 'memcached', 'ephemeral')

        Returns:
            Dictionary containing list of buckets with details
        """
        try:
            self.logger.info(f"Listing buckets in cluster (type filter: {bucket_type})")

            # Use HTTP wrapper if available (faster, avoids SDK timeout issues)
            if self.http_wrapper:
                self.logger.debug("Using HTTP wrapper for bucket list")
                all_buckets = self.http_wrapper.get_buckets(timeout=self.config.get("timeout_seconds", 30))

                buckets_info = []
                for bucket in all_buckets:
                    bucket_data = {
                        'name': bucket.get('name'),
                        'bucket_type': bucket.get('bucketType', 'N/A'),
                        'ram_quota_mb': bucket.get('ram_quota_mb', 'N/A'),
                        'num_replicas': bucket.get('num_replicas', 'N/A'),
                        'storage_backend': bucket.get('storageBackend', 'N/A'),
                        'uuid': bucket.get('uuid', 'N/A'),
                    }

                    # Apply filter if specified
                    if bucket_type is None or bucket_data['bucket_type'].lower() == bucket_type.lower():
                        buckets_info.append(bucket_data)

                return {
                    'success': True,
                    'bucket_count': len(buckets_info),
                    'buckets': buckets_info,
                    'message': f'Found {len(buckets_info)} bucket(s)'
                }

            # Fallback to SDK if HTTP wrapper not available
            self.logger.debug("Using SDK for bucket list")
            bucket_manager = self.cluster.buckets()
            all_buckets = bucket_manager.get_all_buckets()

            buckets_info = []
            for bucket in all_buckets:
                bucket_data = {
                    'name': bucket.name,
                    'bucket_type': bucket.bucket_type.value if hasattr(bucket.bucket_type, 'value') else str(bucket.bucket_type),
                    'ram_quota_mb': getattr(bucket, 'ram_quota_mb', getattr(bucket, 'ram_quota', 'N/A')),
                    'num_replicas': getattr(bucket, 'num_replicas', 'N/A'),
                    'flush_enabled': getattr(bucket, 'flush_enabled', 'N/A'),
                    'max_expiry': getattr(bucket, 'max_expiry', getattr(bucket, 'max_ttl', 'N/A')),
                }

                # Apply filter if specified
                if bucket_type is None or bucket_data['bucket_type'].lower() == bucket_type.lower():
                    buckets_info.append(bucket_data)

            return {
                'success': True,
                'bucket_count': len(buckets_info),
                'buckets': buckets_info,
                'message': f'Found {len(buckets_info)} bucket(s)'
            }

        except CouchbaseException as e:
            self.logger.error(f"Error listing buckets: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__,
                'message': 'Failed to list buckets'
            }
        except Exception as e:
            self.logger.error(f"Unexpected error listing buckets: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__
            }

    def get_scopes_in_bucket(self, bucket_name: str) -> Dict[str, Any]:
        """
        List all scopes within a specific bucket.

        Args:
            bucket_name: Name of the bucket

        Returns:
            Dictionary containing list of scopes
        """
        try:
            self.logger.info(f"Listing scopes in bucket: {bucket_name}")

            # Use HTTP wrapper if available 
            if self.http_wrapper:
                self.logger.debug("Using HTTP wrapper for scope list")
                scopes = self.http_wrapper.get_scopes_in_bucket(bucket_name, timeout=self.config.get("timeout_seconds", 30))

                scopes_info = []
                for scope in scopes:
                    scope_data = {
                        'name': scope.get('name'),
                        'collections': [col.get('name') for col in scope.get('collections', [])]
                    }
                    scopes_info.append(scope_data)

                return {
                    'success': True,
                    'bucket_name': bucket_name,
                    'scope_count': len(scopes_info),
                    'scopes': scopes_info,
                    'message': f'Found {len(scopes_info)} scope(s) in bucket {bucket_name}'
                }

            # Fallback to SDK
            self.logger.debug("Using SDK for scope list")
            bucket = self.cluster.bucket(bucket_name)
            collection_manager = bucket.collections()
            scopes = collection_manager.get_all_scopes()

            scopes_info = []
            for scope in scopes:
                scope_data = {
                    'name': scope.name,
                    'collections': [col.name for col in scope.collections]
                }
                scopes_info.append(scope_data)

            return {
                'success': True,
                'bucket_name': bucket_name,
                'scope_count': len(scopes_info),
                'scopes': scopes_info,
                'message': f'Found {len(scopes_info)} scope(s) in bucket {bucket_name}'
            }

        except CouchbaseException as e:
            self.logger.error(f"Error listing scopes in bucket {bucket_name}: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__,
                'message': f'Failed to list scopes in bucket {bucket_name}'
            }
        except Exception as e:
            self.logger.error(f"Unexpected error: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__
            }

    def get_collections_in_scope(self, bucket_name: str, scope_name: str) -> Dict[str, Any]:
        """
        List all collections within a specific scope in a bucket.

        Args:
            bucket_name: Name of the bucket
            scope_name: Name of the scope

        Returns:
            Dictionary containing list of collections
        """
        try:
            self.logger.info(f"Listing collections in scope: {bucket_name}.{scope_name}")

            # Use HTTP wrapper if available 
            if self.http_wrapper:
                try:
                    self.logger.debug("Using HTTP wrapper for collections list")
                    scopes = self.http_wrapper.get_scopes_in_bucket(bucket_name, timeout=self.config.get("timeout_seconds", 30))

                    # Find the specified scope
                    for scope in scopes:
                        if scope.get('name') == scope_name:
                            collections = scope.get('collections', [])
                            collections_info = [
                                {'name': col.get('name'), 'max_expiry': col.get('maxTTL', 0)}
                                for col in collections
                            ]

                            return {
                                'success': True,
                                'bucket_name': bucket_name,
                                'scope_name': scope_name,
                                'collection_count': len(collections_info),
                                'collections': collections_info,
                                'message': f'Found {len(collections_info)} collection(s) in scope {scope_name}'
                            }

                    # Scope not found
                    return {
                        'success': False,
                        'error': f'Scope "{scope_name}" not found in bucket "{bucket_name}"',
                        'message': f'Scope {scope_name} not found'
                    }

                except Exception as e:
                    self.logger.debug(f"HTTP wrapper failed ({e}), falling back to SDK")

            # Fallback to SDK
            self.logger.debug("Using SDK for collections list")
            bucket = self.cluster.bucket(bucket_name)
            collection_manager = bucket.collections()
            scopes = collection_manager.get_all_scopes()

            # Find the specified scope
            target_scope = None
            for scope in scopes:
                if scope.name == scope_name:
                    target_scope = scope
                    break

            if not target_scope:
                return {
                    'success': False,
                    'error': f'Scope "{scope_name}" not found in bucket "{bucket_name}"',
                    'message': f'Scope {scope_name} not found'
                }

            collections_info = [
                {'name': col.name, 'max_expiry': col.max_expiry}
                for col in target_scope.collections
            ]

            return {
                'success': True,
                'bucket_name': bucket_name,
                'scope_name': scope_name,
                'collection_count': len(collections_info),
                'collections': collections_info,
                'message': f'Found {len(collections_info)} collection(s) in scope {scope_name}'
            }

        except CouchbaseException as e:
            self.logger.error(f"Error listing collections: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__,
                'message': f'Failed to list collections in scope {scope_name}'
            }
        except Exception as e:
            self.logger.error(f"Unexpected error: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__
            }

    def get_scopes_and_collections_in_bucket(self, bucket_name: str) -> Dict[str, Any]:
        """
        Get complete hierarchical structure of scopes and collections in a bucket.

        Args:
            bucket_name: Name of the bucket

        Returns:
            Dictionary containing complete bucket structure
        """
        try:
            self.logger.info(f"Getting complete structure for bucket: {bucket_name}")

            # Use HTTP wrapper if available 
            if self.http_wrapper:
                try:
                    self.logger.debug("Using HTTP wrapper for bucket structure")
                    scopes = self.http_wrapper.get_scopes_in_bucket(bucket_name, timeout=self.config.get("timeout_seconds", 30))

                    structure = []
                    total_collections = 0

                    for scope in scopes:
                        collections = [
                            {'name': col.get('name'), 'max_expiry': col.get('maxTTL', 0)}
                            for col in scope.get('collections', [])
                        ]
                        total_collections += len(collections)

                        structure.append({
                            'scope_name': scope.get('name'),
                            'collection_count': len(collections),
                            'collections': collections
                        })

                    return {
                        'success': True,
                        'bucket_name': bucket_name,
                        'scope_count': len(structure),
                        'total_collection_count': total_collections,
                        'structure': structure,
                        'message': f'Retrieved structure: {len(structure)} scope(s), {total_collections} collection(s)'
                    }

                except Exception as e:
                    self.logger.debug(f"HTTP wrapper failed ({e}), falling back to SDK")

            # Fallback to SDK
            self.logger.debug("Using SDK for bucket structure")
            bucket = self.cluster.bucket(bucket_name)
            collection_manager = bucket.collections()
            scopes = collection_manager.get_all_scopes()

            structure = []
            total_collections = 0

            for scope in scopes:
                collections = [
                    {'name': col.name, 'max_expiry': col.max_expiry}
                    for col in scope.collections
                ]
                total_collections += len(collections)

                structure.append({
                    'scope_name': scope.name,
                    'collection_count': len(collections),
                    'collections': collections
                })

            return {
                'success': True,
                'bucket_name': bucket_name,
                'scope_count': len(structure),
                'total_collection_count': total_collections,
                'structure': structure,
                'message': f'Retrieved structure: {len(structure)} scope(s), {total_collections} collection(s)'
            }

        except CouchbaseException as e:
            self.logger.error(f"Error getting bucket structure: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__,
                'message': f'Failed to get structure for bucket {bucket_name}'
            }
        except Exception as e:
            self.logger.error(f"Unexpected error: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__
            }

    def get_cluster_health_and_services(self) -> Dict[str, Any]:
        """
        Get cluster health status including node health and service availability.

        Returns:
            Dictionary containing cluster health and service information
        """
        try:
            self.logger.info("Getting cluster health and services")

            # Use HTTP wrapper if available 
            if self.http_wrapper:
                try:
                    self.logger.debug("Using HTTP wrapper for cluster health")
                    cluster_info = self.http_wrapper.get_cluster_info_detailed(timeout=self.config.get("timeout_seconds", 30))

                    # Parse node information
                    nodes = cluster_info.get('nodes', [])
                    services_health = {}

                    for node in nodes:
                        node_status = node.get('status', 'unknown')
                        node_services = node.get('services', [])

                        for service in node_services:
                            if service not in services_health:
                                services_health[service] = {
                                    'healthy': 0,
                                    'unhealthy': 0,
                                    'endpoints': []
                                }

                            endpoint_info = {
                                'remote': node.get('hostname', 'unknown'),
                                'state': 'ok' if node_status == 'healthy' else node_status,
                                'latency_us': None,
                            }
                            services_health[service]['endpoints'].append(endpoint_info)

                            if node_status == 'healthy':
                                services_health[service]['healthy'] += 1
                            else:
                                services_health[service]['unhealthy'] += 1

                    # Calculate overall health
                    total_services = len(services_health)
                    healthy_services = sum(1 for s in services_health.values() if s['healthy'] > 0 and s['unhealthy'] == 0)
                    overall_health = 'healthy' if healthy_services == total_services else 'degraded' if healthy_services > 0 else 'unhealthy'

                    return {
                        'success': True,
                        'overall_health': overall_health,
                        'total_services': total_services,
                        'healthy_services': healthy_services,
                        'services': services_health,
                        'message': f'Cluster health: {overall_health} ({healthy_services}/{total_services} services healthy)'
                    }

                except Exception as e:
                    self.logger.debug(f"HTTP wrapper failed ({e}), falling back to SDK")

            # Fallback to SDK
            self.logger.debug("Using SDK for cluster health")
            # Perform ping diagnostics
            ping_result = self.cluster.ping()

            # Organize services by type
            services_health = {}
            for endpoint_id, reports in ping_result.endpoints.items():
                for report in reports:
                    service_type = report.service_type.value if hasattr(report.service_type, 'value') else str(report.service_type)
                    state = report.state.value if hasattr(report.state, 'value') else str(report.state)

                    if service_type not in services_health:
                        services_health[service_type] = {
                            'healthy': 0,
                            'unhealthy': 0,
                            'endpoints': []
                        }

                    endpoint_info = {
                        'remote': report.remote if hasattr(report, 'remote') else None,
                        'state': state,
                        'latency_us': report.latency.microseconds if hasattr(report, 'latency') else None,
                    }
                    services_health[service_type]['endpoints'].append(endpoint_info)

                    if state.lower() == 'ok':
                        services_health[service_type]['healthy'] += 1
                    else:
                        services_health[service_type]['unhealthy'] += 1

            # Calculate overall health
            total_services = len(services_health)
            healthy_services = sum(1 for s in services_health.values() if s['healthy'] > 0 and s['unhealthy'] == 0)
            overall_health = 'healthy' if healthy_services == total_services else 'degraded' if healthy_services > 0 else 'unhealthy'

            return {
                'success': True,
                'overall_health': overall_health,
                'total_services': total_services,
                'healthy_services': healthy_services,
                'services': services_health,
                'message': f'Cluster health: {overall_health} ({healthy_services}/{total_services} services healthy)'
            }

        except CouchbaseException as e:
            self.logger.error(f"Error getting cluster health: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__,
                'message': 'Failed to get cluster health'
            }
        except Exception as e:
            self.logger.error(f"Unexpected error: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__
            }
