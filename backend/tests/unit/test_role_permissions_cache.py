"""Single role-permission changes refresh the cached permissions of the role's users (GEN-182)."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

import app.cache.redis_cache as redis_cache
import app.services.role_permissions as role_permissions_module
from app.schemas.role_permission import RolePermissionCreate, RolePermissionUpdate
from app.services.role_permissions import RolePermissionsService

ROLE, OTHER_ROLE, PERMISSION = uuid4(), uuid4(), uuid4()
ROLE_USERS = [SimpleNamespace(id=uuid4()), SimpleNamespace(id=uuid4())]
OTHER_ROLE_USERS = [SimpleNamespace(id=uuid4())]
QUEUE = "user_cache_invalidations"


@pytest.fixture
def cleared(monkeypatch):
    user_ids = []

    async def clear(user_id):
        user_ids.append(user_id)

    monkeypatch.setattr(role_permissions_module, "invalidate_user_cache", clear)
    monkeypatch.setattr(redis_cache, "invalidate_user_cache", clear)
    return user_ids


def _service(existing=None):
    repo, roles_repo, permissions_repo = AsyncMock(), AsyncMock(), AsyncMock()
    repo.db = SimpleNamespace(sync_session=SimpleNamespace(info={}))
    holders = {ROLE: ROLE_USERS, OTHER_ROLE: OTHER_ROLE_USERS}
    roles_repo.get_by_role_id.side_effect = lambda role_id: holders.get(role_id, [])
    permissions_repo.get_by_id.return_value = SimpleNamespace(name="read:workflow")
    repo.get_by_id.return_value = existing
    return RolePermissionsService(repo, roles_repo, permissions_repo), repo


def _ids(users):
    return sorted(user.id for user in users)


def _queued(repo):
    return sorted(repo.db.sync_session.info.get(QUEUE, ()))


@pytest.mark.asyncio
async def test_granting_a_permission_refreshes_the_role_users_now_and_after_commit(cleared):
    service, repo = _service()

    await service.create(RolePermissionCreate(role_id=ROLE, permission_id=PERMISSION))

    assert sorted(cleared) == _ids(ROLE_USERS)
    assert _queued(repo) == _ids(ROLE_USERS)


@pytest.mark.asyncio
async def test_removing_a_permission_refreshes_the_role_users(cleared):
    service, repo = _service(existing=SimpleNamespace(role_id=ROLE, permission_id=PERMISSION))

    await service.delete(uuid4())

    repo.delete.assert_awaited_once()
    assert sorted(cleared) == _ids(ROLE_USERS)
    assert _queued(repo) == _ids(ROLE_USERS)


@pytest.mark.asyncio
async def test_moving_a_permission_to_another_role_refreshes_both_roles_users(cleared):
    existing = SimpleNamespace(role_id=ROLE, permission_id=PERMISSION)
    service, repo = _service(existing=existing)

    async def update(_rp_id, data):
        existing.role_id = data.role_id  # the repository updates the loaded row in place
        return existing

    repo.update.side_effect = update

    await service.update(uuid4(), RolePermissionUpdate(role_id=OTHER_ROLE))

    assert sorted(cleared) == _ids(ROLE_USERS + OTHER_ROLE_USERS)


@pytest.mark.asyncio
async def test_a_refused_change_refreshes_nobody(cleared):
    service, repo = _service(existing=None)

    with pytest.raises(Exception):
        await service.delete(uuid4())

    repo.delete.assert_not_awaited()
    assert cleared == []


def _session(nested=False, queued=()):
    return SimpleNamespace(info={QUEUE: set(queued)}, in_nested_transaction=lambda: nested)


@pytest.mark.asyncio
async def test_the_commit_clears_the_queued_users_again(cleared):
    user_id = uuid4()
    session = _session(queued=[user_id])

    redis_cache._invalidate_committed_user_changes(session)
    await asyncio.gather(*redis_cache._running_invalidations)

    assert cleared == [user_id]
    assert QUEUE not in session.info


@pytest.mark.asyncio
async def test_a_savepoint_commit_waits_for_the_real_commit(cleared):
    session = _session(nested=True, queued=[uuid4()])

    redis_cache._invalidate_committed_user_changes(session)

    assert cleared == []
    assert session.info[QUEUE]


def test_a_rollback_drops_the_queue():
    session = _session(queued=[uuid4()])

    redis_cache._drop_rolled_back_user_changes(session)

    assert QUEUE not in session.info
