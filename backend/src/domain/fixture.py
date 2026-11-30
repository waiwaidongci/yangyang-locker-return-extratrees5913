"""Generate synthetic evidence summaries, without identities or locker credentials."""

import numpy as np


def sample_rows():
    rng = np.random.default_rng(43023)
    rows = []
    for index in range(180):
        match = round(float(rng.uniform(25, 100)), 1)
        seal = int(rng.random() > 0.24)
        conflicts = int(rng.integers(0, 5))
        age = int(rng.integers(5, 200))
        score = 2.4 * (match < 52) + 2.0 * (not seal and conflicts >= 2) + 0.4 * (age > 150)
        score += 2.5 * (conflicts >= 3) + rng.normal(0, 0.4)
        needs_recheck = int(score > 2)
        observed = index < 144
        rows.append({
            "id": f"sweep-{index + 1:03d}",
            "zone": ("east", "court", "studio")[index % 3],
            "receipt_match_pct": match,
            "seal_intact": seal,
            "adjacent_cubby_conflicts": conflicts,
            "minutes_since_found": age,
            "minutes_to_close": int(rng.integers(8, 120)),
            "second_check_confirmed": needs_recheck if observed else 0,
            "observed": int(observed),
        })
    return rows
