import os
import json
from pathlib import Path
from typing import List
from dotenv import load_dotenv

# Enforce absolute path resolution for .env relative to this config file's location
ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
load_dotenv(dotenv_path=ENV_PATH)

_PLACEHOLDER_SUBSTRINGS = ("placeholder", "your-", "your_", "your-service-role-key", "your_service_role_key")


def is_placeholder_secret(val: str | None) -> bool:
    """Check if a secret string is empty, null, or a template placeholder."""
    low = (val or "").strip().lower()
    return not low or any(p in low for p in _PLACEHOLDER_SUBSTRINGS) or low in ("none", "null")


class Settings:
    @property
    def PORT(self) -> int:
        return int(os.getenv("PORT", "8000"))

    @property
    def HOST(self) -> str:
        return os.getenv("HOST", "0.0.0.0")

    @property
    def CORS_ORIGINS(self) -> List[str]:
        cors_raw = os.getenv("CORS_ORIGINS", '["http://localhost:3000","http://127.0.0.1:3000"]')
        try:
            return json.loads(cors_raw)
        except Exception:
            return ["http://localhost:3000", "http://127.0.0.1:3000"]

    @property
    def SUPABASE_URL(self) -> str:
        return os.getenv("SUPABASE_URL", "https://outbmonhyuxstqgcgnix.supabase.co")

    @property
    def SUPABASE_KEY(self) -> str:
        return os.getenv("SUPABASE_KEY", "")

    @property
    def SUPABASE_ANON_KEY(self) -> str:
        return os.getenv("SUPABASE_ANON_KEY", os.getenv("SUPABASE_KEY", ""))

    @property
    def SUPABASE_SERVICE_ROLE_KEY(self) -> str:
        return os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")

    @property
    def is_service_role_configured(self) -> bool:
        """Check if a genuine, non-placeholder service-role key is present."""
        return not is_placeholder_secret(self.SUPABASE_SERVICE_ROLE_KEY)

    def get_service_role_key(self) -> str:
        """
        Return the verified service-role key for backend operations and privileged RPCs.
        Raises a clear configuration error if missing or placeholder, never silently falling back to anon key.
        """
        if not self.is_service_role_configured:
            raise RuntimeError(
                "SUPABASE_SERVICE_ROLE_KEY is required for backend operations and privileged workflow RPCs "
                "(claim_message_workflow, renew_message_workflow_lease, persist_agent_reply_fenced, finish_message_workflow), "
                "but is currently missing or set to a placeholder in Squad-Backend/.env. "
                "Please configure a valid service_role secret key from your Supabase Dashboard "
                "(Project Settings -> API -> Project API keys -> service_role secret)."
            )
        return self.SUPABASE_SERVICE_ROLE_KEY.strip()

    @property
    def active_supabase_key(self) -> str:
        """
        Backend client key selection.
        Enforces service-role key; never silently falls back to an anon key for backend operations.
        """
        return self.get_service_role_key()

    @property
    def AGENT_ENGINE(self) -> str:
        return os.getenv("AGENT_ENGINE", "mock")

settings = Settings()
