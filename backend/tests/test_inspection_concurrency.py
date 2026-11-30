"""并发测试：账本全局次序、并行归位/更正不串号、派位不重复占位。"""
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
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
from src.security import issue_token, password_digest
from src.services import compute
from src.services.datasets import prepare


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


class InspectionConcurrencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if pool._closed:
            pool.open(wait=True)
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls):
        # 连接池为进程级单例，交由最后一个测试类或解释器退出回收，避免跨类重开失败。
        pass

    def setUp(self):
        cache.write_allowed = lambda *a, **k: True
        from src.routes import inspection as inspection_routes
        inspection_routes.write_allowed = lambda *a, **k: True
        with pool.connection() as conn:
            for table in ("recheck_tasks", "exemption_events", "exemption_zone_rollups",
                          "exemption_items", "exemption_programs", "reviews", "runs",
                          "datasets", "audit_events"):
                conn.execute(f"TRUNCATE TABLE {table} RESTART IDENTITY CASCADE")
            for role in ("analyst", "reviewer"):
                if users.by_username(conn, role) is None:
                    users.insert(conn, role, role, password_digest("Local-locker-2026!"))
            self.analyst = issue_token(str(users.by_username(conn, "analyst")["id"]))
            self.reviewer = issue_token(str(users.by_username(conn, "reviewer")["id"]))

    def _program(self):
        from src.schemas.datasets import DatasetInput
        batch_name = f"conc-{uuid4()}.csv"
        rows = prepare(DatasetInput(name=batch_name, rows=sample_rows()))[0]
        payload = {"name": batch_name, "rows": rows}
        response = self.client.post("/api/locker-placement-intakes", json=payload, headers=_auth(self.analyst))
        dataset_id = response.json()["id"]
        response = self.client.post(
            "/api/runs", json={"dataset_id": dataset_id, "parameters": Parameters().model_dump()},
            headers={**_auth(self.analyst), "Idempotency-Key": str(uuid4())},
        )
        run_id = response.json()["id"]
        self.assertTrue(compute.process_one())
        self.client.put(
            f"/api/runs/{run_id}/review",
            json={"verdict": "approve", "note": "指标达到交接门槛，同意发布。"},
            headers=_auth(self.reviewer),
        )
        response = self.client.post(
            "/api/inspection-programs",
            json={"run_id": run_id, "duty_threshold": 0.95, "zone_sample_size": 5,
                  "recheck_capacity": 50, "sampling_seed": 20261130},
            headers=_auth(self.reviewer),
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def test_concurrent_reshelve_orders_ledger_and_never_double_handles(self):
        program = self._program()
        program_id = program["program_id"]
        detail = self.client.get(f"/api/inspection-programs/{program_id}",
                                 headers=_auth(self.reviewer)).json()
        waiting = [item["item_id"] for item in detail["items"]
                   if item["item_state"] == "waiting-reshelve" and item["risk_class"] == "low-risk"]
        self.assertGreaterEqual(len(waiting), 6)

        def reshelve(item_id):
            return self.client.post(
                f"/api/inspection-programs/{program_id}/reshelve",
                json={"item_id": item_id},
                headers={**_auth(self.reviewer), "Idempotency-Key": f"c-{item_id}"},
            ).status_code

        with ThreadPoolExecutor(max_workers=6) as pool_exec:
            statuses = list(pool_exec.map(reshelve, waiting))
        self.assertTrue(all(code == 200 for code in statuses), statuses)

        # 同键并发重试：幂等重放，不产生第二条账本事件，状态不被回退。
        with ThreadPoolExecutor(max_workers=6) as pool_exec:
            retry = list(pool_exec.map(reshelve, waiting))
        self.assertTrue(all(code == 200 for code in retry), retry)

        events = self.client.get(
            f"/api/inspection-programs/{program_id}/events?limit=200", headers=_auth(self.reviewer)
        ).json()
        reshelve_events = [event for event in events if event["event_type"] == "reshelve"]
        self.assertEqual(len(reshelve_events), len(waiting))
        seqs = [event["seq"] for event in reshelve_events]
        self.assertEqual(len(seqs), len(set(seqs)))
        # 全局入账次序单调。
        all_seqs = [event["seq"] for event in events]
        self.assertEqual(all_seqs, sorted(all_seqs, reverse=True))

        items = self.client.get(f"/api/inspection-programs/{program_id}",
                                headers=_auth(self.reviewer)).json()["items"]
        handled = {item["item_id"]: item for item in items if item["item_id"] in waiting}
        self.assertTrue(all(handled[i]["item_state"] in
                            ("exempt-reshelved", "sampled-pending-receipt") for i in waiting))
        self.assertTrue(all(handled[i]["ledger_seq"] > 0 for i in waiting))

    def test_concurrent_allocation_never_double_books_a_slot(self):
        program = self._program()
        program_id = program["program_id"]
        tasks = self.client.get(f"/api/inspection-programs/{program_id}/recheck-tasks",
                                headers=_auth(self.reviewer)).json()
        total = len(tasks)

        def allocate(_idx):
            return self.client.post(
                f"/api/inspection-programs/{program_id}/recheck-allocations",
                json={"slots": 4}, headers={**_auth(self.reviewer),
                                             "Idempotency-Key": f"alloc-{_idx}-{uuid4()}"},
            ).json()["assigned_item_ids"]

        with ThreadPoolExecutor(max_workers=4) as pool_exec:
            batches = list(pool_exec.map(allocate, range(8)))
        flat = [item for batch in batches for item in batch]
        # 任意物件至多占位一次。
        self.assertEqual(len(flat), len(set(flat)))
        # 总量不超过队列，且最终全部 waiting 任务都能被派出。
        self.assertLessEqual(len(flat), total)
        remaining = self.client.post(
            f"/api/inspection-programs/{program_id}/recheck-allocations",
            json={"slots": 100}, headers=_auth(self.reviewer),
        ).json()["assigned_item_ids"]
        self.assertFalse(set(flat) & set(remaining))
        final = self.client.get(f"/api/inspection-programs/{program_id}/recheck-tasks",
                                headers=_auth(self.reviewer)).json()
        self.assertTrue(all(task["task_state"] in ("assigned", "done") for task in final))
        self.assertEqual(len([t for t in final if t["task_state"] == "assigned"]), total)


if __name__ == "__main__":
    unittest.main()
