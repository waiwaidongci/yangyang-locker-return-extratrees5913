"""Handoff criterion for 场馆错箱物品归位复核."""


RULE = {"metric": 'holdout_recheck_auc', "operator": '>=', "threshold": 0.83,
        "success_action": 'prepare_locker_dual_control_sweep', "fallback_action": 'repeat_locker_cubby_check'}


def handoff(result):
    value = result["metrics"][RULE["metric"]]
    eligible = value >= RULE["threshold"]
    return {
        **RULE, "observed": value, "eligible": eligible,
        "action": RULE["success_action"] if eligible else RULE["fallback_action"],
        "review_ids": [row["id"] for row in result["records"] if row["review"]],
    }
