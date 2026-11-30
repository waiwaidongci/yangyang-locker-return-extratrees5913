"""端到端集成测试：走 HTTP 栈验证免检归位工作流的全部规则。"""
import os
import unittest
from uuid import uuid4

os.environ.setdefault("DATABASE_URL", "postgresql://lab@127.0.0.1:5432/lab")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ.setdefault("JWT_SECRET", "0123456789abcdef0123456789abcdef")

from fastapi.testclient import TestClient

from src import cache
from src.app import app
from src.database import pool
from src.domain.contract import Parameters
from src.domain.fixture import sample_rows
from src.models import users
from src.schemas.datasets import DatasetInput
from src.security import issue_token, password_digest
from src.services import compute
from src.services.datasets import prepare


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


class InspectionFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if pool._closed:
            pool.open(wait=True)
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls):
        # 进程级连接池跨类复用，不在此关闭。
        pass

    def setUp(self):
        # 固定配额，避免写操作在测试中被 60 秒窗口限流。
        cache.write_allowed = lambda *args, **kwargs: True
        from src.routes import inspection as inspection_routes
        inspection_routes.write_allowed = lambda *args, **kwargs: True
        with pool.connection() as conn:
            for table in ("recheck_tasks", "exemption_events", "exemption_zone_rollups",
                          "exemption_items", "exemption_programs", "reviews", "runs",
                          "datasets", "audit_events"):
                conn.execute(f"TRUNCATE TABLE {table} RESTART IDENTITY CASCADE")
            for role in ("analyst", "reviewer", "reader"):
                if users.by_username(conn, role) is None:
                    users.insert(conn, role, role, password_digest("Local-locker-2026!"))
            self.analyst_id = users.by_username(conn, "analyst")["id"]
            self.reviewer_id = users.by_username(conn, "reviewer")["id"]
            self.reader_id = users.by_username(conn, "reader")["id"]
        self.analyst = issue_token(str(self.analyst_id))
        self.reviewer = issue_token(str(self.reviewer_id))
        self.reader = issue_token(str(self.reader_id))

    def _approved_run(self, name_suffix):
        rows, checksum = prepare(DatasetInput(name=f"flow-{name_suffix}.csv", rows=sample_rows()))
        payload = {"name": f"flow-{name_suffix}.csv", "rows": rows}
        response = self.client.post("/api/locker-placement-intakes", json=payload, headers=_auth(self.analyst))
        self.assertEqual(response.status_code, 201, response.text)
        dataset_id = response.json()["id"]
        response = self.client.post(
            "/api/runs", json={"dataset_id": dataset_id, "parameters": Parameters().model_dump()},
            headers={**_auth(self.analyst), "Idempotency-Key": f"run-{name_suffix}"},
        )
        self.assertEqual(response.status_code, 202, response.text)
        run_id = response.json()["id"]
        self.assertTrue(compute.process_one())
        response = self.client.get(f"/api/runs/{run_id}", headers=_auth(self.reader))
        self.assertEqual(response.json()["state"], "succeeded")
        response = self.client.put(
            f"/api/runs/{run_id}/review",
            json={"verdict": "approve", "note": "指标达到交接门槛，同意发布。"},
            headers=_auth(self.reviewer),
        )
        self.assertEqual(response.status_code, 200, response.text)
        detail = self.client.get(f"/api/runs/{run_id}", headers=_auth(self.reviewer)).json()
        return run_id, detail["report"]["artifact"]["records"]

    def _create_program(self, run_id, threshold, sample_size=2, capacity=4, key=None):
        headers = _auth(self.reviewer)
        if key:
            headers = {**headers, "Idempotency-Key": key}
        response = self.client.post(
            "/api/inspection-programs",
            json={"run_id": run_id, "duty_threshold": threshold,
                  "zone_sample_size": sample_size, "recheck_capacity": capacity,
                  "sampling_seed": 20261130},
            headers=headers,
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def test_program_requires_approved_run_and_blocks_readers(self):
        run_id, _ = self._approved_run("auth")
        response = self.client.post(
            "/api/inspection-programs",
            json={"run_id": run_id, "duty_threshold": 0.3, "zone_sample_size": 2,
                  "recheck_capacity": 4},
            headers=_auth(self.reader),
        )
        self.assertEqual(response.status_code, 403)
        program = self._create_program(run_id, 0.3, key="prog-auth")
        # 幂等重放返回同一计划。
        replay = self._create_program(run_id, 0.3, key="prog-auth")
        self.assertEqual(replay["program_id"], program["program_id"])
        # 同一 run 不允许第二个计划。
        response = self.client.post(
            "/api/inspection-programs",
            json={"run_id": run_id, "duty_threshold": 0.3, "zone_sample_size": 2,
                  "recheck_capacity": 4},
            headers={**_auth(self.reviewer), "Idempotency-Key": "other"},
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["code"], "program_exists")

    def test_full_happy_path_reshelve_receipt_correction_and_readback(self):
        run_id, records = self._approved_run("happy")
        # 值班门槛 0.95：CP 上界在 0 漏 / 1 查时恰为 0.95，按“不超过”过闸；
        # 积累全清回单后，单张缺回单（1 漏 / 5 查，上界约 0.451）仍放行。
        program = self._create_program(run_id, 0.95, sample_size=5, capacity=5, key="prog-happy")
        program_id = program["program_id"]
        sampled_ids = {item for picks in program["samples"].values() for item in picks}
        low_risk = [row["id"] for row in records if row["route_reason"] == "routine-checklist"]
        conflicts = [row["id"] for row in records if row["route_reason"] == "physical-evidence-conflict"]

        # 实物冲突件开计划即进入补查队列。
        tasks = self.client.get(f"/api/inspection-programs/{program_id}/recheck-tasks",
                                headers=_auth(self.reader)).json()
        self.assertEqual(sorted(t["item_id"] for t in tasks), sorted(conflicts))
        self.assertTrue(all(t["priority"] == "physical-conflict" for t in tasks))

        # 非抽中的低风险件可直接免检归位；停发前归位记录上界快照。
        direct = next(item for item in low_risk if item not in sampled_ids)
        response = self.client.post(
            f"/api/inspection-programs/{program_id}/reshelve",
            json={"item_id": direct},
            headers={**_auth(self.reviewer), "Idempotency-Key": f"r-{direct}"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["item_state"], "exempt-reshelved")
        readback = self.client.get(
            f"/api/inspection-programs/{program_id}/items/{direct}", headers=_auth(self.reader)
        ).json()
        self.assertIn("reshelve_miss_rate_upper_bound", readback)
        self.assertIsNone(readback["reshelve_miss_rate_upper_bound"])
        self.assertIsNotNone(readback["reshelve_event_id"])

        # 选抽中件最多的柜区（8 件），先全部归位进入待回单状态。
        target_zone = max(program["samples"], key=lambda zone: len(program["samples"][zone]))
        sampled = sorted(program["samples"][target_zone])
        for item_id in sampled:
            response = self.client.post(
                f"/api/inspection-programs/{program_id}/reshelve", json={"item_id": item_id},
                headers=_auth(self.reviewer),
            )
            self.assertEqual(response.json()["item_state"], "sampled-pending-receipt")
        # 重复归位被拒。
        response = self.client.post(
            f"/api/inspection-programs/{program_id}/reshelve", json={"item_id": sampled[0]},
            headers=_auth(self.reviewer),
        )
        self.assertEqual(response.status_code, 409)

        # 前 4 张回单齐全且确认无误：不记漏检，上界随已查数更新且始终过闸。
        for item_id in sampled[:4]:
            response = self.client.post(
                f"/api/inspection-programs/{program_id}/receipts",
                json={"item_id": item_id, "receipt_present": True, "confirmed_ok": True},
                headers={**_auth(self.reviewer), "Idempotency-Key": f"rcpt-{item_id}"},
            )
            self.assertEqual(response.status_code, 200, response.text)
            self.assertFalse(response.json()["counted_as_miss"])
            self.assertTrue(response.json()["zone"]["gate_passes"])
        zone_view = self.client.post(
            f"/api/inspection-programs/{program_id}/receipts",
            json={"item_id": sampled[3], "receipt_present": True, "confirmed_ok": True},
            headers={**_auth(self.reviewer), "Idempotency-Key": f"rcpt-{sampled[3]}"},
        ).json()["zone"]
        self.assertEqual(zone_view["checked_count"], 4)
        self.assertEqual(zone_view["miss_count"], 0)

        # 第 5 张缺回单：按需二检计漏检；累计 1 漏 / 5 查，CP 上界约 0.451，低于 0.55 门槛。
        response = self.client.post(
            f"/api/inspection-programs/{program_id}/receipts",
            json={"item_id": sampled[4], "receipt_present": False, "confirmed_ok": True},
            headers=_auth(self.reviewer),
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["counted_as_miss"])
        self.assertTrue(body["receipt_missing"])
        self.assertEqual(body["item_state"], "checked-miss")
        self.assertEqual(body["zone"]["issue_state"], "issuing")
        self.assertTrue(body["zone"]["gate_passes"])
        self.assertEqual(body["zone"]["checked_count"], 5)
        self.assertEqual(body["zone"]["miss_count"], 1)

        response = self.client.post(
            f"/api/inspection-programs/{program_id}/corrections",
            json={"item_id": sampled[4]}, headers=_auth(self.reviewer),
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["item_state"], "corrected")
        self.assertEqual(response.json()["zone"]["corrected_count"], 1)
        # 更正不抹掉漏检口径。
        self.assertEqual(response.json()["zone"]["miss_count"], 1)
        # 更正只接受一次。
        response = self.client.post(
            f"/api/inspection-programs/{program_id}/corrections",
            json={"item_id": sampled[4]}, headers=_auth(self.reviewer),
        )
        self.assertEqual(response.status_code, 409)

        # 补查派位：实物冲突优先；重试不重复占位。
        response = self.client.post(
            f"/api/inspection-programs/{program_id}/recheck-allocations",
            json={"slots": 2}, headers={**_auth(self.reviewer), "Idempotency-Key": "alloc-1"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        first_batch = response.json()["assigned_item_ids"]
        self.assertEqual(len(first_batch), 2)
        self.assertTrue(all(item in conflicts for item in first_batch))
        replay = self.client.post(
            f"/api/inspection-programs/{program_id}/recheck-allocations",
            json={"slots": 2}, headers={**_auth(self.reviewer), "Idempotency-Key": "alloc-1"},
        ).json()
        self.assertEqual(replay["assigned_item_ids"], first_batch)
        # 再来一次只领剩余 waiting 任务，已占位的不重复（共 14 个实物冲突件，剩 12 个）。
        response = self.client.post(
            f"/api/inspection-programs/{program_id}/recheck-allocations",
            json={"slots": 20}, headers=_auth(self.reviewer),
        )
        second_batch = response.json()["assigned_item_ids"]
        self.assertFalse(set(first_batch) & set(second_batch))
        all_assigned = set(first_batch) | set(second_batch)
        self.assertEqual(set(all_assigned), set(conflicts))

        # 完成补查后任务关闭，回读可见去向。
        task = next(t for t in self.client.get(
            f"/api/inspection-programs/{program_id}/recheck-tasks", headers=_auth(self.reader)
        ).json() if t["item_id"] == first_batch[0])
        response = self.client.post(
            f"/api/inspection-programs/{program_id}/recheck-tasks/{task['task_id']}/complete",
            headers=_auth(self.reviewer),
        )
        self.assertEqual(response.status_code, 200, response.text)
        readback = self.client.get(
            f"/api/inspection-programs/{program_id}/items/{first_batch[0]}",
            headers=_auth(self.reader),
        ).json()
        self.assertEqual(readback["item_state"], "recheck-done")
        self.assertEqual(readback["recheck"]["task_state"], "done")

    def test_zone_stop_enqueues_exempt_items_and_blocks_further_reshelving(self):
        run_id, records = self._approved_run("stop")
        # 低门槛：第一张缺回单（1 漏 / 1 查，上界为 1）立即越线停发。
        program = self._create_program(run_id, 0.5, sample_size=2, capacity=3, key="prog-stop")
        program_id = program["program_id"]
        by_id = {row["id"]: row for row in records}
        low_risk_by_zone = {}
        for row in records:
            if row["route_reason"] == "routine-checklist":
                low_risk_by_zone.setdefault(row["zone"], []).append(row["id"])
        # 选低风险件最多的柜区，保证抽中之外还有可免检归位的物件。
        target_zone = max(low_risk_by_zone, key=lambda zone: len(low_risk_by_zone[zone]))
        zone_sample = program["samples"][target_zone]
        sampled = sorted(zone_sample)

        # 先把同区抽中件之外的低风险件免检归位，制造“停发区已免检归位”的物件。
        low_risk = low_risk_by_zone[target_zone]
        exempt_first = next(item for item in low_risk if item not in zone_sample)
        response = self.client.post(
            f"/api/inspection-programs/{program_id}/reshelve",
            json={"item_id": exempt_first}, headers=_auth(self.reviewer),
        )
        self.assertEqual(response.status_code, 200)
        # 抽中件先归位进入待回单状态。
        for item_id in sampled:
            response = self.client.post(
                f"/api/inspection-programs/{program_id}/reshelve",
                json={"item_id": item_id}, headers=_auth(self.reviewer),
            )
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["item_state"], "sampled-pending-receipt")

        # 第一张抽中件缺回单 -> 停发（1 漏 / 1 查，上界为 1）。
        response = self.client.post(
            f"/api/inspection-programs/{program_id}/receipts",
            json={"item_id": sampled[0], "receipt_present": False, "confirmed_ok": True},
            headers=_auth(self.reviewer),
        )
        body = response.json()
        self.assertEqual(body["zone"]["issue_state"], "stopped")
        self.assertFalse(body["zone"]["gate_passes"])
        self.assertIsNotNone(body["zone"]["stopped_at"])
        self.assertIn(exempt_first, body["recheck_enqueued"])
        self.assertIn(sampled[0], body["recheck_enqueued"])

        # 停发区不能再办免检归位。
        another = next(item for item in low_risk
                       if item not in (exempt_first, sampled[0], sampled[1]))
        response = self.client.post(
            f"/api/inspection-programs/{program_id}/reshelve",
            json={"item_id": another}, headers=_auth(self.reviewer),
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["code"], "zone_issue_stopped")

        # 更正回单不能恢复发放。
        response = self.client.post(
            f"/api/inspection-programs/{program_id}/corrections",
            json={"item_id": sampled[0]}, headers=_auth(self.reviewer),
        )
        self.assertEqual(response.json()["zone"]["issue_state"], "stopped")

        # 派位顺序：实物冲突先于停发区免检件；排不下的留 waiting。
        conflicts = [row["id"] for row in records if row["route_reason"] == "physical-evidence-conflict"]
        response = self.client.post(
            f"/api/inspection-programs/{program_id}/recheck-allocations",
            json={"slots": 1}, headers={**_auth(self.reviewer), "Idempotency-Key": "stop-alloc"},
        )
        assigned = response.json()["assigned_item_ids"]
        self.assertEqual(len(assigned), 1)
        self.assertIn(assigned[0], conflicts)
        waiting = response.json()["waiting"]
        waiting_ids = {task["item_id"] for task in waiting}
        self.assertIn(exempt_first, waiting_ids)
        priorities = {task["item_id"]: task["priority"] for task in waiting}
        self.assertEqual(priorities[exempt_first], "stopped-zone-exempt")

        # 已开查照查：再次派位只动 waiting，已 assigned 的不回挪、不重复占位。
        response = self.client.post(
            f"/api/inspection-programs/{program_id}/recheck-allocations",
            json={"slots": 10}, headers=_auth(self.reviewer),
        )
        second = set(response.json()["assigned_item_ids"])
        self.assertNotIn(assigned[0], second)
        # 10 个余位先被剩余实物冲突件占满，停发区免检件排不下继续待查。
        still_waiting = {task["item_id"] for task in response.json()["waiting"]}
        self.assertIn(exempt_first, still_waiting)
        self.assertTrue(second.issubset(set(conflicts)))

        # 实物冲突全部派出后，再派位才轮到停发区已免检归位的物件。
        response = self.client.post(
            f"/api/inspection-programs/{program_id}/recheck-allocations",
            json={"slots": 10}, headers=_auth(self.reviewer),
        )
        third = set(response.json()["assigned_item_ids"])
        self.assertIn(exempt_first, third)
        self.assertNotIn(assigned[0], third)

    def test_manual_recheck_request_and_ledger_ordering(self):
        run_id, records = self._approved_run("manual")
        program = self._create_program(run_id, 0.95, sample_size=1, capacity=2, key="prog-manual")
        program_id = program["program_id"]
        low_risk = [row["id"] for row in records if row["route_reason"] == "routine-checklist"]
        target = low_risk[0]
        response = self.client.post(
            f"/api/inspection-programs/{program_id}/recheck-requests",
            json={"item_id": target},
            headers={**_auth(self.reviewer), "Idempotency-Key": f"man-{target}"},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["priority"], "manual")
        # 重复请求被拒，不产生第二条任务。
        response = self.client.post(
            f"/api/inspection-programs/{program_id}/recheck-requests",
            json={"item_id": target}, headers=_auth(self.reviewer),
        )
        self.assertEqual(response.status_code, 409)
        tasks = self.client.get(
            f"/api/inspection-programs/{program_id}/recheck-tasks", headers=_auth(self.reader)
        ).json()
        self.assertEqual(len([t for t in tasks if t["item_id"] == target]), 1)

        # 账本按入账次序全局递增，回读事件流。
        events = self.client.get(
            f"/api/inspection-programs/{program_id}/events?limit=200", headers=_auth(self.reader)
        ).json()
        seqs = [event["seq"] for event in events]
        self.assertEqual(seqs, sorted(seqs, reverse=True))
        self.assertEqual(len(seqs), len(set(seqs)))


if __name__ == "__main__":
    unittest.main()
