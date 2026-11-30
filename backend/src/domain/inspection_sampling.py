"""按柜区随机抽检：先定拟免二检物件，再在每个柜区内独立随机抽取。"""
import random


def pick_samples(candidates_by_zone: dict[str, list[str]], sample_size: int, seed: int) -> dict[str, list[str]]:
    """每个柜区独立抽样，数量不超过该区候选数；空柜区不产生抽检名单。"""
    rng = random.Random(seed)
    drawn: dict[str, list[str]] = {}
    for zone in sorted(candidates_by_zone):
        candidates = sorted(candidates_by_zone[zone])
        take = min(sample_size, len(candidates))
        drawn[zone] = sorted(rng.sample(candidates, take)) if take else []
    return drawn
