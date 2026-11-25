from supabase import create_client, Client
from app.config import settings

def get_supabase() -> Client:
    """Returns an authenticated Supabase client for database operations."""
    return create_client(settings.SUPABASE_URL, settings.active_supabase_key)

# Global singleton client instance
supabase_client: Client = get_supabase()
