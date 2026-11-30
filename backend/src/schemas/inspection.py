from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ProgramInput(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    run_id: UUID
    duty_threshold: float = Field(gt=0, lt=1)
    confidence: float = Field(0.95, gt=0, lt=1)
    zone_sample_size: int = Field(ge=1, le=5000)
    sampling_seed: int = Field(default=20261130, ge=-(2**63), le=2**63 - 1)
    recheck_capacity: int = Field(ge=0, le=100000)


class ReshelveInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    item_id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")


class ReceiptInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    item_id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    receipt_present: bool
    confirmed_ok: bool = True


class ItemIdInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    item_id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")


class AllocationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slots: int = Field(ge=0, le=100000)
