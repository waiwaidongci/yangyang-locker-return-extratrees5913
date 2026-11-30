"""免检归位工作流事务：更正与免检归位并发，按入账次序办。"""
from uuid import uuid4

from src.database import pool
from src.domain import inspection_queue, inspection_sampling, inspection_workflow as flow
from src.domain.inspection_stats import gate_passes
from src.enums import RunState, Verdict
from src.errors import Problem
from src.models import audit, inspection as store, runs
from src.models.reviews import retrieve as review_retrieve


def _not_found(program_id):
    raise Problem(404, "program_missing", "Exemption program was not found.")


def _program_or_404(conn, program_id, lock=False):
    program = store.get_program(conn, program_id, lock=lock)
    if program is None:
        _not_found(program_id)
    return program


def _as_float(value):
    return None if value is None else float(value)


def _as_iso(value):
    return None if value is None else value.isoformat()


def _zone_view(zone, threshold):
    return {
        "zone": zone["zone"],
        "issue_state": zone["issue_state"],
        "sampled_count": zone["sampled_count"],
        "checked_count": zone["checked_count"],
        "miss_count": zone["miss_count"],
        "corrected_count": zone["corrected_count"],
        "miss_rate_upper_bound": _as_float(zone["bound"]),
        "gate_passes": None if zone["bound"] is None else gate_passes(zone["bound"], threshold),
        "stopped_at": _as_iso(zone["stopped_at"]),
        "stop_seq": zone["stop_seq"],
        "updated_seq": zone["updated_seq"],
    }


def _item_view(item):
    return {
        "program_id": item["program_id"],
        "item_id": item["item_id"],
        "zone": item["zone"],
        "risk_class": item["risk_class"],
        "item_state": item["item_state"],
        "sampled": item["sampled"],
        "sample_seq": item["sample_seq"],
        "ledger_seq": item["ledger_seq"],
        "reshelved_at": item["reshelved_at"],
        "reshelve_bound": _as_float(item["reshelve_bound"]),
        "receipt_missing": item["receipt_missing"],
        "reshelve_event_id": item["reshelve_event_id"],
    }


def _task_view(task):
    return {
        "task_id": str(task["id"]),
        "item_id": task["item_id"],
        "priority": task["priority"],
        "task_state": task["task_state"],
        "origin_seq": task["origin_seq"],
        "assigned_at": _as_iso(task["assigned_at"]),
        "completed_at": _as_iso(task["completed_at"]),
    }


