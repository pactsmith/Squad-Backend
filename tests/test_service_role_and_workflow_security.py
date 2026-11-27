from __future__ import annotations

import os
import pytest
from app.config import Settings, is_placeholder_secret
import app.db.session as session_mod


def test_is_placeholder_secret_detection() -> None:
    """Verify placeholder secrets are strictly detected."""
    assert is_placeholder_secret("") is True
    assert is_placeholder_secret("   ") is True
    assert is_placeholder_secret(None) is True
    assert is_placeholder_secret("your_service_role_key_here") is True
    assert is_placeholder_secret("your-service-role-key") is True
    assert is_placeholder_secret("PLACEHOLDER") is True
    assert is_placeholder_secret("eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.valid.token") is False


def test_settings_never_silently_falls_back_to_anon_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify get_service_role_key and active_supabase_key never fall back to SUPABASE_KEY."""
    monkeypatch.setenv("SUPABASE_KEY", "anon-key-12345")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "your_service_role_key_placeholder")

    test_settings = Settings()
    assert test_settings.is_service_role_configured is False

    with pytest.raises(RuntimeError) as exc_info:
        _ = test_settings.get_service_role_key()
    assert "SUPABASE_SERVICE_ROLE_KEY is required" in str(exc_info.value)

    with pytest.raises(RuntimeError) as exc_info_active:
        _ = test_settings.active_supabase_key
    assert "SUPABASE_SERVICE_ROLE_KEY is required" in str(exc_info_active.value)


def test_settings_returns_configured_service_role_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify get_service_role_key returns valid key when configured."""
    valid_key = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.squad.real_secret_token"
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", valid_key)

    test_settings = Settings()
    assert test_settings.is_service_role_configured is True
    assert test_settings.get_service_role_key() == valid_key
    assert test_settings.active_supabase_key == valid_key


def test_lazy_supabase_client_raises_configuration_error_on_unconfigured_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify lazy client raises RuntimeError with actionable message if called without service role."""
    monkeypatch.setattr(session_mod, "_cached_client", None)
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "your_service_role_key")

    with pytest.raises(RuntimeError) as exc_info:
        session_mod.get_supabase()
    assert "SUPABASE_SERVICE_ROLE_KEY is required" in str(exc_info.value)
