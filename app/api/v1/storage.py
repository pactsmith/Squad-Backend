import os
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status

from app.db.session import supabase_client
from app.security.auth import AuthenticatedPrincipal, get_authenticated_principal

router = APIRouter(prefix="/storage", tags=["Storage & Assets"])

_ALLOWED_BUCKETS = {"avatars", "attachments"}
_ALLOWED_CONTENT_TYPES = {
    "image/jpeg",
    "image/png",
    "image/webp",
    "image/gif",
    "application/pdf",
    "text/plain",
}
_MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB


def get_storage_client():
    return supabase_client.storage


def _build_user_scoped_path(
    verified_user_id: str,
    filename: Optional[str],
    custom_path: Optional[str],
) -> str:
    if custom_path is not None and custom_path.strip():
        clean_custom = custom_path.strip().replace("\\", "/")
        if clean_custom.startswith("/") or ".." in clean_custom.split("/"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid storage path",
            )
        if "/" in clean_custom:
            prefix, rest = clean_custom.split("/", 1)
            if prefix != verified_user_id or not rest:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Storage path must be scoped to the authenticated user",
                )
            return f"{verified_user_id}/{rest}"
        return f"{verified_user_id}/{clean_custom}"

    raw_ext = os.path.splitext(filename or "")[1].lstrip(".").lower()
    safe_ext = "".join(ch for ch in raw_ext if ch.isalnum())[:8] or "bin"
    return f"{verified_user_id}/{uuid.uuid4().hex[:12]}.{safe_ext}"


@router.post("/upload")
async def upload_asset(
    file: UploadFile = File(...),
    bucket: str = Form("avatars"),
    custom_path: Optional[str] = Form(None),
    principal: AuthenticatedPrincipal = Depends(get_authenticated_principal),
    storage=Depends(get_storage_client),
):
    """
    Upload an avatar or chat attachment to Supabase Storage scoped to the authenticated user.
    """
    if bucket not in _ALLOWED_BUCKETS:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unsupported storage bucket")

    content_type = (file.content_type or "application/octet-stream").split(";")[0].strip().lower()
    if content_type not in _ALLOWED_CONTENT_TYPES:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unsupported file content type")

    contents = await file.read()
    if len(contents) == 0 or len(contents) > _MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="File size must be between 1 byte and 10 MB")

    verified_user_id = str(principal.user_id)
    scoped_path = _build_user_scoped_path(verified_user_id, file.filename, custom_path)

    try:
        storage.from_(bucket).upload(
            scoped_path,
            contents,
            file_options={"content-type": content_type, "upsert": "true"},
        )
        public_url = storage.from_(bucket).get_public_url(scoped_path)
        return {"data": {"path": scoped_path, "public_url": public_url}}
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Storage upload failed: {str(e)}")