def create_program(data, actor_id, key):
    with pool.connection() as conn:
        existing = store.get_program_by_run(conn, data.run_id)
        if existing is not None:
            replay = store.find_event_by_key(conn, existing["id"], actor_id, key)
            if replay is not None:
                return replay["payload"]
            raise Problem(409, "program_exists", "This run already has an exemption program.")
        run = runs.retrieve(conn, data.run_id)
        if run is None:
            raise Problem(404, "run_missing", "Run was not found.")
        if run["state"] != RunState.SUCCEEDED:
            raise Problem(409, "run_not_complete", "Program requires a successful run.")
        review = review_retrieve(conn, data.run_id)
        if review is None or review["verdict"] != Verdict.APPROVE:
            raise Problem(409, "release_not_approved", "Program requires reviewer approval.")

        records = run["report"]["artifact"]["records"]
        items = flow.classify(records)
        if not items:
            raise Problem(422, "no_exemption_candidates", "The release contains no routable items.")
        program_id = uuid4()
        store.create_program(conn, program_id, data.run_id, actor_id, data.duty_threshold,
                             data.confidence, data.zone_sample_size, data.sampling_seed,
                             data.recheck_capacity)
        for item in items.values():
            store.insert_item(conn, program_id, item)

        # 先定拟免二检的物件，再按柜区随机抽检。
        grouped = flow.low_risk_zones(items)
        sampled = inspection_sampling.pick_samples(grouped, data.zone_sample_size, data.sampling_seed)
        zones = sorted({item["zone"] for item in items.values()})
        zone_initial = {}
        sample_seq = 0
        for zone in zones:
            picks = sampled.get(zone, [])
            for item_id in picks:
                sample_seq += 1
                store.mark_sampled(conn, program_id, item_id, sample_seq)
            zone_initial[zone] = {
                "issue_state": flow.ZONE_ISSUING, "sampled_count": len(picks),
                "checked_count": 0, "miss_count": 0, "corrected_count": 0,
                "bound": None, "stopped_at": None, "stop_seq": None, "updated_seq": 0,
            }
            store.upsert_zone(conn, program_id, zone, zone_initial[zone])

        # 实物冲突件开计划即入补查队列，余位分配时优先级最高。
        seq = store.next_seq(conn, program_id)
        for item in items.values():
            if item["risk_class"] == flow.RISK_CONFLICT:
                store.create_task(conn, program_id, item["item_id"], flow.PRIORITY_CONFLICT, seq)
        payload = {
            "program_id": str(program_id),
            "run_id": str(data.run_id),
            "duty_threshold": data.duty_threshold,
            "confidence": data.confidence,
            "zone_sample_size": data.zone_sample_size,
            "sampling_seed": data.sampling_seed,
            "recheck_capacity": data.recheck_capacity,
            "items": len(items),
            "samples_by_zone": {zone: len(picks) for zone, picks in sorted(sampled.items())},
            "samples": {zone: picks for zone, picks in sorted(sampled.items())},
            "zones": [_zone_view(store.get_zone(conn, program_id, zone), data.duty_threshold) for zone in zones],
            "created_seq": seq,
        }
        store.append_event(conn, program_id, seq, "program-created", payload, actor_id, request_key=key)
        audit.record(conn, actor_id, "exemption.program_created", program_id,
                     {"run_id": str(data.run_id), "items": len(items)})
        return payload


def get_program(program_id):
    with pool.connection() as conn:
        program = _program_or_404(conn, program_id)
        zones = [_zone_view(row, float(program["duty_threshold"])) for row in store.list_zones(conn, program_id)]
        items = [_item_view(row) for row in store.list_items(conn, program_id)]
        tasks = [_task_view(row) for row in store.list_tasks(conn, program_id)]
    return {
        "program_id": str(program["id"]), "run_id": str(program["run_id"]),
        "duty_threshold": float(program["duty_threshold"]),
        "confidence": float(program["confidence"]),
        "zone_sample_size": program["zone_sample_size"],
        "sampling_seed": program["sampling_seed"],
        "recheck_capacity": program["recheck_capacity"],
        "created_at": program["created_at"],
        "zones": zones, "items": items, "recheck_tasks": tasks,
    }


def reshelve(program_id, data, actor_id, key):
    with pool.connection() as conn:
        program = _program_or_404(conn, program_id, lock=True)
        replay = store.find_event_by_key(conn, program_id, actor_id, key)
        if replay is not None:
            return replay["payload"]
        item = store.get_item(conn, program_id, data.item_id, lock=True)
        if item is None:
            raise Problem(404, "item_missing", "Item is not part of this exemption program.")
        if item["risk_class"] != flow.RISK_LOW:
            raise Problem(409, "item_not_exemptible", "Only low-risk items can use exempt reshelving.")
        if item["item_state"] != flow.STATE_WAITING:
            raise Problem(409, "item_already_handled", f"Item state is {item['item_state']}.")
        zone = store.get_zone(conn, program_id, item["zone"], lock=True)
        if zone["issue_state"] != flow.ZONE_ISSUING:
            raise Problem(409, "zone_issue_stopped", "This locker zone has stopped exempt issuance.")

        seq = store.next_seq(conn, program_id)
        new_state = flow.STATE_SAMPLED_PENDING if item["sampled"] else flow.STATE_RESHELVED
        store.update_item(
            conn, program_id, data.item_id,
            item_state=new_state, ledger_seq=seq, reshelved_at=store.raw("now()"),
            reshelve_bound=zone["bound"],
        )
        # 先落事件再回填事件 id，保持“按入账次序办”的可回读链路。
        payload = {
            "program_id": str(program_id), "item_id": data.item_id, "zone": item["zone"],
            "event_type": "reshelve", "seq": seq,
            "item_state": new_state, "sampled": item["sampled"],
            "reshelve_bound": _as_float(zone["bound"]),
        }
        store.append_event(conn, program_id, seq, "reshelve", payload, actor_id,
                           item_id=data.item_id, request_key=key)
        event_pk = conn.execute(
            "SELECT id FROM exemption_events WHERE program_id=%s AND seq=%s", (program_id, seq)
        ).fetchone()["id"]
        store.update_item(conn, program_id, data.item_id, reshelve_event_id=event_pk)
        audit.record(conn, actor_id, "exemption.reshelved", program_id,
                     {"item_id": data.item_id, "zone": item["zone"], "seq": seq})
        return payload


