"""Initialize local credentials, or explicitly migrate owned legacy Chat history."""
import argparse
import asyncio
import getpass
import secrets

from dotenv import dotenv_values, set_key
from sqlalchemy import select

from app.core.config import PROJECT_ROOT, Settings
from app.db.session import create_session_factory
from app.security.passwords import hash_password


async def claim_history(owner_id):
    from app.db.models import AgentSession
    from app.security.models import record_security_event
    from app.security.config import SecuritySettings
    config = SecuritySettings.from_environment()
    if owner_id != config.user_id:
        raise SystemExit("Owner must match AUTH_USER_ID")
    engine, factory = create_session_factory(Settings.from_environment().database_url)
    try:
        async with factory() as session, session.begin():
            rows = (await session.scalars(select(AgentSession).where(
                AgentSession.session_type == "chat", AgentSession.owner_id.is_(None)).with_for_update())).all()
            for row in rows:
                conflict = await session.scalar(select(AgentSession.id).where(
                    AgentSession.owner_id == owner_id, AgentSession.external_thread_id == row.external_thread_id,
                    AgentSession.session_type == "chat"))
                if conflict:
                    raise SystemExit("A current thread conflicts with legacy history; migration aborted without changes")
                row.owner_id = owner_id
            record_security_event(session, "legacy_chat_claimed", owner_id, {"count": len(rows)})
        print(f"Bound {len(rows)} legacy Chat sessions to the configured local owner.")
    finally:
        await engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--claim-legacy-chat", metavar="OWNER_ID")
    parser.add_argument("--confirm-owned-history", action="store_true")
    parser.add_argument("--rotate-password", action="store_true")
    args = parser.parse_args()
    if args.claim_legacy_chat:
        if not args.confirm_owned_history:
            parser.error("Explicit --confirm-owned-history is required to claim old personal conversations")
        asyncio.run(claim_history(args.claim_legacy_chat))
        return
    path = PROJECT_ROOT / ".env"
    values = dotenv_values(path)
    if values.get("AUTH_PASSWORD_HASH") and not args.rotate_password:
        parser.error("An account already exists; use --rotate-password to replace its password")
    password = getpass.getpass("Local account password (12–256 characters): ")
    if password != getpass.getpass("Repeat password: "):
        parser.error("Passwords do not match")
    hashed = hash_password(password)
    updates = {"AUTH_MODE": "local", "AUTH_PASSWORD_HASH": hashed}
    defaults = {
        "AUTH_USER_ID": "local-owner", "AUTH_ROLES": "viewer,operator,approver,admin",
        "AUTH_ALLOWED_ORIGINS": "http://127.0.0.1:5173,http://localhost:5173",
        "AUTH_COOKIE_SECURE": "false",
        "AGENT_SERVICE_INTERNAL_TOKEN": secrets.token_urlsafe(48),
        "DAGGER_SIGNING_KEYS": "local-v1:" + secrets.token_urlsafe(48),
    }
    for key, value in defaults.items():
        if not values.get(key):
            updates[key] = value
    if len(values.get("AGENT_SERVICE_INTERNAL_TOKEN") or "") < 32:
        updates["AGENT_SERVICE_INTERNAL_TOKEN"] = defaults["AGENT_SERVICE_INTERNAL_TOKEN"]
    for key, value in updates.items():
        set_key(path, key, value)
    print("Saved credentials to ignored .env; no secret was printed. Restart services after configuring scope and migrations.")


if __name__ == "__main__":
    main()
