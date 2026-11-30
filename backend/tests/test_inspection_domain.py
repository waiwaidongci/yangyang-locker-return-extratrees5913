"""纯函数单测：置信上界、分区抽样、补查派位与状态规则。"""
import unittest

from src.domain import inspection_queue, inspection_sampling, inspection_workflow as flow
from src.domain.inspection_stats import gate_passes, upper_bound


class UpperBoundTests(unittest.TestCase):
    def test_empty_sample_has_no_bound(self):
        self.assertIsNone(upper_bound(0, 0, 0.95))
        self.assertFalse(gate_passes(None, 0.1))

    def test_zero_misses_still_has_positive_bound(self):
        bound = upper_bound(0, 10, 0.95)
        # 1 - 0.05^(1/n)
        self.assertAlmostEqual(bound, 1 - 0.05 ** 0.1, places=6)
        self.assertTrue(gate_passes(bound, 0.3))
        self.assertFalse(gate_passes(bound, 0.2))

    def test_missing_receipt_counts_as_miss(self):
        bound = upper_bound(2, 10, 0.95)
        self.assertGreater(bound, upper_bound(0, 10, 0.95))
        self.assertLess(bound, 1.0)
        self.assertFalse(gate_passes(bound, 0.35))
        self.assertTrue(gate_passes(bound, 0.4))

    def test_one_miss_small_sample_is_conservative(self):
        # 缺回单按需二检计：3 查 1 漏时上界超过一半，不得按低风险放行。
        self.assertGreater(upper_bound(1, 3, 0.95), 0.5)

    def test_all_misses_is_one(self):
        self.assertEqual(upper_bound(5, 5, 0.95), 1.0)
        self.assertFalse(gate_passes(1.0, 0.99))

    def test_bound_monotone_in_misses(self):
        values = [upper_bound(k, 20, 0.95) for k in range(6)]
        self.assertEqual(values, sorted(values))


class SamplingTests(unittest.TestCase):
    def test_zone_independent_and_clamped(self):
        grouped = {"east": [f"e{i}" for i in range(5)], "court": [f"c{i}" for i in range(2)]}
        drawn = inspection_sampling.pick_samples(grouped, 4, seed=42)
        self.assertEqual(len(drawn["east"]), 4)
        self.assertEqual(len(drawn["court"]), 2)
        self.assertEqual(set(drawn["court"]), set(grouped["court"]))

    def test_deterministic_seed(self):
        grouped = {"z": [f"i{i:02d}" for i in range(20)]}
        first = inspection_sampling.pick_samples(grouped, 5, seed=7)
        second = inspection_sampling.pick_samples(grouped, 5, seed=7)
        self.assertEqual(first, second)
        other = inspection_sampling.pick_samples(grouped, 5, seed=8)
        self.assertNotEqual(first, other)


class QueueTests(unittest.TestCase):
    def _task(self, tid, priority, seq):
        return {"id": tid, "priority": priority, "origin_seq": seq}

    def test_priority_then_fifo(self):
        waiting = [
            self._task("t1", "manual", 1),
            self._task("t2", "physical-conflict", 5),
            self._task("t3", "stopped-zone-exempt", 3),
            self._task("t4", "physical-conflict", 9),
            self._task("t5", "stopped-zone-exempt", 4),
        ]
        self.assertEqual(
            inspection_queue.allocate(waiting, 3), ["t2", "t4", "t3"]
        )

    def test_zero_capacity_assigns_nothing(self):
        self.assertEqual(inspection_queue.allocate([self._task("t", "manual", 1)], 0), [])
        self.assertEqual(inspection_queue.allocate([], 3), [])


class WorkflowRuleTests(unittest.TestCase):
    def test_classify_splits_conflict_and_low_risk(self):
        records = [
            {"id": "a", "zone": "east", "route_reason": "physical-evidence-conflict"},
            {"id": "b", "zone": "east", "route_reason": "routine-checklist"},
            {"id": "c", "zone": "east", "route_reason": "model-recheck"},
        ]
        items = flow.classify(records)
        self.assertEqual(set(items), {"a", "b"})
        self.assertEqual(items["a"]["risk_class"], flow.RISK_CONFLICT)
        self.assertEqual(items["b"]["risk_class"], flow.RISK_LOW)

    def test_rollup_stops_zone_when_bound_crosses_threshold(self):
        zone = {"issue_state": "issuing", "sampled_count": 10, "checked_count": 0,
                "miss_count": 0, "corrected_count": 0, "bound": None,
                "stopped_at": None, "stop_seq": None}
        clean = flow.rollup(zone, 0, 10, 0, 0.95, 0.3, seq=1)
        self.assertEqual(clean["issue_state"], "issuing")
        self.assertLessEqual(clean["bound"], 0.3)
        # 累计 2 漏 / 12 查，CP 上界约 0.339，越过 0.3 值班门槛。
        stopped = flow.rollup({**zone, **clean}, 2, 2, 0, 0.95, 0.3, seq=2)
        self.assertEqual(stopped["issue_state"], "stopped")
        self.assertEqual(stopped["stop_seq"], 2)
        self.assertEqual(stopped["miss_count"], 2)
        self.assertEqual(stopped["checked_count"], 12)
        # 停发不自动恢复：更正回单也不能打开发放。
        still_stopped = flow.rollup({**zone, **stopped}, 0, 0, 1, 0.95, 0.9, seq=3)
        self.assertEqual(still_stopped["issue_state"], "stopped")
        self.assertEqual(still_stopped["corrected_count"], 1)
        self.assertEqual(still_stopped["miss_count"], 2)


if __name__ == "__main__":
    unittest.main()
