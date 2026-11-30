"""Input contract for 场馆错箱物品归位复核."""
from pydantic import BaseModel, ConfigDict, Field


SLUG = 'yangyang-locker-return-extratrees'
TITLE = '场馆错箱物品归位复核'
METHOD = 'ExtraTrees 极端随机树分类'
TEAM = '林汀文体馆三班储物区交接台'
WORKFLOW = '闭馆巡检把错放物件捡回服务台，再按柜组小票和封签归位。按封签单项判断会漏掉有相邻柜组错投的物件，全面双人核验又拖过清台，班表缺少分区复核数量。'
DOWNSTREAM = '给交接台提供第二人复核概率、复核理由和清台前按柜区排序的核验清单。'
RESOURCE = 'locker-placement-intakes'
SAMPLE_FILE = 'linting-locker-reshelving-A9.csv'
MIN_ROWS = 35


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    zone: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9._-]+$")
    receipt_match_pct: float = Field(ge=0, le=100)
    seal_intact: int = Field(ge=0, le=1)
    adjacent_cubby_conflicts: int = Field(ge=0, le=8)
    minutes_since_found: float = Field(ge=0, le=1440)
    minutes_to_close: float = Field(ge=0, le=240)
    second_check_confirmed: int = Field(ge=0, le=1)
    observed: int = Field(ge=0, le=1)


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    recheck_probability: float = Field(0.5, ge=0.3, le=0.75)


def normalize(rows):
    identifiers = {row["id"] for row in rows}
    if len(identifiers) != len(rows):
        raise ValueError("Observation IDs must be unique within a batch.")
    return rows
