import logging
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app import guardrails
from app.config import settings
from app.db import get_db
from app.gateway import period_spend, workspace_has_live_provider
from app.models import AllowedModel, AllowedProvider, KeyGuardrailSet, UsageLog, User, VirtualKey
from app.providers import SUPPORTED
from app.schemas import AllowedModelsIn, KeyCreate, KeyCreated, KeyOut, KeyUpdate
from app.scoping import counted_usage
from app.security import new_key
from app.workspace import Membership, require_membership, require_workspace_admin

# Workspace Admin manages every key in the workspace; a Team Member only sees the
# key(s) assigned to them (read-only).
router = APIRouter(prefix="/api/keys", tags=["keys"])
logger = logging.getLogger("app.content_capture")


def _validate_providers(names: list[str]) -> list[str]:
    providers = sorted(set(names))
    unknown = [p for p in providers if p not in SUPPORTED]
    if unknown:
        raise HTTPException(422, f"unknown providers: {unknown}")
    return providers


def _budget(v) -> float | None:
    return float(v) if v is not None else None


def _custom_window(body) -> tuple[datetime, datetime]:
    """Validate a custom budget range and return (start, exclusive_end) as UTC datetimes.
    The end date is inclusive, so it is stored as start-of-next-day."""
    if not (body.budget_start and body.budget_end):
        raise HTTPException(422, "custom budget period requires budget_start and budget_end")
    if body.budget_end < body.budget_start:
        raise HTTPException(422, "budget_end must be on or after budget_start")
    if body.budget_end < datetime.now(UTC).date():
        # a window that has already ended would block every call from the moment the key is created
        raise HTTPException(422, "budget_end is in the past; choose today or a later date")
    start = datetime.combine(body.budget_start, datetime.min.time(), tzinfo=UTC)
    end = datetime.combine(body.budget_end, datetime.min.time(), tzinfo=UTC) + timedelta(days=1)
    return start, end


def _build_allowed_models(
    allowed_models: AllowedModelsIn | None, providers: list[str]
) -> list[AllowedModel]:
    if not allowed_models:
        return []
    rows: list[AllowedModel] = []
    for provider, models in allowed_models.items():
        if provider not in providers:
            raise HTTPException(
                422, f"allowed_models has provider '{provider}' not in allowed_providers"
            )
        for model in models:
            model = (model or "").strip()
            if model:
                rows.append(AllowedModel(provider=provider, model=model))
    return rows


def _attached_sets(db: Session, key_ids: list[int]) -> dict[int, list[int]]:
    out: dict[int, list[int]] = {}
    if key_ids:
        for kid, sid in db.execute(select(KeyGuardrailSet.key_id, KeyGuardrailSet.rule_set_id).where(KeyGuardrailSet.key_id.in_(key_ids)).order_by(KeyGuardrailSet.rule_set_id)):
            out.setdefault(kid, []).append(sid)
    return out


def _in_workspace(db: Session, key_id: int, m: Membership, *, allow_deleted: bool = False) -> VirtualKey:
    vk = db.get(VirtualKey, key_id)
    if vk is None or vk.workspace_id != m.workspace_id:
        raise HTTPException(404, "key not found")  # don't reveal other workspaces' key ids
    if vk.deleted_at is not None and not allow_deleted:
        raise HTTPException(404, "key not found")  # a deleted key can no longer be changed
    return vk


def _resolve_assignee(db: Session, m: Membership, assigned_user_id: int | None) -> int | None:
    if assigned_user_id is None:
        return None
    u = db.get(User, assigned_user_id)
    if u is None or u.workspace_id != m.workspace_id or u.workspace_role != "member":
        raise HTTPException(422, "assigned_user_id must be a Team Member of this workspace")
    return u.id


