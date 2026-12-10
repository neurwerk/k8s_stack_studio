"""Tests for the verified Studio session endpoint."""

from unittest.mock import AsyncMock

import pytest

from k8s_stack_studio.config.settings import Settings
from k8s_stack_studio.controllers.session import (
    LanguagePreference,
    SessionResponse,
    get_session,
    put_language,
)
from k8s_stack_studio.lib.auth import StudioPrincipal


@pytest.mark.asyncio
@pytest.mark.parametrize("trust_enabled", [False, True])
async def test_session_returns_sorted_verified_authorization_claims(
    monkeypatch, tmp_path, trust_enabled
) -> None:
    """Expose only claims already validated by the API middleware."""
    principal = StudioPrincipal(
        subject="user-1",
        roles=frozenset({"studio-user", "pii-admin"}),
        agentgateway_roles=frozenset({"model:remote/example:invoke", "llm:invoke"}),
        profile={"email": "user@example.test"},
    )

    ready = AsyncMock(return_value=(True, "nl"))
    monkeypatch.setattr("k8s_stack_studio.controllers.session.session_preferences", ready)
    settings = Settings(
        notice_database_url="postgresql://unused",
        gateway_trust_file=str(tmp_path / "missing-snapshots.json") if trust_enabled else "",
    )
    assert await get_session(principal, settings) == SessionResponse(
        language="nl",
        subject="user-1",
        realm_roles=["pii-admin", "studio-user"],
        agentgateway_roles=["llm:invoke", "model:remote/example:invoke"],
        notice_preferences_available=True,
        llm_logs_available=False,
        gateway_trust_available=trust_enabled,
    )
    ready.assert_awaited_once_with("postgresql://unused", "user-1")


async def test_profile_language_survives_new_sessions_and_is_account_scoped(database):
    settings = Settings(notice_database_url=database)
    alice, bob = [
        StudioPrincipal(subject, frozenset({"studio-user"}), frozenset(), {})
        for subject in ("alice", "bob")
    ]
    assert (await get_session(alice, settings)).language is None
    await put_language(LanguagePreference(language="de"), alice, settings)
    assert (await get_session(bob, settings)).language is None
    await put_language(LanguagePreference(language="nl"), bob, settings)
    assert (await get_session(alice, settings)).language == "de"
    await put_language(LanguagePreference(language=None), alice, settings)
    assert (await get_session(alice, settings)).language is None
    assert (await get_session(bob, settings)).language == "nl"
