import os
import json
from pathlib import Path
from typing import List
from dotenv import load_dotenv

# Enforce absolute path resolution for .env relative to this config file's location
ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
load_dotenv(dotenv_path=ENV_PATH)

class Settings:
    PORT: int = int(os.getenv("PORT", "8000"))
    HOST: str = os.getenv("HOST", "0.0.0.0")
    
    cors_raw = os.getenv("CORS_ORIGINS", '["http://localhost:3000","http://127.0.0.1:3000"]')
    try:
        CORS_ORIGINS: List[str] = json.loads(cors_raw)
    except Exception:
        CORS_ORIGINS: List[str] = ["http://localhost:3000", "http://127.0.0.1:3000"]
        
    SUPABASE_URL: str = os.getenv("SUPABASE_URL", "https://outbmonhyuxstqgcgnix.supabase.co")
    SUPABASE_KEY: str = os.getenv("SUPABASE_KEY", "")
    SUPABASE_SERVICE_ROLE_KEY: str = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")
    
    @property
    def active_supabase_key(self) -> str:
        return self.SUPABASE_SERVICE_ROLE_KEY or self.SUPABASE_KEY
        
    AGENT_ENGINE: str = os.getenv("AGENT_ENGINE", "mock")

settings = Settings()
