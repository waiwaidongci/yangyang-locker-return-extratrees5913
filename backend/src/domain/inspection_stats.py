"""Clopper-Pearson one-sided confidence upper bound for the missed-review rate.

抽检缺回单一律按漏复核计入分子。空样本不产出上界，避免把“没查”误读成“零风险放行”。
"""
from scipy.stats import beta

from src.domain.numeric import number


def upper_bound(misses: int, checked: int, confidence: float) -> float | None:
    """Return the one-sided CP upper bound, or None when nothing has been checked."""
    if checked <= 0:
        return None
    if misses < 0 or misses > checked:
        raise ValueError("misses must be between zero and the checked sample size.")
    if misses == 0:
        # Beta(0, n+1) 在零点退化，闭式解 1-(1-confidence)^(1/n)。
        bound = 1.0 - (1.0 - confidence) ** (1.0 / checked)
    elif misses == checked:
        bound = 1.0
    else:
        # P(X >= misses | p=bound) = 1-confidence，即 Beta(misses, checked-misses+1) 的分位数。
        bound = float(beta.ppf(confidence, misses, checked - misses + 1))
    return number(bound)


def gate_passes(bound: float | None, threshold: float) -> bool:
    """上界不超过值班门槛才放行；没有任何已查回单时不得放行。"""
    if bound is None:
        return False
    # 统一转 float，避免数据库 numeric 读出的 Decimal 与 float 门槛混合比较失真。
    return float(bound) <= float(threshold)
