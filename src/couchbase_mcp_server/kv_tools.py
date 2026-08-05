"""Key-value operation tool implementations for the Couchbase MCP server."""

import json
import logging
import os
import tempfile
from datetime import datetime
from typing import Any, Dict, Optional, List
from couchbase.cluster import Cluster
from couchbase.exceptions import (
    CouchbaseException,
    DocumentNotFoundException,
    DocumentExistsException,
)


class KVTools:
    """Handles all key-value operations."""

    def __init__(self, cluster: Cluster, config: Dict[str, Any], http_wrapper=None):
        """Initialize KV tools with a cluster instance and configuration.

        Args:
            cluster: Couchbase cluster instance
            config: Server configuration dictionary
            http_wrapper: Optional HTTP wrapper for faster operations
        """
        self.cluster = cluster
        self.config = config
        self.http_wrapper = http_wrapper
        self.logger = logging.getLogger(__name__)

        # Setup export directory
        self.export_dir = os.path.join(tempfile.gettempdir(), 'couchbase_mcp_docs_exports') # Using system temp directory for
        # exports, deletes all data when system is restarted or periodically cleaned, preventing storage bloat
        os.makedirs(self.export_dir, exist_ok=True)

    def get_document_by_id(
        self,
        bucket_name: str,
        document_id: str,
        scope_name: str = "_default",
        collection_name: str = "_default",
        summary_only: bool = False,
        fields: Optional[str] = None,
        max_content_length: int = 5000,
        export_to_file: bool = False,
        auto_export_threshold: int = 8000
    ) -> Dict[str, Any]:
        """
        Retrieve a single document by its ID.

        Args:
            bucket_name: Name of the bucket
            document_id: Document ID to retrieve
            scope_name: Name of the scope (default: '_default')
            collection_name: Name of the collection (default: '_default')
            summary_only: If True, return only metadata without full content (default: False)
            fields: Comma-separated list of specific fields to return (optional)
            max_content_length: Maximum string length for content before truncation (default: 5000 chars)
            export_to_file: If True, save document to file and return path (default: False)
            auto_export_threshold: Auto-export if document exceeds this size in bytes (default: 8000)
                                  Documents between max_content_length and auto_export_threshold are truncated

        Returns:
            Dictionary containing document content and metadata
        """
        try:
            self.logger.info(
                f"Getting document: {bucket_name}.{scope_name}.{collection_name}::{document_id}"
            )

            # Try HTTP wrapper first if available 
            doc_content = None
            cas_value = 0
            use_sdk = True

            if self.http_wrapper:
                try:
                    self.logger.debug("Attempting HTTP wrapper for document get")
                    # Use configured timeout for SSH tunnel connections
                    http_timeout = self.config.get('timeout_seconds', 30)
                    doc_content = self.http_wrapper.get_document(
                        bucket_name, scope_name, collection_name, document_id, timeout=http_timeout
                    )

                    if doc_content is None:
                        return {
                            'success': False,
                            'error': 'Document not found',
                            'error_type': 'DocumentNotFoundException',
                            'message': f'Document {document_id} not found'
                        }

                    # HTTP succeeded, don't use SDK
                    use_sdk = False
                    cas_value = 0  # HTTP doesn't return CAS
                except Exception as e:
                    # HTTP failed (likely 403 permission issue), fall back to SDK
                    self.logger.debug(f"HTTP wrapper failed ({e}), falling back to SDK")
                    use_sdk = True

            if use_sdk:
                # Use SDK (fallback or if HTTP not available)
                self.logger.debug("Using SDK for document get")
                bucket = self.cluster.bucket(bucket_name)
                scope = bucket.scope(scope_name)
                collection = scope.collection(collection_name)

                # Use cluster-level timeout (respects CB_TIMEOUT_SECONDS from environment)
                sdk_timeout = self.config.get('timeout_seconds', 30)
                get_options = GetOptions(timeout=timedelta(seconds=sdk_timeout))
                result = collection.get(document_id, get_options)
                doc_content = result.content_as[dict]
                cas_value = result.cas

            # Calculate document size
            content_str = json.dumps(doc_content, indent=2)
            content_size = len(content_str)
            is_large = content_size > max_content_length
            should_auto_export = content_size > auto_export_threshold

            # Build response
            response = {
                'success': True,
                'document_id': document_id,
                'bucket': bucket_name,
                'scope': scope_name,
                'collection': collection_name,
                'cas': cas_value,
            }

            # Export to file if requested or auto-export for large documents
            if export_to_file or (should_auto_export and not summary_only and not fields):
                # Generate safe filename
                safe_id = document_id.replace('/', '_').replace(':', '_')
                timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
                filename = f"{timestamp}_{safe_id}.json"
                filepath = os.path.join(self.export_dir, filename)

                # Write to file
                with open(filepath, 'w') as f:
                    json.dump(doc_content, f, indent=2)

                # Generate preview (first 500 chars)
                preview = content_str[:500] + '...' if len(content_str) > 500 else content_str

                response.update({
                    'exported_to_file': True,
                    'file_path': filepath,
                    'content_size_bytes': content_size,
                    'field_count': len(doc_content),
                    'fields': list(doc_content.keys()),
                    'preview': preview,
                    'message': f'Document exported to file: {filepath} (size: {content_size} bytes)',
                    'note': 'Full document saved to file. Use file operations or lookup_in_document tool for specific content.'
                })
                return response

            # Summary mode - return only metadata
            if summary_only:
                response.update({
                    'content_size_bytes': content_size,
                    'field_count': len(doc_content),
                    'fields': list(doc_content.keys()),
                    'message': f'Document summary retrieved (size: {content_size} bytes, {len(doc_content)} fields)',
                    'note': 'Content omitted. Use summary_only=False to retrieve full content or specify fields parameter.'
                })
                return response

            # Field filtering
            if fields:
                field_list = [f.strip() for f in fields.split(',')]
                filtered_content = {k: v for k, v in doc_content.items() if k in field_list}
                response['content'] = filtered_content
                response['message'] = f'Document retrieved (fields: {", ".join(field_list)})'
                return response

            # Full content with size warning
            if is_large:
                # Truncate content to avoid MCP token limits
                truncated_str = content_str[:max_content_length]
                try:
                    # Try to parse truncated JSON back to dict
                    truncated_content = json.loads(truncated_str) if truncated_str.endswith('}') else None
                except:
                    truncated_content = None

                response.update({
                    'content': truncated_content if truncated_content else f"[TRUNCATED - {content_size} bytes]\n{truncated_str}",
                    'content_size_bytes': content_size,
                    'truncated': True,
                    'message': f'Large document retrieved and TRUNCATED ({content_size} bytes → {max_content_length} bytes)',
                    'warning': f'Content truncated at {max_content_length} bytes to avoid token limits',
                    'suggestion': 'Use export_to_file=True, summary_only=True, or specify fields parameter',
                    'example_fields': list(doc_content.keys())[:10]  # Show first 10 fields
                })
            else:
                response['content'] = doc_content
                response['message'] = f'Document retrieved successfully'

            return response

        except DocumentNotFoundException:
            self.logger.warning(f"Document not found: {document_id}")
            return {
                'success': False,
                'error': f'Document not found: {document_id}',
                'error_type': 'DocumentNotFoundException',
                'message': f'Document {document_id} not found'
            }
        except CouchbaseException as e:
            self.logger.error(f"Error retrieving document: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__,
                'message': f'Failed to retrieve document'
            }
        except Exception as e:
            self.logger.error(f"Unexpected error: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__
            }

    def upsert_document_by_id(
        self,
        bucket_name: str,
        document_id: str,
        content: Dict[str, Any],
        scope_name: str = "_default",
        collection_name: str = "_default",
        confirmed: bool = False
    ) -> Dict[str, Any]:
        """
        Insert or update a document.

        IMPORTANT: This operation requires user confirmation. When confirmed=False,
        returns a preview for user approval.

        Args:
            bucket_name: Name of the bucket
            document_id: Document ID
            content: Document content (JSON object)
            scope_name: Name of the scope (default: '_default')
            collection_name: Name of the collection (default: '_default')
            confirmed: Set to true after user confirms (default: false)

        Returns:
            Dictionary with operation result or preview
        """
        # Confirmation workflow
        if not confirmed:
            return {
                'requires_confirmation': True,
                'action': 'UPSERT_DOCUMENT',
                'preview': {
                    'bucket': bucket_name,
                    'scope': scope_name,
                    'collection': collection_name,
                    'document_id': document_id,
                    'content': content,
                    'operation': 'insert or update'
                },
                'message': 'CONFIRMATION REQUIRED: This will insert or update a document.',
                'next_step': 'To proceed, call this tool again with confirmed=True',
                'warning': 'This operation will overwrite the document if it already exists'
            }

        try:
            self.logger.info(
                f"Upserting document: {bucket_name}.{scope_name}.{collection_name}::{document_id}"
            )

            # Try HTTP wrapper first if available 
            if self.http_wrapper:
                try:
                    self.logger.debug("Attempting HTTP wrapper for document upsert")
                    # Use configured timeout for SSH tunnel connections
                    http_timeout = self.config.get('timeout_seconds', 30)
                    success = self.http_wrapper.upsert_document(
                        bucket_name, scope_name, collection_name, document_id, content, timeout=http_timeout
                    )

                    if success:
                        return {
                            'success': True,
                            'operation': 'upsert',
                            'document_id': document_id,
                            'bucket': bucket_name,
                            'scope': scope_name,
                            'collection': collection_name,
                            'cas': 0,  # HTTP doesn't return CAS
                            'message': f'Document upserted successfully'
                        }
                except Exception as e:
                    # HTTP failed (likely 403 permission issue), fall back to SDK
                    self.logger.debug(f"HTTP wrapper failed ({e}), falling back to SDK")

            # Use SDK (fallback or if HTTP failed)
            self.logger.debug("Using SDK for document upsert")
            bucket = self.cluster.bucket(bucket_name)
            scope = bucket.scope(scope_name)
            collection = scope.collection(collection_name)

            # Use cluster-level timeout (respects CB_TIMEOUT_SECONDS from environment)
            sdk_timeout = self.config.get('timeout_seconds', 30)
            upsert_opts = UpsertOptions(timeout=timedelta(seconds=sdk_timeout))
            result = collection.upsert(document_id, content, upsert_opts)

            return {
                'success': True,
                'operation': 'upsert',
                'document_id': document_id,
                'bucket': bucket_name,
                'scope': scope_name,
                'collection': collection_name,
                'cas': result.cas,
                'message': f'Document upserted successfully'
            }

        except CouchbaseException as e:
            self.logger.error(f"Error upserting document: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__,
                'message': f'Failed to upsert document'
            }
        except Exception as e:
            self.logger.error(f"Unexpected error: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__
            }

    def insert_document_by_id(
        self,
        bucket_name: str,
        document_id: str,
        content: Dict[str, Any],
        scope_name: str = "_default",
        collection_name: str = "_default",
        confirmed: bool = False
    ) -> Dict[str, Any]:
        """
        Insert a new document (fails if document already exists).

        IMPORTANT: This operation requires user confirmation. When confirmed=False,
        returns a preview for user approval.

        Args:
            bucket_name: Name of the bucket
            document_id: Document ID
            content: Document content (JSON object)
            scope_name: Name of the scope (default: '_default')
            collection_name: Name of the collection (default: '_default')
            confirmed: Set to true after user confirms (default: false)

        Returns:
            Dictionary with operation result or preview
        """
        # Confirmation workflow
        if not confirmed:
            return {
                'requires_confirmation': True,
                'action': 'INSERT_DOCUMENT',
                'preview': {
                    'bucket': bucket_name,
                    'scope': scope_name,
                    'collection': collection_name,
                    'document_id': document_id,
                    'content': content,
                    'operation': 'insert (create new only)'
                },
                'message': 'CONFIRMATION REQUIRED: This will insert a new document.',
                'next_step': 'To proceed, call this tool again with confirmed=True',
                'warning': 'Operation will fail if document already exists'
            }

        try:
            self.logger.info(
                f"Inserting document: {bucket_name}.{scope_name}.{collection_name}::{document_id}"
            )

            # Try HTTP wrapper first if available 
            if self.http_wrapper:
                try:
                    self.logger.debug("Attempting HTTP wrapper for document insert")
                    # Use configured timeout for SSH tunnel connections
                    http_timeout = self.config.get('timeout_seconds', 30)
                    success = self.http_wrapper.insert_document(
                        bucket_name, scope_name, collection_name, document_id, content, timeout=http_timeout
                    )

                    if success:
                        return {
                            'success': True,
                            'operation': 'insert',
                            'document_id': document_id,
                            'bucket': bucket_name,
                            'scope': scope_name,
                            'collection': collection_name,
                            'cas': 0,  # HTTP doesn't return CAS
                            'message': f'Document inserted successfully'
                        }
                    else:
                        # Document already exists
                        return {
                            'success': False,
                            'error': f'Document already exists: {document_id}',
                            'error_type': 'DocumentExistsException',
                            'message': f'Document {document_id} already exists. Use upsert or replace instead.'
                        }
                except Exception as e:
                    # HTTP failed, fall back to SDK
                    self.logger.debug(f"HTTP wrapper failed ({e}), falling back to SDK")

            # Use SDK (fallback or if HTTP failed)
            self.logger.debug("Using SDK for document insert")
            bucket = self.cluster.bucket(bucket_name)
            scope = bucket.scope(scope_name)
            collection = scope.collection(collection_name)

            # Use cluster-level timeout (respects CB_TIMEOUT_SECONDS from environment)
            sdk_timeout = self.config.get('timeout_seconds', 30)
            insert_opts = InsertOptions(timeout=timedelta(seconds=sdk_timeout))
            result = collection.insert(document_id, content, insert_opts)

            return {
                'success': True,
                'operation': 'insert',
                'document_id': document_id,
                'bucket': bucket_name,
                'scope': scope_name,
                'collection': collection_name,
                'cas': result.cas,
                'message': f'Document inserted successfully'
            }

        except DocumentExistsException:
            self.logger.warning(f"Document already exists: {document_id}")
            return {
                'success': False,
                'error': f'Document already exists: {document_id}',
                'error_type': 'DocumentExistsException',
                'message': f'Document {document_id} already exists. Use upsert or replace instead.'
            }
        except CouchbaseException as e:
            self.logger.error(f"Error inserting document: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__,
                'message': f'Failed to insert document'
            }
        except Exception as e:
            self.logger.error(f"Unexpected error: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__
            }

    def replace_document_by_id(
        self,
        bucket_name: str,
        document_id: str,
        content: Dict[str, Any],
        scope_name: str = "_default",
        collection_name: str = "_default",
        cas: Optional[int] = None,
        confirmed: bool = False
    ) -> Dict[str, Any]:
        """
        Replace an existing document (fails if document doesn't exist).

        IMPORTANT: This operation requires user confirmation. When confirmed=False,
        returns a preview for user approval.

        Args:
            bucket_name: Name of the bucket
            document_id: Document ID
            content: Document content (JSON object)
            scope_name: Name of the scope (default: '_default')
            collection_name: Name of the collection (default: '_default')
            cas: CAS value for optimistic locking (optional)
            confirmed: Set to true after user confirms (default: false)

        Returns:
            Dictionary with operation result or preview
        """
        # Confirmation workflow
        if not confirmed:
            preview = {
                'bucket': bucket_name,
                'scope': scope_name,
                'collection': collection_name,
                'document_id': document_id,
                'content': content,
                'operation': 'replace (update existing only)'
            }
            if cas:
                preview['cas_check'] = cas
                preview['warning'] = 'CAS value will be checked for optimistic locking'

            return {
                'requires_confirmation': True,
                'action': 'REPLACE_DOCUMENT',
                'preview': preview,
                'message': 'CONFIRMATION REQUIRED: This will replace an existing document.',
                'next_step': 'To proceed, call this tool again with confirmed=True',
                'warning': 'Operation will fail if document does not exist'
            }

        try:
            self.logger.info(
                f"Replacing document: {bucket_name}.{scope_name}.{collection_name}::{document_id}"
            )

            # Try HTTP wrapper first if available and no CAS 
            # Note: CAS requires SDK as HTTP wrapper doesn't support optimistic locking
            if self.http_wrapper and cas is None:
                try:
                    self.logger.debug("Attempting HTTP wrapper for document replace")
                    # Use configured timeout for SSH tunnel connections
                    http_timeout = self.config.get('timeout_seconds', 30)
                    success = self.http_wrapper.replace_document(
                        bucket_name, scope_name, collection_name, document_id, content, timeout=http_timeout
                    )

                    if success:
                        return {
                            'success': True,
                            'operation': 'replace',
                            'document_id': document_id,
                            'bucket': bucket_name,
                            'scope': scope_name,
                            'collection': collection_name,
                            'cas': 0,  # HTTP doesn't return CAS
                            'message': f'Document replaced successfully'
                        }
                    else:
                        # Document not found
                        return {
                            'success': False,
                            'error': f'Document not found: {document_id}',
                            'error_type': 'DocumentNotFoundException',
                            'message': f'Document {document_id} does not exist. Use insert or upsert instead.'
                        }
                except Exception as e:
                    # HTTP failed, fall back to SDK
                    self.logger.debug(f"HTTP wrapper failed ({e}), falling back to SDK")

            # Use SDK (fallback, if HTTP failed, or if CAS specified)
            self.logger.debug("Using SDK for document replace")
            bucket = self.cluster.bucket(bucket_name)
            scope = bucket.scope(scope_name)
            collection = scope.collection(collection_name)

            # Use cluster-level timeout (respects CB_TIMEOUT_SECONDS from environment)
            sdk_timeout = self.config.get('timeout_seconds', 30)
            if cas:
                from couchbase.options import ReplaceOptions
                result = collection.replace(document_id, content, ReplaceOptions(cas=cas, timeout=timedelta(seconds=sdk_timeout)))
            else:
                result = collection.replace(document_id, content, ReplaceOptions(timeout=timedelta(seconds=sdk_timeout)))

            return {
                'success': True,
                'operation': 'replace',
                'document_id': document_id,
                'bucket': bucket_name,
                'scope': scope_name,
                'collection': collection_name,
                'cas': result.cas,
                'message': f'Document replaced successfully'
            }

        except DocumentNotFoundException:
            self.logger.warning(f"Document not found: {document_id}")
            return {
                'success': False,
                'error': f'Document not found: {document_id}',
                'error_type': 'DocumentNotFoundException',
                'message': f'Document {document_id} does not exist. Use insert or upsert instead.'
            }
        except CouchbaseException as e:
            self.logger.error(f"Error replacing document: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__,
                'message': f'Failed to replace document'
            }
        except Exception as e:
            self.logger.error(f"Unexpected error: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__
            }

    def delete_document_by_id(
        self,
        bucket_name: str,
        document_id: str,
        scope_name: str = "_default",
        collection_name: str = "_default",
        confirmed: bool = False
    ) -> Dict[str, Any]:
        """
        Delete a document.

        IMPORTANT: This operation requires user confirmation. When confirmed=False,
        returns a preview for user approval.

        Args:
            bucket_name: Name of the bucket
            document_id: Document ID to delete
            scope_name: Name of the scope (default: '_default')
            collection_name: Name of the collection (default: '_default')
            confirmed: Set to true after user confirms (default: false)

        Returns:
            Dictionary with operation result or preview
        """
        # Confirmation workflow
        if not confirmed:
            return {
                'requires_confirmation': True,
                'action': 'DELETE_DOCUMENT',
                'preview': {
                    'bucket': bucket_name,
                    'scope': scope_name,
                    'collection': collection_name,
                    'document_id': document_id,
                    'operation': 'delete (permanent)'
                },
                'message': 'CONFIRMATION REQUIRED: This will permanently delete the document.',
                'next_step': 'To proceed, call this tool again with confirmed=True',
                'warning': 'This operation cannot be undone'
            }

        try:
            self.logger.info(
                f"Deleting document: {bucket_name}.{scope_name}.{collection_name}::{document_id}"
            )

            # Try HTTP wrapper first if available 
            if self.http_wrapper:
                try:
                    self.logger.debug("Attempting HTTP wrapper for document delete")
                    # Use configured timeout for SSH tunnel connections
                    http_timeout = self.config.get('timeout_seconds', 30)
                    success = self.http_wrapper.delete_document(
                        bucket_name, scope_name, collection_name, document_id, timeout=http_timeout
                    )

                    if not success:
                        return {
                            'success': False,
                            'error': f'Document not found: {document_id}',
                            'error_type': 'DocumentNotFoundException',
                            'message': f'Document {document_id} does not exist'
                        }

                    return {
                        'success': True,
                        'operation': 'delete',
                        'document_id': document_id,
                        'bucket': bucket_name,
                        'scope': scope_name,
                        'collection': collection_name,
                        'cas': 0,  # HTTP doesn't return CAS
                        'message': f'Document deleted successfully'
                    }
                except Exception as e:
                    # HTTP failed (likely 403 permission issue), fall back to SDK
                    self.logger.debug(f"HTTP wrapper failed ({e}), falling back to SDK")

            # Use SDK (fallback or if HTTP failed)
            self.logger.debug("Using SDK for document delete")
            bucket = self.cluster.bucket(bucket_name)
            scope = bucket.scope(scope_name)
            collection = scope.collection(collection_name)

            # Use cluster-level timeout (respects CB_TIMEOUT_SECONDS from environment)
            sdk_timeout = self.config.get('timeout_seconds', 30)
            remove_opts = RemoveOptions(timeout=timedelta(seconds=sdk_timeout))
            result = collection.remove(document_id, remove_opts)

            return {
                'success': True,
                'operation': 'delete',
                'document_id': document_id,
                'bucket': bucket_name,
                'scope': scope_name,
                'collection': collection_name,
                'cas': result.cas,
                'message': f'Document deleted successfully'
            }

        except DocumentNotFoundException:
            self.logger.warning(f"Document not found: {document_id}")
            return {
                'success': False,
                'error': f'Document not found: {document_id}',
                'error_type': 'DocumentNotFoundException',
                'message': f'Document {document_id} does not exist'
            }
        except CouchbaseException as e:
            self.logger.error(f"Error deleting document: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__,
                'message': f'Failed to delete document'
            }
        except Exception as e:
            self.logger.error(f"Unexpected error: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__
            }

    def lookup_in_document(
        self,
        bucket_name: str,
        document_id: str,
        path: str,
        scope_name: str = "_default",
        collection_name: str = "_default"
    ) -> Dict[str, Any]:
        """
        Look up specific content within a document without fetching the entire document.
        Uses JSON path notation to extract specific fields or nested values.

        Args:
            bucket_name: Name of the bucket
            document_id: Document ID to query
            path: JSON path to the desired field (e.g., 'accountId', 'invoiceDetails.invoiceNumber')
            scope_name: Name of the scope (default: '_default')
            collection_name: Name of the collection (default: '_default')

        Returns:
            Dictionary containing the requested value and metadata
        """
        try:
            self.logger.info(
                f"Looking up path '{path}' in document: {bucket_name}.{scope_name}.{collection_name}::{document_id}"
            )

            # Try HTTP wrapper first if available 
            if self.http_wrapper:
                try:
                    self.logger.debug("Attempting HTTP wrapper for document lookup")
                    # Use configured timeout for SSH tunnel connections
                    http_timeout = self.config.get('timeout_seconds', 30)
                    value = self.http_wrapper.lookup_in_document(
                        bucket_name, scope_name, collection_name, document_id, path, timeout=http_timeout
                    )

                    if value is not None:
                        # Calculate size of result
                        import json
                        result_str = json.dumps(value) if not isinstance(value, (str, int, float, bool, type(None))) else str(value)
                        result_size = len(result_str)

                        return {
                            'success': True,
                            'document_id': document_id,
                            'path': path,
                            'value': value,
                            'value_type': type(value).__name__,
                            'value_size_bytes': result_size,
                            'cas': 0,  # HTTP doesn't return CAS
                            'message': f'Successfully retrieved value at path: {path}'
                        }
                    else:
                        # Document or path not found
                        return {
                            'success': False,
                            'error': f'Path not found or document not found: {path}',
                            'message': f'Could not retrieve value at path: {path}'
                        }
                except Exception as e:
                    # HTTP failed, fall back to SDK
                    self.logger.debug(f"HTTP wrapper failed ({e}), falling back to SDK")

            # Use SDK (fallback or if HTTP failed)
            self.logger.debug("Using SDK for document lookup")
            bucket = self.cluster.bucket(bucket_name)
            scope = bucket.scope(scope_name)
            collection = scope.collection(collection_name)

            # Get full document with cluster-level timeout (respects CB_TIMEOUT_SECONDS from environment)
            sdk_timeout = self.config.get('timeout_seconds', 30)
            get_options = GetOptions(timeout=timedelta(seconds=sdk_timeout))
            result = collection.get(document_id, get_options)
            doc_content = result.content_as[dict]

            # Navigate the path
            path_parts = path.split('.')
            current_value = doc_content
            traversed_path = []

            for part in path_parts:
                traversed_path.append(part)
                if isinstance(current_value, dict):
                    if part in current_value:
                        current_value = current_value[part]
                    else:
                        return {
                            'success': False,
                            'error': f'Path not found: {".".join(traversed_path)}',
                            'available_keys': list(current_value.keys()) if isinstance(current_value, dict) else None,
                            'message': f'Field "{part}" not found in document'
                        }
                elif isinstance(current_value, list):
                    try:
                        index = int(part)
                        current_value = current_value[index]
                    except (ValueError, IndexError) as e:
                        return {
                            'success': False,
                            'error': f'Invalid array index: {part}',
                            'array_length': len(current_value),
                            'message': f'Cannot access index "{part}" in array'
                        }
                else:
                    return {
                        'success': False,
                        'error': f'Cannot navigate further at: {".".join(traversed_path[:-1])}',
                        'value_type': type(current_value).__name__,
                        'message': f'Value is {type(current_value).__name__}, cannot access "{part}"'
                    }

            # Calculate size of result
            result_str = json.dumps(current_value) if not isinstance(current_value, (str, int, float, bool, type(None))) else str(current_value)
            result_size = len(result_str)

            return {
                'success': True,
                'document_id': document_id,
                'path': path,
                'value': current_value,
                'value_type': type(current_value).__name__,
                'value_size_bytes': result_size,
                'cas': result.cas,
                'message': f'Successfully retrieved value at path: {path}'
            }

        except DocumentNotFoundException:
            self.logger.warning(f"Document not found: {document_id}")
            return {
                'success': False,
                'error': f'Document not found: {document_id}',
                'error_type': 'DocumentNotFoundException',
                'message': f'Document {document_id} not found'
            }
        except CouchbaseException as e:
            self.logger.error(f"Error looking up content: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__,
                'message': 'Failed to lookup content in document'
            }
        except Exception as e:
            self.logger.error(f"Unexpected error: {e}", exc_info=True)
            return {
                'success': False,
                'error': str(e),
                'error_type': type(e).__name__
            }
