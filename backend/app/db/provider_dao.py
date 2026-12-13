import json
import os
import sys
from app.db.models.providers import Provider
from app.utils.logger import get_logger
from app.db.engine import get_engine, Base, get_db

logger = get_logger(__name__)


def get_builtin_providers_path():
    if getattr(sys, 'frozen', False):
        base_path = sys._MEIPASS
    else:
        base_path = os.path.dirname(__file__)
    return os.path.join(base_path, 'builtin_providers.json')


_FALLBACK_CLI_PROVIDERS = [
    {
        "id": "agy",
        "name": "Antigravity (AGY)",
        "type": "cli-agent",
        "logo": "Antigravity",
        "api_key": "",
        "base_url": "cli://agy",
        "enabled": 1,
    },
    {
        "id": "codex",
        "name": "Codex CLI",
        "type": "cli-agent",
        "logo": "Codex",
        "api_key": "",
        "base_url": "cli://codex",
        "enabled": 1,
    },
]


def _load_builtin_providers() -> list[dict]:
    json_path = get_builtin_providers_path()
    try:
        with open(json_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except Exception as e:
        logger.error(f"Failed to read builtin_providers.json: {e}")
        return []


def ensure_cli_agent_providers(db=None):
    """Idempotently ensure `agy` & `codex` CLI agent providers exist (and auto-seed starter models if installed)."""
    owns_session = db is None
    if owns_session:
        db = next(get_db())

    try:
        from app.db.models.models import Model
        from app.gpt.cli_agent_provider import (
            CLI_AGENT_PROVIDER_IDS,
            CLI_AGENT_PROVIDER_TYPE,
            get_starter_cli_models,
            resolve_cli_binary,
        )

        builtins = _load_builtin_providers()
        cli_entries = [
            p for p in builtins
            if isinstance(p, dict)
            and (p.get("type") == CLI_AGENT_PROVIDER_TYPE or p.get("id") in CLI_AGENT_PROVIDER_IDS)
        ]
        if not cli_entries:
            cli_entries = list(_FALLBACK_CLI_PROVIDERS)

        changed = False
        for p in cli_entries:
            pid = str(p["id"])
            existing = db.query(Provider).filter_by(id=pid).first()
            if not existing:
                db.add(Provider(
                    id=pid,
                    name=p['name'],
                    api_key=p.get('api_key', ''),
                    base_url=p['base_url'],
                    logo=p['logo'],
                    type=p['type'],
                    enabled=p.get('enabled', 1),
                ))
                changed = True
                logger.info(f"Ensured CLI agent provider: {pid}")

        if changed:
            db.commit()

        # Auto-seed starter models ONLY when a CLI agent provider has 0 models AND its binary is installed.
        for p in cli_entries:
            pid = str(p["id"])
            try:
                if not resolve_cli_binary(pid):
                    continue
                if db.query(Model).filter_by(provider_id=pid).count() > 0:
                    continue
                starter_models = get_starter_cli_models(pid)
                for model_name in starter_models:
                    db.add(Model(provider_id=pid, model_name=model_name))
                if starter_models:
                    db.commit()
                    logger.info(f"Auto-seeded {len(starter_models)} starter models for CLI provider '{pid}'")
            except Exception as exc:
                db.rollback()
                logger.warning(f"Skipping starter model seed for CLI provider '{pid}': {exc}")
    except Exception as e:
        logger.error(f"Failed to ensure CLI agent providers: {e}")
    finally:
        if owns_session:
            db.close()


def seed_default_providers():
    db = next(get_db())
    try:
        if db.query(Provider).count() == 0:
            providers = _load_builtin_providers()
            if providers:
                for p in providers:
                    db.add(Provider(
                        id=p['id'],
                        name=p['name'],
                        api_key=p['api_key'],
                        base_url=p['base_url'],
                        logo=p['logo'],
                        type=p['type'],
                        enabled=p.get('enabled', 1)
                    ))
                db.commit()
                logger.info("Default providers seeded successfully.")
        else:
            logger.info("Providers already exist, skipping full seed; ensuring CLI agent providers.")

        ensure_cli_agent_providers(db=db)
    except Exception as e:
        logger.error(f"Failed to seed default providers: {e}")
    finally:
        db.close()


def insert_provider(id: str, name: str, api_key: str, base_url: str, logo: str, type_: str, enabled: int = 1):
    db = next(get_db())
    try:
        provider = Provider(id=id, name=name, api_key=api_key, base_url=base_url, logo=logo, type=type_, enabled=enabled)
        db.add(provider)
        db.commit()
        logger.info(f"Provider inserted successfully. id: {id}, name: {name}, type: {type_}")
        return id
    except Exception as e:
        logger.error(f"Failed to insert provider: {e}")
    finally:
        db.close()


def get_enabled_providers():
    db = next(get_db())
    try:
        return db.query(Provider).filter_by(enabled=1).all()
    finally:
        db.close()


def get_provider_by_name(name: str):
    db = next(get_db())
    try:
        return db.query(Provider).filter_by(name=name).first()
    finally:
        db.close()


def get_provider_by_id(id: str):
    db = next(get_db())
    try:
        return db.query(Provider).filter_by(id=id).first()
    finally:
        db.close()


def get_all_providers():
    db = next(get_db())
    try:
        return db.query(Provider).all()
    finally:
        db.close()


def update_provider(id: str, **kwargs):
    db = next(get_db())
    try:
        provider = db.query(Provider).filter_by(id=id).first()
        if not provider:
            logger.warning(f"Provider {id} not found for update.")
            return

        for key, value in kwargs.items():
            if hasattr(provider, key):
                setattr(provider, key, value)

        db.commit()
        logger.info(f"Provider updated successfully. id: {id}, updated_fields: {list(kwargs.keys())}")
    except Exception as e:
        logger.error(f"Failed to update provider: {e}")
    finally:
        db.close()


def delete_provider(id: str):
    db = next(get_db())
    try:
        provider = db.query(Provider).filter_by(id=id).first()
        if provider:
            db.delete(provider)
            db.commit()
            logger.info(f"Provider deleted successfully. id: {id}")
    except Exception as e:
        logger.error(f"Failed to delete provider: {e}")
    finally:
        db.close()