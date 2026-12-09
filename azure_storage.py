import os
import json
from dotenv import load_dotenv
from azure.storage.blob import BlobServiceClient

load_dotenv()

CONNECTION_STRING = os.getenv("AZURE_STORAGE_CONNECTION_STRING")
CONTAINER_NAME = os.getenv("AZURE_CONTAINER_NAME", "pdf-documents")

# Initialize Azure Client with fast timeouts so uploads don't hang
blob_service_client = None
if CONNECTION_STRING:
    try:
        blob_service_client = BlobServiceClient.from_connection_string(
            CONNECTION_STRING,
            connection_timeout=15,
            read_timeout=60,
            retry_total=1,
        )
        container_client = blob_service_client.get_container_client(CONTAINER_NAME)
        if not container_client.exists():
            container_client.create_container()
            print(f"✓ Created Azure container: {CONTAINER_NAME}")
    except Exception as e:
        print(f"Azure connection warning: {e}")


def upload_bytes_to_azure(data_bytes, user_id, filename):
    """Uploads in-memory bytes/data directly to Azure Blob Storage (Zero local disk usage)."""
    if not blob_service_client:
        return None
    try:
        blob_name = f"user_{user_id}/{filename}"
        blob_client = blob_service_client.get_blob_client(container=CONTAINER_NAME, blob=blob_name)
        blob_client.upload_blob(data_bytes, overwrite=True, max_concurrency=2, timeout=120)
        print(f"✓ Stored in Azure Cloud: {blob_name}")
        return blob_name
    except Exception as e:
        print(f"Azure upload failed: {e}")
        return None


def get_blob_text(user_id, filename):
    """Downloads text/JSON directly from Azure into memory."""
    if not blob_service_client:
        return None
    try:
        blob_name = f"user_{user_id}/{filename}"
        blob_client = blob_service_client.get_blob_client(container=CONTAINER_NAME, blob=blob_name)
        if not blob_client.exists(timeout=10):
            return None
        content_bytes = blob_client.download_blob(timeout=60).readall()
        return content_bytes.decode("utf-8")
    except Exception as e:
        print(f"Azure download failed: {e}")
        return None


def blob_exists(user_id, filename):
    """Checks if a document already exists in Azure Blob Storage."""
    if not blob_service_client:
        return False
    try:
        blob_name = f"user_{user_id}/{filename}"
        blob_client = blob_service_client.get_blob_client(container=CONTAINER_NAME, blob=blob_name)
        return blob_client.exists(timeout=10)
    except Exception:
        return False


def delete_from_azure(user_id, filename):
    """Deletes a file directly from Azure Blob Storage."""
    if not blob_service_client:
        return False
    try:
        blob_name = f"user_{user_id}/{filename}"
        blob_client = blob_service_client.get_blob_client(container=CONTAINER_NAME, blob=blob_name)
        if blob_client.exists():
            blob_client.delete_blob()
            print(f"✓ Removed from Azure Cloud: {blob_name}")
        return True
    except Exception as e:
        print(f"Azure delete warning: {e}")
        return False