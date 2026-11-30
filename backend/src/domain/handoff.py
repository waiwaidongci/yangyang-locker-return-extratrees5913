"""Queue locker-zone second checks for the closing crew's available slots."""

from collections import Counter


REASON_ORDER = {"physical-evidence-conflict": 0, "model-recheck": 1, "near-recheck-threshold": 2}


def plan(records, capacity: int) -> dict:
    rechecks = sorted(
        (row for row in records if row["review"]),
        key=lambda row: (row["minutes_to_close"], REASON_ORDER[row["route_reason"]],
                         -row["second_check_probability"], row["id"]),
    )
    items = rechecks[:capacity]
    zone_load = Counter(row["zone"] for row in items)
    reasons = Counter(row["route_reason"] for row in items)
    return {
        "capacity_unit": "two_person_locker_checks",
        "items": items,
        "second_checks_by_zone": dict(sorted(zone_load.items())),
        "second_checks_by_reason": dict(sorted(reasons.items())),
        "deferred_check_ids": [row["id"] for row in rechecks[capacity:]],
        "routine_checklist_count": len(records) - len(rechecks),
    }
