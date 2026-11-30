"""免检归位工作流的状态规则与账本编排（纯函数，不触碰数据库）。"""
from src.domain.inspection_stats import gate_passes, upper_bound

LOW_RISK_REASON = "routine-checklist"

RISK_LOW = "low-risk"
RISK_CONFLICT = "physical-conflict"

STATE_WAITING = "waiting-reshelve"
STATE_RESHELVED = "exempt-reshelved"
STATE_SAMPLED_PENDING = "sampled-pending-receipt"
STATE_CHECKED_OK = "checked-ok"
STATE_CHECKED_MISS = "checked-miss"
STATE_CORRECTED = "corrected"
STATE_RECHECK_QUEUED = "recheck-queued"
STATE_RECHECK_ASSIGNED = "recheck-assigned"
STATE_RECHECK_DONE = "recheck-done"

ZONE_ISSUING = "issuing"
ZONE_STOPPED = "stopped"

PRIORITY_CONFLICT = "physical-conflict"
PRIORITY_STOPPED = "stopped-zone-exempt"
PRIORITY_MANUAL = "manual"


def classify(artifact_records: list[dict]) -> dict[str, dict]:
    """从已发布产物分流：实物冲突件与拟免二检的低风险件，其余不纳入本计划。"""
    items = {}
    for row in artifact_records:
        if row["route_reason"] == "physical-evidence-conflict":
            items[row["id"]] = {"item_id": row["id"], "zone": row["zone"], "risk_class": RISK_CONFLICT}
        elif row["route_reason"] == LOW_RISK_REASON:
            items[row["id"]] = {"item_id": row["id"], "zone": row["zone"], "risk_class": RISK_LOW}
    return items


def low_risk_zones(items: dict[str, dict]) -> dict[str, list[str]]:
    grouped: dict[str, list[str]] = {}
    for item in items.values():
        if item["risk_class"] == RISK_LOW:
            grouped.setdefault(item["zone"], []).append(item["item_id"])
    return grouped


def rollup(zone_row: dict, misses_delta: int, checked_delta: int, corrected_delta: int,
           confidence: float, threshold: float, seq: int) -> dict:
    """合并一张回单/更正后重算柜区上界；越线即停发，停发态不自动恢复。"""
    checked = zone_row["checked_count"] + checked_delta
    misses = zone_row["miss_count"] + misses_delta
    corrected = zone_row["corrected_count"] + corrected_delta
    bound = upper_bound(misses, checked, confidence)
    issue_state = zone_row["issue_state"]
    stopped_at = zone_row.get("stopped_at")
    stop_seq = zone_row.get("stop_seq")
    if issue_state == ZONE_ISSUING and not gate_passes(bound, threshold):
        issue_state = ZONE_STOPPED
        stopped_at = None  # 由数据库 now() 落值
        stop_seq = seq
    return {
        "issue_state": issue_state,
        "sampled_count": zone_row["sampled_count"],
        "checked_count": checked,
        "miss_count": misses,
        "corrected_count": corrected,
        "bound": bound,
        "stopped_at": stopped_at,
        "stop_seq": stop_seq,
        "updated_seq": seq,
    }
