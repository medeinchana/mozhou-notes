"""模型配置表数据访问层。"""
from __future__ import annotations

from typing import Any

from app.db.engine import db_session, get_db
from app.db.models.models import Model
from app.db.models.providers import Provider


def _serialize_model(row: Model) -> dict[str, Any]:
    return {
        "id": row.id,
        "provider_id": row.provider_id,
        "model_name": row.model_name,
        "created_at": row.created_at,
    }


def get_model_by_provider_and_name(provider_id: str | int, model_name: str) -> dict[str, Any] | None:
    with db_session(session_gen=get_db) as db:
        row = db.query(Model).filter_by(provider_id=provider_id, model_name=model_name).first()
        return _serialize_model(row) if row else None


def insert_model(provider_id: str | int, model_name: str) -> dict[str, Any]:
    with db_session(commit=True, session_gen=get_db) as db:
        row = Model(provider_id=provider_id, model_name=model_name)
        db.add(row)
        db.flush()
        db.refresh(row)
        return _serialize_model(row)


def get_models_by_provider(provider_id: str | int) -> list[dict[str, Any]]:
    with db_session(session_gen=get_db) as db:
        rows = db.query(Model.id, Model.model_name).filter(Model.provider_id == provider_id).all()
        return [{"id": mid, "model_name": mname} for mid, mname in rows]


def delete_model(model_id: int) -> None:
    with db_session(commit=True, session_gen=get_db) as db:
        db.query(Model).filter(Model.id == model_id).delete(synchronize_session=False)


def get_all_models() -> list[dict[str, Any]]:
    with db_session(session_gen=get_db) as db:
        rows = (
            db.query(Model.id, Model.provider_id, Model.model_name)
            .join(Provider, Model.provider_id == Provider.id)
            .filter(Provider.enabled == 1)
            .all()
        )
        return [
            {"id": mid, "provider_id": pid, "model_name": mname}
            for mid, pid, mname in rows
        ]
