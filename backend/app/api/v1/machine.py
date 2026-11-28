from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.crm import contact_output, lock_workspace
from app.api.v1.schemas import ClientOut, ContactOut, DealOut, PipelineOut
from app.core.config import settings
from app.core.database import get_db
from app.core.security import token_digest
from app.models import Client, Contact, Deal, Pipeline, PipelineStage, User, WorkspaceMember
from app.models.entities import AuthThrottle
from app.models.integrations import IntegrationToken, IntegrationTokenAudit

router = APIRouter(tags=["Machine API"])
bearer = HTTPBearer(auto_error=False)

MACHINE_SCOPES = ("leads:create", "crm:read")


def integration_actor_name(token: IntegrationToken) -> str:
    return ("Интеграция: " + token.name)[:255]


async def _machine_ip_budget(db: AsyncSession, request: Request) -> AuthThrottle | None:
    """Creates (race-free), locks and returns the per-IP fail counter for this request."""
    key = "machine-ip:" + (request.client.host if request.client else "unknown")
    digest = token_digest(key)
    now = datetime.now(timezone.utc)
    # A concurrent cleanup may delete the row between insert and select; retry until locked.
    for _ in range(3):
        await db.execute(insert(AuthThrottle).values(key=digest, attempts=0, window_start=now)
                         .on_conflict_do_nothing(index_elements=[AuthThrottle.key]))
        row = (await db.execute(select(AuthThrottle).where(AuthThrottle.key == digest)
            .with_for_update())).scalar()
        if row is not None:
            if row.window_start < now - timedelta(minutes=15):
                row.attempts, row.window_start = 0, now
            return row
    return None


async def _spend_machine_budget(db: AsyncSession, budget: AuthThrottle | None, request: Request,
                                invalid: HTTPException):
    """Spends one fail attempt and commits audit/budget in the single locked transaction."""
    if budget is not None:
        budget.attempts += 1
        exhausted = budget.attempts > settings.machine_auth_fail_limit
    else:
        exhausted = False
    await db.commit()
    if exhausted:
        raise HTTPException(429, "Слишком много неудачных попыток. Повторите через 15 минут.",
                            headers={"Retry-After": "900"})
    raise invalid


async def machine_token(scope: Literal["leads:create", "crm:read"], request: Request,
                        credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
                        db: AsyncSession = Depends(get_db)) -> IntegrationToken:
    invalid = HTTPException(401, "Машинный токен недействителен", headers={"WWW-Authenticate": "Bearer"})
    # One locked transaction covers budget check, audit and spending: an exhausted
    # budget aborts before any workspace lock, and failures commit atomically.
    budget = await _machine_ip_budget(db, request)
    if budget is not None and budget.attempts > settings.machine_auth_fail_limit:
        await db.commit()
        raise HTTPException(429, "Слишком много неудачных попыток. Повторите через 15 минут.",
                            headers={"Retry-After": "900"})
    secret = credentials.credentials if credentials else ""
    if not secret.startswith(("sf_tok_", "sf_lead_")) or len(secret) > 128:
        await _spend_machine_budget(db, budget, request, invalid)
    digest = token_digest(secret)
    workspace_id = await db.scalar(select(IntegrationToken.workspace_id).where(
        IntegrationToken.token_hash == digest))
    if workspace_id is not None:
        await lock_workspace(db, workspace_id)
        token = await db.scalar(select(IntegrationToken).join(WorkspaceMember,
            (WorkspaceMember.workspace_id == IntegrationToken.workspace_id)
            & (WorkspaceMember.user_id == IntegrationToken.created_by_user_id))
            .join(User, User.id == WorkspaceMember.user_id).where(IntegrationToken.token_hash == digest,
                User.is_active.is_(True), WorkspaceMember.role.in_(["OWNER", "ADMIN"]))
            .with_for_update(of=IntegrationToken).execution_options(populate_existing=True))
        if token is not None:
            now = datetime.now(timezone.utc)
            ok = token.revoked_at is None and token.expires_at > now and scope in (token.scopes or [])
            if ok:
                return token
            db.add(IntegrationTokenAudit(workspace_id=token.workspace_id, token_id=token.id,
                actor_kind="INTEGRATION", actor_id=token.created_by_user_id,
                actor_name=integration_actor_name(token), action="AUTH_FAILED", detail={"reason": ("revoked" if token.revoked_at else "expired")
                    if token.revoked_at or token.expires_at <= now else "scope"}))
        await _spend_machine_budget(db, budget, request, invalid)
    await _spend_machine_budget(db, budget, request, invalid)


