import os
import base64
import json
import hashlib
from typing import Dict, Any, Optional
from cryptography.fernet import Fernet
from app.config import settings

def _derive_fernet_key() -> bytes:
    """
    Derives a stable 32-byte URL-safe base64-encoded key for Fernet encryption
    from active backend secrets.
    """
    secret = (
        getattr(settings, "MCP_ENCRYPTION_KEY", None) or
        (settings.SUPABASE_SERVICE_ROLE_KEY if settings.is_service_role_configured else None) or
        settings.SUPABASE_KEY or
        "squad-universal-mcp-encryption-secret-key-32b"
    )
    digest = hashlib.sha256(secret.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)

_CIPHER = Fernet(_derive_fernet_key())

def encrypt_credentials(credentials: Dict[str, Any]) -> str:
    """
    Encrypts a dictionary of credentials (e.g. tokens, api_keys, refresh_tokens)
    into a secure Fernet token string before saving to database.
    """
    if not credentials:
        return ""
    raw_json = json.dumps(credentials)
    encrypted_bytes = _CIPHER.encrypt(raw_json.encode("utf-8"))
    return encrypted_bytes.decode("utf-8")

def decrypt_credentials(encrypted_text: Optional[str]) -> Dict[str, Any]:
    """
    Decrypts an encrypted Fernet token string back into the raw credentials dictionary.
    Used strictly in backend memory for MCP tool execution.
    """
    if not encrypted_text:
        return {}
    try:
        decrypted_bytes = _CIPHER.decrypt(encrypted_text.encode("utf-8"))
        return json.loads(decrypted_bytes.decode("utf-8"))
    except Exception as e:
        # If decryption fails (e.g. key changed), log and return empty
        return {}

def mask_credential(val: Optional[str]) -> str:
    """
    Masks an API key or token for safe display (e.g. 'ghp_abc123...456').
    """
    if not val:
        return ""
    if len(val) <= 8:
        return "****"
    return f"{val[:4]}...{val[-4:]}"

def sanitize_connection(connection: Dict[str, Any]) -> Dict[str, Any]:
    """
    Sanitizes a connection record before returning it to the frontend.
    Strictly removes all encrypted and raw credentials.
    """
    safe = dict(connection)
    safe.pop("encrypted_credentials", None)
    safe.pop("credentials", None)
    
    # Add safe metadata indicator
    metadata = dict(safe.get("metadata") or {})
    metadata["has_credentials"] = bool(connection.get("encrypted_credentials"))
    safe["metadata"] = metadata
    return safe
