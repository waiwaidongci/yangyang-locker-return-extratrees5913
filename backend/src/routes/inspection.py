from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query

from src.cache import write_allowed
from src.enums import Role
from src.errors import Problem
from src.schemas.inspection import (
    AllocationInput, ItemIdInput, ProgramInput, ReceiptInput, ReshelveInput,
)
from src.security import current_user, require
from src.services import inspection

router = APIRouter(prefix="/inspection-programs", tags=["Inspection exemption"])


def _quota(user):
    if not write_allowed(f"inspection:{user['id']}", 30):
        raise Problem(429, "inspection_limited", "Inspection write quota reached.")


@router.post("", status_code=201)
def create_program(
    data: ProgramInput,
    key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=96)] = None,
    user=Depends(require(Role.REVIEWER)),
):
    _quota(user)
    return inspection.create_program(data, user["id"], key)


@router.get("/{program_id}")
def program_detail(program_id: UUID, _user=Depends(current_user)):
    return inspection.get_program(program_id)


@router.get("/{program_id}/events")
def program_events(
    program_id: UUID,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return inspection.read_events(program_id, limit, offset)


@router.get("/{program_id}/items/{item_id}")
def item_readback(program_id: UUID, item_id: str, _user=Depends(current_user)):
    return inspection.read_item(program_id, item_id)


@router.get("/{program_id}/recheck-tasks")
def tasks(program_id: UUID, _user=Depends(current_user)):
    return inspection.list_tasks(program_id)


@router.post("/{program_id}/reshelve")
def reshelve(
    program_id: UUID,
    data: ReshelveInput,
    key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=96)] = None,
    user=Depends(require(Role.REVIEWER)),
):
    _quota(user)
    return inspection.reshelve(program_id, data, user["id"], key)


@router.post("/{program_id}/receipts")
def receipt(
    program_id: UUID,
    data: ReceiptInput,
    key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=96)] = None,
    user=Depends(require(Role.REVIEWER)),
):
    _quota(user)
    return inspection.register_receipt(program_id, data, user["id"], key)


@router.post("/{program_id}/corrections")
def correction(
    program_id: UUID,
    data: ItemIdInput,
    key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=96)] = None,
    user=Depends(require(Role.REVIEWER)),
):
    _quota(user)
    return inspection.correct(program_id, data, user["id"], key)


@router.post("/{program_id}/recheck-requests")
def recheck_request(
    program_id: UUID,
    data: ItemIdInput,
    key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=96)] = None,
    user=Depends(require(Role.REVIEWER)),
):
    _quota(user)
    return inspection.request_recheck(program_id, data, user["id"], key)


@router.post("/{program_id}/recheck-allocations")
def allocate(
    program_id: UUID,
    data: AllocationInput,
    key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=96)] = None,
    user=Depends(require(Role.REVIEWER)),
):
    _quota(user)
    return inspection.allocate(program_id, data, user["id"], key)


@router.post("/{program_id}/recheck-tasks/{task_id}/complete")
def complete_task(
    program_id: UUID,
    task_id: UUID,
    key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=96)] = None,
    user=Depends(require(Role.REVIEWER)),
):
    _quota(user)
    return inspection.complete_recheck(program_id, task_id, user["id"], key)
