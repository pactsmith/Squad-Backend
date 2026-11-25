from fastapi import APIRouter, UploadFile, File, Form, HTTPException
from typing import Optional
import uuid
from app.db.session import supabase_client

router = APIRouter(prefix="/storage", tags=["Storage & Assets"])

@router.post("/upload")
async def upload_asset(
    file: UploadFile = File(...),
    bucket: str = Form("avatars"),
    custom_path: Optional[str] = Form(None)
):
    """
    Upload an avatar or chat attachment to Supabase Storage.
    Returns the public URL.
    """
    try:
        contents = await file.read()
        file_ext = file.filename.split(".")[-1] if "." in file.filename else "bin"
        file_name = custom_path or f"{uuid.uuid4().hex[:12]}.{file_ext}"

        res = supabase_client.storage.from_(bucket).upload(
            file_name,
            contents,
            file_options={"content-type": file.content_type or "application/octet-stream", "upsert": "true"}
        )

        public_url = supabase_client.storage.from_(bucket).get_public_url(file_name)
        return {"data": {"path": file_name, "public_url": public_url}}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Storage upload failed: {str(e)}")