def register_receipt(program_id, data, actor_id, key):
    with pool.connection() as conn:
        program = _program_or_404(conn, program_id, lock=True)
        replay = store.find_event_by_key(conn, program_id, actor_id, key)
        if replay is not None:
            return replay["payload"]
        item = store.get_item(conn, program_id, data.item_id, lock=True)
        if item is None:
            raise Problem(404, "item_missing", "Item is not part of this exemption program.")
        if item["item_state"] != flow.STATE_SAMPLED_PENDING:
            raise Problem(409, "receipt_not_expected",
                          f"Receipts are only recorded for sampled items; state is {item['item_state']}.")

        # 缺回单一律按需二检（漏复核）计。
        missing = not data.receipt_present
        miss = missing or not data.confirmed_ok
        zone = store.get_zone(conn, program_id, item["zone"], lock=True)
        seq = store.next_seq(conn, program_id)
        updated = flow.rollup(zone, misses_delta=int(miss), checked_delta=1, corrected_delta=0,
                              confidence=float(program["confidence"]),
                              threshold=float(program["duty_threshold"]), seq=seq)
        stopped_now = zone["issue_state"] == flow.ZONE_ISSUING and updated["issue_state"] == flow.ZONE_STOPPED
        store.upsert_zone(conn, program_id, item["zone"], updated)

        if miss:
            new_state = flow.STATE_CHECKED_MISS
        else:
            new_state = flow.STATE_CHECKED_OK
        store.update_item(conn, program_id, data.item_id,
                          item_state=new_state, receipt_missing=missing, ledger_seq=seq)

        enqueued = []
        if stopped_now:
            # 停发区已免检归位的物件补入补查队列，排在实物冲突件之后。
            for exempt in store.list_exempt_items_in_zone(conn, program_id, item["zone"]):
                if exempt["item_id"] == data.item_id:
                    continue
                existing = store.get_task_by_item(conn, program_id, exempt["item_id"])
                if existing is None:
                    store.create_task(conn, program_id, exempt["item_id"],
                                      flow.PRIORITY_STOPPED, seq)
                    enqueued.append(exempt["item_id"])
            store.update_item(conn, program_id, data.item_id, item_state=flow.STATE_RECHECK_QUEUED)
            store.create_task(conn, program_id, data.item_id, flow.PRIORITY_STOPPED, seq)
            enqueued.append(data.item_id)
            new_state = flow.STATE_RECHECK_QUEUED

        payload = {
            "program_id": str(program_id), "item_id": data.item_id,
            "event_type": "receipt", "seq": seq,
            "receipt_present": data.receipt_present, "receipt_missing": missing,
            "counted_as_miss": miss,
            "item_state": new_state,
            "zone": _zone_view(store.get_zone(conn, program_id, item["zone"]),
                               float(program["duty_threshold"])),
            "recheck_enqueued": enqueued,
        }
        store.append_event(conn, program_id, seq, "receipt", payload, actor_id,
                           item_id=data.item_id, request_key=key)
        audit.record(conn, actor_id, "exemption.receipt_recorded", program_id,
                     {"item_id": data.item_id, "miss": miss, "seq": seq,
                      "zone_stopped": stopped_now})
        return payload


