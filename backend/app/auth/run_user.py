"""Who a background run is credited to (see run_as_user in app.auth.utils)."""

from typing import Any, Optional
from uuid import UUID


async def owner_of(session, record: Any) -> Optional[UUID]:
    """The user a run started by `record` (a pipeline config or a workflow
    schedule) is credited to: whoever last set it up. That is its
    last editor if still active, else its creator if still active. None when
    neither is, so a run is never credited to a deactivated or removed user."""
    from sqlalchemy import select

    from app.db.models.user import UserModel

    candidates = [
        u for u in (getattr(record, "updated_by", None), getattr(record, "created_by", None)) if u is not None
    ]
    if not candidates:
        return None
    result = await session.execute(
        select(UserModel.id).where(
            UserModel.id.in_(candidates),
            UserModel.is_active == 1,
            UserModel.is_deleted == 0,
        )
    )
    active = set(result.scalars().all())
    return next((u for u in candidates if u in active), None)