async def machine_read_token(request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
                             db: AsyncSession = Depends(get_db)) -> IntegrationToken:
    token = await machine_token("crm:read", request, credentials, db)
    now = datetime.now(timezone.utc)
    if token.hour_started_at is None or now >= token.hour_started_at + timedelta(hours=1):
        token.hour_started_at, token.hour_count = now, 0
    if token.hour_count >= settings.machine_read_hour_limit:
        await db.commit()
        raise HTTPException(429, "Превышен часовой лимит чтения токена", headers={"Retry-After": "3600"})
    token.hour_count += 1
    token.last_used_at = now
    db.add(IntegrationTokenAudit(workspace_id=token.workspace_id, token_id=token.id,
        actor_kind="INTEGRATION", actor_id=token.created_by_user_id,
        actor_name=integration_actor_name(token), action="USED", detail={"path": request.url.path}))
    await db.commit()
    await db.refresh(token)
    return token


@router.get("/machine/pipelines", response_model=list[PipelineOut])
async def machine_pipelines(workspace: IntegrationToken = Depends(machine_read_token),
                            db: AsyncSession = Depends(get_db)):
    rows = (await db.scalars(select(Pipeline).where(Pipeline.workspace_id == workspace.workspace_id)
        .options(selectinload(Pipeline.stages)).order_by(Pipeline.is_default.desc(), Pipeline.id))).all()
    return [PipelineOut(id=pipeline.id, name=pipeline.name, is_default=pipeline.is_default,
                        is_active=pipeline.is_active, stages=sorted(pipeline.stages, key=lambda s: s.position))
            for pipeline in rows]


@router.get("/machine/deals", response_model=list[DealOut])
async def machine_deals(workspace: IntegrationToken = Depends(machine_read_token), db: AsyncSession = Depends(get_db),
                        pipeline_id: UUID | None = None, search: str | None = Query(None, max_length=255),
                        limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
    query = select(Deal).where(Deal.workspace_id == workspace.workspace_id)
    if pipeline_id:
        query = query.where(Deal.pipeline_id == pipeline_id)
    if search and search.strip():
        pattern = f"%{search.strip().replace('%', r'\%').replace('_', r'\_')}%"
        query = query.where(or_(Deal.title.ilike(pattern, escape="\\"),
                                Deal.description.ilike(pattern, escape="\\")))
    return (await db.scalars(query.order_by(Deal.created_at, Deal.id).limit(limit).offset(offset))).all()


@router.get("/machine/deals/{deal_id}", response_model=DealOut)
async def machine_deal(deal_id: UUID, workspace: IntegrationToken = Depends(machine_read_token),
                       db: AsyncSession = Depends(get_db)):
    deal = await db.scalar(select(Deal).where(Deal.id == deal_id, Deal.workspace_id == workspace.workspace_id))
    if deal is None:
        raise HTTPException(404, "Сделка не найдена")
    return deal


@router.get("/machine/clients", response_model=list[ClientOut])
async def machine_clients(workspace: IntegrationToken = Depends(machine_read_token), db: AsyncSession = Depends(get_db),
                          search: str | None = Query(None, max_length=255),
                          limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
    query = select(Client).where(Client.workspace_id == workspace.workspace_id)
    if search and search.strip():
        pattern = f"%{search.strip().replace('%', r'\%').replace('_', r'\_')}%"
        query = query.where(Client.name.ilike(pattern, escape="\\"))
    return (await db.scalars(query.order_by(Client.name, Client.id).limit(limit).offset(offset))).all()


@router.get("/machine/contacts", response_model=list[ContactOut])
async def machine_contacts(workspace: IntegrationToken = Depends(machine_read_token), db: AsyncSession = Depends(get_db),
                           search: str | None = Query(None, max_length=255),
                           limit: int = Query(100, ge=1, le=500), offset: int = Query(0, ge=0)):
    query = select(Contact).where(Contact.workspace_id == workspace.workspace_id)
    if search and search.strip():
        pattern = f"%{search.strip().replace('%', r'\%').replace('_', r'\_')}%"
        query = query.where(or_(Contact.first_name.ilike(pattern, escape="\\"),
            Contact.last_name.ilike(pattern, escape="\\"), Contact.phone.ilike(pattern, escape="\\"),
            Contact.email.ilike(pattern, escape="\\")))
    rows = (await db.scalars(query.order_by(Contact.last_name, Contact.first_name, Contact.id)
                             .limit(limit).offset(offset))).all()
    return [await contact_output(db, row) for row in rows]


@router.get("/machine/summary")
async def machine_summary(workspace: IntegrationToken = Depends(machine_read_token),
                          db: AsyncSession = Depends(get_db)):
    workspace_id = workspace.workspace_id
    deal_rows = (await db.execute(select(PipelineStage.name, func.count(Deal.id)).outerjoin(Deal,
        (Deal.stage_id == PipelineStage.id) & (Deal.workspace_id == PipelineStage.workspace_id))
        .where(PipelineStage.workspace_id == workspace_id)
        .group_by(PipelineStage.name))).all()
    return {
        "deals_by_stage": [{"stage": stage, "count": count} for stage, count in deal_rows],
        "clients": await db.scalar(select(func.count()).where(Client.workspace_id == workspace_id)),
        "contacts": await db.scalar(select(func.count()).where(Contact.workspace_id == workspace_id)),
    }
