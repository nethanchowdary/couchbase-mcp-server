"""HTTP wrapper for Couchbase management and query operations.

This module provides HTTP-based alternatives to SDK operations
to work around SDK timeout issues with SSH tunnels and IPv6 addresses.

Port Usage:
- Port 8091: Management API (buckets, scopes, collections, cluster info) ✅ WORKING
- Port 8093: Query Service (N1QL queries) ✅ WORKING
- Port 8092: Data Service API (KV operations) ❌ FORBIDDEN (not used)

All operations use only ports 8091 and 8093 which have proper permissions.
"""

import logging
import requests
from typing import Any, Dict, List, Optional
from requests.auth import HTTPBasicAuth


class CouchbaseHTTPWrapper:
    """HTTP-based wrapper for Couchbase operations using Management API (8091) and Query Service (8093)."""

    def __init__(self, connection_string: str, username: str, password: str):
        """Initialize HTTP wrapper.

        Args:
            connection_string: Couchbase connection string (e.g., couchbase://127.0.0.1)
            username: Couchbase username
            password: Couchbase password
        """
        self.logger = logging.getLogger(__name__)

        # Extract hosts from connection string
        # Handle: couchbase://host1,host2,host3
        hosts_part = connection_string.replace('couchbase://', '').replace('couchbases://', '').replace('http://', '').replace('https://', '').split('/')[0].split('?')[0]

        # Get all hosts
        all_hosts = [h.split(':')[0] for h in hosts_part.split(',')]
        first_host = all_hosts[0]

        # Management API is on port 8091
        self.base_url = f"http://{first_host}:8091"

        # Query Service is on port 8093
        # For multi-node clusters, try to use a later node (often query nodes are at the end)
        # Try nodes in reverse order to find query service
        if len(all_hosts) > 8:
            # For 10+ node clusters, query nodes are typically the last nodes
            self.query_url = f"http://{all_hosts[-2]}:8093"  # Use second-to-last node for queries
            self.logger.info(f"Multi-node cluster detected, using {all_hosts[-2]} for query service")
        else:
            self.query_url = f"http://{first_host}:8093"

        self.auth = HTTPBasicAuth(username, password)
        self.session = requests.Session()
        self.session.auth = self.auth

        self.logger.info(f"HTTP wrapper initialized - Management: {self.base_url}, Query: {self.query_url}")

    def get_buckets(self, timeout: int = 10) -> List[Dict[str, Any]]:
        """Get list of all buckets via HTTP API.

        Args:
            timeout: Request timeout in seconds

        Returns:
            List of bucket dictionaries

        Raises:
            requests.RequestException: If the HTTP request fails
        """
        try:
            url = f"{self.base_url}/pools/default/buckets"
            self.logger.debug(f"Fetching buckets from {url}")

            response = self.session.get(url, timeout=timeout)
            response.raise_for_status()

            buckets = response.json()
            self.logger.info(f"Successfully retrieved {len(buckets)} buckets")

            # Simplify bucket info
            simplified_buckets = []
            for bucket in buckets:
                simplified_buckets.append({
                    'name': bucket.get('name'),
                    'bucketType': bucket.get('bucketType'),
                    'storageBackend': bucket.get('storageBackend'),
                    'ram_quota_mb': bucket.get('quota', {}).get('ram', 0) // (1024 * 1024) if isinstance(bucket.get('quota'), dict) else None,
                    'num_replicas': bucket.get('replicaNumber', 0),
                    'uuid': bucket.get('uuid'),
                })

            return simplified_buckets

        except requests.RequestException as e:
            self.logger.error(f"Failed to get buckets: {e}")
            raise

    def get_cluster_info(self, timeout: int = 10) -> Dict[str, Any]:
        """Get cluster information via HTTP API.

        Args:
            timeout: Request timeout in seconds

        Returns:
            Cluster information dictionary

        Raises:
            requests.RequestException: If the HTTP request fails
        """
        try:
            url = f"{self.base_url}/pools/default"
            response = self.session.get(url, timeout=timeout)
            response.raise_for_status()
            return response.json()

        except requests.RequestException as e:
            self.logger.error(f"Failed to get cluster info: {e}")
            raise

    def execute_query(self, statement: str, timeout: int = 75, **params) -> Dict[str, Any]:
        """Execute N1QL query via HTTP Query Service (port 8093).

        Uses dedicated Query Service port 8093 which has proper permissions.

        Args:
            statement: N1QL query statement
            timeout: Request timeout in seconds
            **params: Additional query parameters (e.g., timeout='10s', args=['value'])

        Returns:
            Query result dictionary

        Raises:
            requests.RequestException: If the HTTP request fails
        """
        try:
            # Query service endpoint on port 8093
            url = f"{self.query_url}/query/service"

            data = {'statement': statement}

            # Set N1QL query timeout if not already specified
            if 'timeout' not in params and 'timeout' not in data:
                data['timeout'] = f'{timeout}s'  # N1QL expects format like "300s"

            data.update(params)  # Add any additional parameters

            self.logger.debug(f"Executing query on {url} with timeout {data.get('timeout')}")
            response = self.session.post(url, data=data, timeout=timeout)
            response.raise_for_status()

            return response.json()

        except requests.RequestException as e:
            self.logger.error(f"Failed to execute query on port 8093: {e}")
            raise

    def get_scopes_in_bucket(self, bucket_name: str, timeout: int = 10) -> List[Dict[str, Any]]:
        """Get scopes in a bucket via HTTP API.

        Args:
            bucket_name: Name of the bucket
            timeout: Request timeout in seconds

        Returns:
            List of scope dictionaries

        Raises:
            requests.RequestException: If the HTTP request fails
        """
        try:
            url = f"{self.base_url}/pools/default/buckets/{bucket_name}/scopes"
            response = self.session.get(url, timeout=timeout)
            response.raise_for_status()

            data = response.json()
            scopes = data.get('scopes', [])

            self.logger.info(f"Retrieved {len(scopes)} scopes from bucket {bucket_name}")
            return scopes

        except requests.RequestException as e:
            self.logger.error(f"Failed to get scopes: {e}")
            raise

    def get_collections_in_scope(self, bucket_name: str, scope_name: str, timeout: int = 10) -> List[str]:
        """Get collections in a scope via HTTP API.

        Args:
            bucket_name: Name of the bucket
            scope_name: Name of the scope
            timeout: Request timeout in seconds

        Returns:
            List of collection names

        Raises:
            requests.RequestException: If the HTTP request fails
        """
        try:
            scopes = self.get_scopes_in_bucket(bucket_name, timeout)

            for scope in scopes:
                if scope.get('name') == scope_name:
                    collections = scope.get('collections', [])
                    collection_names = [col.get('name') for col in collections]
                    self.logger.info(f"Retrieved {len(collection_names)} collections from {bucket_name}.{scope_name}")
                    return collection_names

            return []

        except requests.RequestException as e:
            self.logger.error(f"Failed to get collections: {e}")
            raise

    def get_cluster_info_detailed(self, timeout: int = 10) -> Dict[str, Any]:
        """Get detailed cluster information including nodes and services.

        Args:
            timeout: Request timeout in seconds

        Returns:
            Detailed cluster information

        Raises:
            requests.RequestException: If the HTTP request fails
        """
        try:
            url = f"{self.base_url}/pools/default"
            response = self.session.get(url, timeout=timeout)
            response.raise_for_status()

            return response.json()

        except requests.RequestException as e:
            self.logger.error(f"Failed to get detailed cluster info: {e}")
            raise

    def get_indexes(self, timeout: int = 10) -> List[Dict[str, Any]]:
        """Get all indexes via N1QL system catalog.

        Args:
            timeout: Request timeout in seconds

        Returns:
            List of index dictionaries

        Raises:
            requests.RequestException: If the HTTP request fails
        """
        try:
            statement = """
                SELECT idx.*
                FROM system:indexes AS idx
                ORDER BY idx.keyspace_id, idx.name
            """

            result = self.execute_query(statement, timeout=timeout)

            if result.get('status') == 'success':
                indexes = result.get('results', [])
                self.logger.info(f"Retrieved {len(indexes)} indexes")
                return indexes
            else:
                self.logger.error(f"Query failed: {result.get('errors')}")
                return []

        except Exception as e:
            self.logger.error(f"Failed to get indexes: {e}")
            raise

    # KV Operations via N1QL Query Service (port 8093)
    # NOTE: Port 8092 Data Service API returns 403 Forbidden, so we use N1QL instead

    def get_document(self, bucket_name: str, scope_name: str, collection_name: str,
                     document_id: str, timeout: int = 10) -> Optional[Dict[str, Any]]:
        """Get a document by ID using N1QL query (port 8093).

        Uses N1QL instead of Data Service API (8092) which returns 403 Forbidden.

        Args:
            bucket_name: Name of the bucket
            scope_name: Name of the scope
            collection_name: Name of the collection
            document_id: Document ID
            timeout: Request timeout in seconds

        Returns:
            Document data or None if not found

        Raises:
            requests.RequestException: If the HTTP request fails
        """
        try:
            # Use N1QL query on port 8093 instead of Data Service API
            query = f"SELECT * FROM `{bucket_name}`.`{scope_name}`.`{collection_name}` USE KEYS ['{document_id}']"

            self.logger.debug(f"Getting document via N1QL: {document_id}")

            result = self.execute_query(query, timeout=timeout)

            if result.get('status') == 'success':
                results = result.get('results', [])
                if results:
                    # Remove the bucket wrapper and return just the document
                    doc = results[0]
                    # N1QL wraps result in bucket.scope.collection, extract it
                    if collection_name in doc:
                        return doc[collection_name]
                    return doc
                return None  # Document not found

            self.logger.error(f"Query failed: {result.get('errors')}")
            return None

        except Exception as e:
            self.logger.error(f"Failed to get document: {e}")
            raise

    def upsert_document(self, bucket_name: str, scope_name: str, collection_name: str,
                        document_id: str, document: Dict[str, Any], timeout: int = 10) -> bool:
        """Upsert a document using N1QL query (port 8093).

        Note: Requires query_insert permission (for new docs) and query_update permission (for existing docs).
        If only query_insert is available, this will work for new documents only.

        Args:
            bucket_name: Name of the bucket
            scope_name: Name of the scope
            collection_name: Name of the collection
            document_id: Document ID
            document: Document data
            timeout: Request timeout in seconds

        Returns:
            True if successful

        Raises:
            requests.RequestException: If the HTTP request fails or permissions are insufficient
        """
        try:
            import json
            doc_json = json.dumps(document)

            # Try INSERT first (only requires query_insert permission)
            insert_query = f"INSERT INTO `{bucket_name}`.`{scope_name}`.`{collection_name}` (KEY, VALUE) VALUES ('{document_id}', {doc_json})"

            self.logger.debug(f"Attempting INSERT for document via N1QL: {document_id}")
            result = self.execute_query(insert_query, timeout=timeout)

            if result.get('status') == 'success':
                self.logger.info(f"Successfully inserted document: {document_id}")
                return True

            # If INSERT failed due to duplicate key, try UPDATE (requires query_update permission)
            errors = result.get('errors', [])
            if errors and any('duplicate' in str(e).lower() for e in errors):
                self.logger.debug(f"Document exists, attempting UPDATE: {document_id}")

                # Build UPDATE SET clause from document fields
                set_clauses = [f"{key} = {json.dumps(value)}" for key, value in document.items()]
                set_clause = ', '.join(set_clauses)

                update_query = f"UPDATE `{bucket_name}`.`{scope_name}`.`{collection_name}` SET {set_clause} WHERE META().id = '{document_id}'"

                result = self.execute_query(update_query, timeout=timeout)

                if result.get('status') == 'success':
                    self.logger.info(f"Successfully updated document: {document_id}")
                    return True

            # Operation failed
            error_msgs = [e.get('msg', str(e)) for e in errors] if errors else ['Unknown error']
            self.logger.error(f"Upsert failed: {'; '.join(error_msgs)}")
            return False

        except Exception as e:
            self.logger.error(f"Failed to upsert document: {e}")
            raise

    def delete_document(self, bucket_name: str, scope_name: str, collection_name: str,
                        document_id: str, timeout: int = 10) -> bool:
        """Delete a document using N1QL query (port 8093).

        Uses N1QL instead of Data Service API (8092) which returns 403 Forbidden.

        Args:
            bucket_name: Name of the bucket
            scope_name: Name of the scope
            collection_name: Name of the collection
            document_id: Document ID
            timeout: Request timeout in seconds

        Returns:
            True if successful

        Raises:
            requests.RequestException: If the HTTP request fails
        """
        try:
            # Use N1QL DELETE on port 8093
            query = f"DELETE FROM `{bucket_name}`.`{scope_name}`.`{collection_name}` USE KEYS ['{document_id}']"

            self.logger.debug(f"Deleting document via N1QL: {document_id}")

            result = self.execute_query(query, timeout=timeout)

            if result.get('status') == 'success':
                mutation_count = result.get('metrics', {}).get('mutationCount', 0)
                if mutation_count > 0:
                    self.logger.info(f"Successfully deleted document: {document_id}")
                    return True
                return False  # Document didn't exist

            self.logger.error(f"Delete failed: {result.get('errors')}")
            return False

        except Exception as e:
            self.logger.error(f"Failed to delete document: {e}")
            raise

    def insert_document(self, bucket_name: str, scope_name: str, collection_name: str,
                        document_id: str, document: Dict[str, Any], timeout: int = 10) -> bool:
        """Insert a new document using N1QL query (port 8093).

        Fails if document already exists.

        Args:
            bucket_name: Name of the bucket
            scope_name: Name of the scope
            collection_name: Name of the collection
            document_id: Document ID
            document: Document data
            timeout: Request timeout in seconds

        Returns:
            True if successful, False if document exists

        Raises:
            requests.RequestException: If the HTTP request fails
        """
        try:
            import json
            doc_json = json.dumps(document)

            # Use N1QL INSERT on port 8093
            insert_query = f"INSERT INTO `{bucket_name}`.`{scope_name}`.`{collection_name}` (KEY, VALUE) VALUES ('{document_id}', {doc_json})"

            self.logger.debug(f"Inserting document via N1QL: {document_id}")
            result = self.execute_query(insert_query, timeout=timeout)

            if result.get('status') == 'success':
                self.logger.info(f"Successfully inserted document: {document_id}")
                return True

            # Check if it failed due to duplicate key
            errors = result.get('errors', [])
            if errors and any('duplicate' in str(e).lower() for e in errors):
                self.logger.debug(f"Document already exists: {document_id}")
                return False

            # Other error
            error_msgs = [e.get('msg', str(e)) for e in errors] if errors else ['Unknown error']
            self.logger.error(f"Insert failed: {'; '.join(error_msgs)}")
            return False

        except Exception as e:
            self.logger.error(f"Failed to insert document: {e}")
            raise

    def replace_document(self, bucket_name: str, scope_name: str, collection_name: str,
                         document_id: str, document: Dict[str, Any], timeout: int = 10) -> bool:
        """Replace an existing document using N1QL query (port 8093).

        Fails if document doesn't exist.

        Args:
            bucket_name: Name of the bucket
            scope_name: Name of the scope
            collection_name: Name of the collection
            document_id: Document ID
            document: Document data
            timeout: Request timeout in seconds

        Returns:
            True if successful, False if document doesn't exist

        Raises:
            requests.RequestException: If the HTTP request fails
        """
        try:
            import json

            # Build UPDATE SET clause from document fields
            set_clauses = [f"{key} = {json.dumps(value)}" for key, value in document.items()]
            set_clause = ', '.join(set_clauses)

            # Use N1QL UPDATE on port 8093
            update_query = f"UPDATE `{bucket_name}`.`{scope_name}`.`{collection_name}` SET {set_clause} WHERE META().id = '{document_id}'"

            self.logger.debug(f"Replacing document via N1QL: {document_id}")
            result = self.execute_query(update_query, timeout=timeout)

            if result.get('status') == 'success':
                mutation_count = result.get('metrics', {}).get('mutationCount', 0)
                if mutation_count > 0:
                    self.logger.info(f"Successfully replaced document: {document_id}")
                    return True
                # No rows updated means document doesn't exist
                self.logger.debug(f"Document not found for replace: {document_id}")
                return False

            # Operation failed
            errors = result.get('errors', [])
            error_msgs = [e.get('msg', str(e)) for e in errors] if errors else ['Unknown error']
            self.logger.error(f"Replace failed: {'; '.join(error_msgs)}")
            return False

        except Exception as e:
            self.logger.error(f"Failed to replace document: {e}")
            raise

    def lookup_in_document(self, bucket_name: str, scope_name: str, collection_name: str,
                           document_id: str, path: str, timeout: int = 10) -> Optional[Any]:
        """Lookup a specific field in a document using N1QL query (port 8093).

        Args:
            bucket_name: Name of the bucket
            scope_name: Name of the scope
            collection_name: Name of the collection
            document_id: Document ID
            path: Field path (e.g., 'field' or 'nested.field')
            timeout: Request timeout in seconds

        Returns:
            Field value or None if not found

        Raises:
            requests.RequestException: If the HTTP request fails
        """
        try:
            # Use N1QL to select specific field
            query = f"SELECT {path} FROM `{bucket_name}`.`{scope_name}`.`{collection_name}` USE KEYS ['{document_id}']"

            self.logger.debug(f"Looking up field '{path}' in document: {document_id}")

            result = self.execute_query(query, timeout=timeout)

            if result.get('status') == 'success':
                results = result.get('results', [])
                if results:
                    # Return the field value
                    return results[0].get(path)
                return None  # Document not found

            self.logger.error(f"Lookup failed: {result.get('errors')}")
            return None

        except Exception as e:
            self.logger.error(f"Failed to lookup in document: {e}")
            raise
