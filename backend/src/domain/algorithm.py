"""Score recovered locker items for second-person verification of reshelving."""

import numpy as np
from sklearn.ensemble import ExtraTreesClassifier
from sklearn.metrics import balanced_accuracy_score, brier_score_loss, roc_auc_score
from sklearn.model_selection import train_test_split

from src.domain.numeric import matrix, number


EVIDENCE = ("receipt_match_pct", "seal_intact", "adjacent_cubby_conflicts", "minutes_since_found")
MODEL_SEED = 942
TREE_COUNT = 120


def fit(rows):
    labels = [row["second_check_confirmed"] for row in rows]
    model = ExtraTreesClassifier(n_estimators=TREE_COUNT, min_samples_leaf=3, random_state=MODEL_SEED)
    return model.fit(matrix(rows, EVIDENCE), labels)


def evaluate(rows, params):
    ordered = sorted(rows, key=lambda row: row["id"])
    closed = [row for row in ordered if row["observed"]]
    waiting = [row for row in ordered if not row["observed"]]
    target = [row["second_check_confirmed"] for row in closed]
    if min(np.bincount(target, minlength=2)) < 10:
        raise ValueError("Include at least ten completed locker tickets for each second-check outcome.")
    if any(row["second_check_confirmed"] != 0 for row in waiting):
        raise ValueError("Pending items must use zero for second_check_confirmed.")
    train, test = train_test_split(closed, test_size=0.25, random_state=MODEL_SEED, stratify=target)
    model = fit(train)
    known = [row["second_check_confirmed"] for row in test]
    holdout = model.predict_proba(matrix(test, EVIDENCE))[:, 1]
    if waiting:
        model = fit(closed)
        estimates = model.predict_proba(matrix(waiting, EVIDENCE))[:, 1]
        candidates = waiting
    else:
        estimates = holdout
        candidates = test

    records = []
    for row, probability in zip(candidates, estimates):
        supported = row["seal_intact"] or row["receipt_match_pct"] >= 60
        if row["adjacent_cubby_conflicts"] >= 3 or not supported:
            reason = "physical-evidence-conflict"
        elif probability >= params.recheck_probability:
            reason = "model-recheck"
        elif probability >= params.recheck_probability - 0.12:
            reason = "near-recheck-threshold"
        else:
            reason = "routine-checklist"
        records.append({
            "id": row["id"],
            "second_check_probability": number(probability),
            "zone": row["zone"],
            "minutes_to_close": row["minutes_to_close"],
            "route_reason": reason,
            "review": reason != "routine-checklist",
        })
    return {
        "metrics": {
            "holdout_recheck_auc": number(roc_auc_score(known, holdout)),
            "holdout_probability_brier": number(brier_score_loss(known, holdout)),
            "holdout_balanced_accuracy": number(balanced_accuracy_score(known, holdout >= params.recheck_probability)),
        },
        "diagnostics": {
            "holdout_items": len(test),
            "release_source": "pending" if waiting else "held-out-replay",
            "recheck_probability": params.recheck_probability,
            "gini_feature_importance": dict(zip(EVIDENCE, map(number, model.feature_importances_))),
        },
        "records": records,
    }