def correct(program_id, data, actor_id, key):
    with pool.connection() as conn:
        program = _program_or_404(conn, program_id, lock=True)
        replay = store.find_event_by_key(conn, program_id, actor_id, key)
        if replay is not None:
            return replay["payload"]
        item = store.get_item(conn, program_id, data.item_id, lock=True)
        if item is None:
            raise Problem(404, "item_missing", "Item is not part of this exemption program.")
        if item["item_state"] not in (flow.STATE_CHECKED_MISS, flow.STATE_RECHECK_QUEUED):
            raise Problem(409, "correction_not_allowed",
                          f"Corrections apply to checked-miss items; state is {item['item_state']}.")
        zone = store.get_zone(conn, program_id, item["zone"], lock=True)
        seq = store.next_seq(conn, program_id)
        # 更正回单不抹掉原漏检计数，只追加更正数；上界仍按原漏检口径重算，超线即停发。
        updated = flow.rollup(zone, misses_delta=0, checked_delta=0, corrected_delta=1,
                              confidence=float(program["confidence"]),
                              threshold=float(program["duty_threshold"]), seq=seq)
        store.upsert_zone(conn, program_id, item["zone"], updated)
        # 已进补查队列的物件保留队列，仅追加更正标记，不撤销补查。
        if item["item_state"] == flow.STATE_CHECKED_MISS:
            store.update_item(conn, program_id, data.item_id,
                              item_state=flow.STATE_CORRECTED, ledger_seq=seq)
            final_state = flow.STATE_CORRECTED
        else:
            store.update_item(conn, program_id, data.item_id, ledger_seq=seq)
            final_state = item["item_state"]
        payload = {
            "program_id": str(program_id), "item_id": data.item_id,
            "event_type": "correction", "seq": seq,
            "item_state": final_state,
            "zone": _zone_view(store.get_zone(conn, program_id, item["zone"]),
                               float(program["duty_threshold"])),
        }
        store.append_event(conn, program_id, seq, "correction", payload, actor_id,
                           item_id=data.item_id, request_key=key)
        audit.record(conn, actor_id, "exemption.corrected", program_id,
                     {"item_id": data.item_id, "seq": seq})
        return payload


def request_recheck(program_id, data, actor_id, key):
    with pool.connection() as conn:
        program = _program_or_404(conn, program_id, lock=True)
        replay = store.find_event_by_key(conn, program_id, actor_id, key)
        if replay is not None:
            return replay["payload"]
        item = store.get_item(conn, program_id, data.item_id, lock=True)
        if item is None:
            raise Problem(404, "item_missing", "Item is not part of this exemption program.")
        existing = store.get_task_by_item(conn, program_id, data.item_id)
        if existing is not None and existing["task_state"] != "cancelled":
            raise Problem(409, "recheck_already_queued", "This item already has a recheck task.")
        seq = store.next_seq(conn, program_id)
        store.create_task(conn, program_id, data.item_id, flow.PRIORITY_MANUAL, seq)
        if item["item_state"] in (flow.STATE_RESHELVED, flow.STATE_SAMPLED_PENDING):
            store.update_item(conn, program_id, data.item_id,
                              item_state=flow.STATE_RECHECK_QUEUED, ledger_seq=seq)
        payload = {
            "program_id": str(program_id), "item_id": data.item_id, "zone": item["zone"],
            "event_type": "recheck-request", "seq": seq,
            "priority": flow.PRIORITY_MANUAL, "task_state": "waiting",
        }
        store.append_event(conn, program_id, seq, "recheck-request", payload, actor_id,
                           item_id=data.item_id, request_key=key)
        audit.record(conn, actor_id, "exemption.recheck_requested", program_id,
                     {"item_id": data.item_id, "seq": seq})
        return payload