@router.post("", response_model=KeyCreated)
def create_key(
    body: KeyCreate,
    db: Session = Depends(get_db),
    m: Membership = Depends(require_workspace_admin),
) -> KeyCreated:
    label = body.label.strip()
    if not label:
        raise HTTPException(422, "label is required")
    # Names identify who spent what, so two ACTIVE keys in a workspace may not share one (case and surrounding
    # spaces ignored). A revoked key's name can be reused. Application-level on purpose: existing duplicates stay.
    taken = db.scalar(
        select(VirtualKey.id)
        .where(
            VirtualKey.workspace_id == m.workspace_id,
            VirtualKey.revoked_at.is_(None),
            func.lower(func.trim(VirtualKey.label)) == label.lower(),
        )
        .limit(1)
    )
    if taken is not None:
        raise HTTPException(
            409, f"A key named '{label}' already exists in this workspace. Pick a different name."
        )
    owned = db.scalar(
        select(func.count())
        .select_from(VirtualKey)
        .where(VirtualKey.workspace_id == m.workspace_id, VirtualKey.deleted_at.is_(None))  # deleted keys free a slot
    )
    if (owned or 0) >= settings.MAX_KEYS_PER_WORKSPACE:
        raise HTTPException(
            409, f"key limit reached ({settings.MAX_KEYS_PER_WORKSPACE} per workspace)"
        )
    providers = _validate_providers(body.allowed_providers)
    if body.default_provider and body.default_provider not in providers:
        raise HTTPException(422, "default_provider must be one of allowed_providers")
    assignee = _resolve_assignee(db, m, body.assigned_user_id)

    b_start = b_end = None
    if body.budget_period == "custom":
        b_start, b_end = _custom_window(body)

    raw, hashed, prefix = new_key()
    vk = VirtualKey(
        workspace_id=m.workspace_id,
        assigned_user_id=assignee,
        label=label,
        key_hash=hashed,
        key_prefix=prefix,
        # live mode needs a real provider key (env var or workspace-attached) for
        # one of this key's providers; call-time still checks the workspace cap
        allow_live=bool(body.allow_live)
        and workspace_has_live_provider(db, m.workspace_id, providers),
        default_provider=body.default_provider,
        monthly_budget_usd=body.monthly_budget_usd,
        budget_period=body.budget_period,
        budget_start=b_start,
        budget_end=b_end,
        expires_at=body.expires_at,
        allowed_providers=[AllowedProvider(provider=p) for p in providers],
        allowed_models=_build_allowed_models(body.allowed_models, providers),
        content_logging_enabled=bool(body.content_logging_enabled),
        image_logging_enabled=bool(body.image_logging_enabled),
    )
    db.add(vk)
    if body.guardrail_rule_set_ids:
        db.flush()
        try:
            guardrails.set_key_rule_sets(db, vk, body.guardrail_rule_set_ids, m.user_id)
        except ValueError as exc:
            db.rollback()
            raise HTTPException(422, str(exc)) from None
    db.commit()
    db.refresh(vk)
    if vk.content_logging_enabled or vk.image_logging_enabled:
        logger.info(
            "key logging set at creation: user=%s key=%s text=%s images=%s",
            m.user_id, vk.id, vk.content_logging_enabled, vk.image_logging_enabled,
        )
    return _created(vk, raw)


@router.get("", response_model=list[KeyOut])
def list_keys(
    db: Session = Depends(get_db), m: Membership = Depends(require_membership)
) -> list[KeyOut]:
    rollup = {
        row[0]: (row[1], int(row[2]), float(row[3]), int(row[4]))
        for row in db.execute(
            select(
                UsageLog.key_id,
                func.count().label("requests"),
                func.coalesce(func.sum(UsageLog.total_tokens), 0),
                func.coalesce(func.sum(UsageLog.cost), 0),
                func.coalesce(func.sum(case((UsageLog.cost.is_(None), 1), else_=0)), 0),
            ).where(counted_usage()).group_by(UsageLog.key_id)
        ).all()
    }
    stmt = select(VirtualKey).where(VirtualKey.workspace_id == m.workspace_id)
    if not m.is_admin:
        stmt = stmt.where(VirtualKey.assigned_user_id == m.user_id, VirtualKey.deleted_at.is_(None))
    keys = db.scalars(stmt.order_by(VirtualKey.created_at.desc())).all()
    names = (
        {u.id: u.username for u in db.scalars(select(User).where(User.workspace_id == m.workspace_id))}
        if m.is_admin
        else {}
    )
    attached = _attached_sets(db, [k.id for k in keys]) if m.is_admin else {}
    out: list[KeyOut] = []
    for k in keys:
        requests, total_tokens, cost, unpriced = rollup.get(k.id, (0, 0, 0.0, 0))
        out.append(
            KeyOut(
                id=k.id,
                label=k.label,
                key_prefix=k.key_prefix,
                assigned_username=names.get(k.assigned_user_id) if m.is_admin else None,
                allowed_providers=k.provider_names(),
                allow_live=k.allow_live,
                default_provider=k.default_provider,
                monthly_budget_usd=_budget(k.monthly_budget_usd),
                budget_period=k.budget_period,
                budget_start=k.budget_start,
                budget_end=k.budget_end,
                expires_at=k.expires_at,
                spend_period=period_spend(db, k),
                created_at=k.created_at,
                last_used_at=k.last_used_at,
                revoked_at=k.revoked_at,
                deleted_at=k.deleted_at,
                requests=requests,
                total_tokens=total_tokens,
                cost=cost,
                unpriced_requests=unpriced,
                content_logging_enabled=k.content_logging_enabled,
                image_logging_enabled=k.image_logging_enabled,
                guardrail_rule_set_ids=attached.get(k.id, []),
            )
        )
    return out


