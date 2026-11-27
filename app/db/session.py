from typing import Any
from supabase import create_client, Client
from app.config import settings

_cached_client: Client | None = None


def get_supabase() -> Client:
    """Returns an authenticated Supabase service-role client for backend database operations."""
    global _cached_client
    if _cached_client is None:
        key = settings.get_service_role_key()
        _cached_client = create_client(settings.SUPABASE_URL, key)
    return _cached_client


class _LazySupabaseClient:
    """Lazy proxy so module imports don't crash before service_role key is configured or mocked."""

    def __getattr__(self, name: str) -> Any:
        client = get_supabase()
        return getattr(client, name)


# Global singleton client instance (lazy)
supabase_client: Client = _LazySupabaseClient()  # type: ignore[assignment]