def allocate(program_id, data, actor_id, key):
    with pool.connection() as conn:
        program = _program_or_404(conn, program_id, lock=True)
        replay = store.find_event_by_key(conn, program_id, actor_id, key)
        if replay is not None:
            return replay["payload"]
        seq = store.next_seq(conn, program_id)
        waiting = store.list_waiting_tasks(conn, program_id, lock=True)
        # 已开查的照查：只动 waiting 任务，assigned/done 永不回挪。
        chosen_ids = inspection_queue.allocate(waiting, data.slots)
        chosen = []
        for task_id in chosen_ids:
            task = store.get_task(conn, task_id, lock=True)
            if task is None or task["task_state"] != "waiting":
                continue  # 并发下被他人领走则跳过，重试不重复占位。
            store.mark_task_assigned(conn, task_id)
            item = store.get_item(conn, program_id, task["item_id"], lock=True)
            if item is not None and item["item_state"] in (
                flow.STATE_WAITING, flow.STATE_RESHELVED, flow.STATE_SAMPLED_PENDING,
                flow.STATE_RECHECK_QUEUED,
            ):
                store.update_item(conn, program_id, task["item_id"],
                                  item_state=flow.STATE_RECHECK_ASSIGNED, ledger_seq=seq)
            chosen.append(task["item_id"])
        remaining = [
            _task_view(row) for row in store.list_waiting_tasks(conn, program_id)
        ]
        payload = {
            "program_id": str(program_id), "event_type": "recheck-allocate", "seq": seq,
            "requested_slots": data.slots,
            "assigned_item_ids": chosen,
            "assigned_count": len(chosen),
            "capacity_total": program["recheck_capacity"],
            "waiting": remaining,
        }
        store.append_event(conn, program_id, seq, "recheck-allocate", payload, actor_id,
                           request_key=key)
        audit.record(conn, actor_id, "exemption.recheck_allocated", program_id,
                     {"assigned": len(chosen), "seq": seq})
        return payload


def complete_recheck(program_id, task_id, actor_id, key):
    with pool.connection() as conn:
        task = store.get_task(conn, task_id, lock=True)
        if task is None or task["program_id"] != program_id:
            raise Problem(404, "task_missing", "Recheck task was not found.")
        program = _program_or_404(conn, program_id, lock=True)
        replay = store.find_event_by_key(conn, program["id"], actor_id, key)
        if replay is not None:
            return replay["payload"]
        if task["task_state"] != "assigned":
            raise Problem(409, "task_not_assigned", f"Task state is {task['task_state']}.")
        seq = store.next_seq(conn, program["id"])
        store.mark_task_done(conn, task_id)
        item = store.get_item(conn, program["id"], task["item_id"], lock=True)
        if item is not None:
            store.update_item(conn, program["id"], task["item_id"],
                              item_state=flow.STATE_RECHECK_DONE, ledger_seq=seq)
        payload = {
            "program_id": str(program["id"]), "task_id": str(task_id),
            "item_id": task["item_id"], "event_type": "recheck-complete", "seq": seq,
            "task_state": "done",
        }
        store.append_event(conn, program["id"], seq, "recheck-complete", payload, actor_id,
                           item_id=task["item_id"], request_key=key)
        audit.record(conn, actor_id, "exemption.recheck_completed", program["id"],
                     {"item_id": task["item_id"], "seq": seq})
        return payload


def read_item(program_id, item_id):
    with pool.connection() as conn:
        _program_or_404(conn, program_id)
        item = store.get_item(conn, program_id, item_id)
        if item is None:
            raise Problem(404, "item_missing", "Item is not part of this exemption program.")
        task = store.get_task_by_item(conn, program_id, item_id)
        zone = store.get_zone(conn, program_id, item["zone"])
    view = _item_view(item)
    # 回读能查到归位时的上界快照和补查去向。
    view["reshelve_miss_rate_upper_bound"] = _as_float(item["reshelve_bound"])
    if task is not None:
        task_view = _task_view(task)
        task_view["assigned_at"] = task["assigned_at"]
        task_view["completed_at"] = task["completed_at"]
    else:
        task_view = None
    view["recheck"] = task_view
    view["zone_issue_state"] = zone["issue_state"]
    return view


def read_events(program_id, limit, offset):
    with pool.connection() as conn:
        _program_or_404(conn, program_id)
        rows = store.list_events(conn, program_id, limit, offset)
    return [
        {"seq": row["seq"], "event_type": row["event_type"], "item_id": row["item_id"],
         "payload": row["payload"], "created_at": row["created_at"]}
        for row in rows
    ]


def list_tasks(program_id):
    with pool.connection() as conn:
        _program_or_404(conn, program_id)
        return [_task_view(row) for row in store.list_tasks(conn, program_id)]