@router.patch("/{key_id}")
def update_key(
    key_id: int,
    body: KeyUpdate,
    db: Session = Depends(get_db),
    m: Membership = Depends(require_workspace_admin),
) -> dict:
    vk = _in_workspace(db, key_id, m)
    if body.allow_live is not None:
        vk.allow_live = bool(body.allow_live) and workspace_has_live_provider(
            db, m.workspace_id, vk.provider_names()
        )
    if body.clear_assignment:
        vk.assigned_user_id = None
    elif body.assigned_user_id is not None:
        vk.assigned_user_id = _resolve_assignee(db, m, body.assigned_user_id)
    if body.default_provider is not None:
        if body.default_provider and body.default_provider not in vk.provider_names():
            raise HTTPException(422, "default_provider must be one of allowed_providers")
        vk.default_provider = body.default_provider or None
    if body.budget_period is not None:
        vk.budget_period = body.budget_period
        if body.budget_period == "custom":
            vk.budget_start, vk.budget_end = _custom_window(body)
        else:
            vk.budget_start = vk.budget_end = None
    if body.clear_budget:
        vk.monthly_budget_usd = None
    elif body.monthly_budget_usd is not None:
        vk.monthly_budget_usd = body.monthly_budget_usd
    if body.clear_expiry:
        vk.expires_at = None
    elif body.expires_at is not None:
        vk.expires_at = body.expires_at
    if body.clear_allowed_models:
        vk.allowed_models = []
    elif body.allowed_models is not None:
        vk.allowed_models = _build_allowed_models(body.allowed_models, vk.provider_names())
    logging_changed = False
    if body.content_logging_enabled is not None and body.content_logging_enabled != vk.content_logging_enabled:
        vk.content_logging_enabled = body.content_logging_enabled
        logging_changed = True
    if body.image_logging_enabled is not None and body.image_logging_enabled != vk.image_logging_enabled:
        vk.image_logging_enabled = body.image_logging_enabled
        logging_changed = True
    if body.guardrail_rule_set_ids is not None:
        try:
            guardrails.set_key_rule_sets(db, vk, body.guardrail_rule_set_ids, m.user_id)
        except ValueError as exc:
            db.rollback()
            raise HTTPException(422, str(exc)) from None
    db.commit()
    if logging_changed:  # who changed what, never any content (the project has no general audit log)
        logger.info(
            "key logging changed: user=%s key=%s text=%s images=%s",
            m.user_id, vk.id, vk.content_logging_enabled, vk.image_logging_enabled,
        )
    return {
        "id": vk.id,
        "allow_live": vk.allow_live,
        "assigned_user_id": vk.assigned_user_id,
        "default_provider": vk.default_provider,
        "monthly_budget_usd": _budget(vk.monthly_budget_usd),
        "budget_period": vk.budget_period,
        "budget_start": vk.budget_start.isoformat() if vk.budget_start else None,
        "budget_end": vk.budget_end.isoformat() if vk.budget_end else None,
        "expires_at": vk.expires_at.isoformat() if vk.expires_at else None,
        "content_logging_enabled": vk.content_logging_enabled,
        "image_logging_enabled": vk.image_logging_enabled,
        "guardrail_rule_set_ids": _attached_sets(db, [vk.id]).get(vk.id, []),
    }


@router.delete("/{key_id}")
def revoke_key(
    key_id: int,
    db: Session = Depends(get_db),
    m: Membership = Depends(require_workspace_admin),
) -> dict:
    vk = _in_workspace(db, key_id, m)
    if vk.revoked_at is None:
        vk.revoked_at = datetime.now(UTC)
        db.commit()
    return {"id": vk.id, "revoked_at": vk.revoked_at}


@router.post("/{key_id}/delete")
def delete_key(
    key_id: int,
    db: Session = Depends(get_db),
    m: Membership = Depends(require_workspace_admin),
) -> dict:
    """Delete a REVOKED key (soft delete, admin only): it moves to the "Deleted keys" view and stops counting toward
    the workspace's key limit, while its usage history, cost totals and stored content are kept. An active key must
    be revoked first. Repeating it on an already-deleted key is a no-op."""
    vk = _in_workspace(db, key_id, m, allow_deleted=True)
    if vk.revoked_at is None:
        raise HTTPException(409, "Revoke the key before deleting it.")
    if vk.deleted_at is None:
        vk.deleted_at = datetime.now(UTC)
        db.commit()
        logger.info("key deleted: user=%s key=%s", m.user_id, vk.id)  # who and which, never the secret
    return {"id": vk.id, "revoked_at": vk.revoked_at, "deleted_at": vk.deleted_at}


def _created(vk: VirtualKey, raw: str) -> KeyCreated:
    return KeyCreated(
        id=vk.id,
        label=vk.label,
        key=raw,  # shown exactly once
        key_prefix=vk.key_prefix,
        allowed_providers=vk.provider_names(),
        allow_live=vk.allow_live,
        default_provider=vk.default_provider,
        monthly_budget_usd=_budget(vk.monthly_budget_usd),
        budget_period=vk.budget_period,
        budget_start=vk.budget_start,
        budget_end=vk.budget_end,
        expires_at=vk.expires_at,
        created_at=vk.created_at,
        content_logging_enabled=vk.content_logging_enabled,
        image_logging_enabled=vk.image_logging_enabled,
    )
