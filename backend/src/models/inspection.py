"""免检归位工作流的持久化查询。"""
from uuid import uuid4

from psycopg.types.json import Jsonb

ITEM_FIELDS = (
    "program_id, item_id, zone, risk_class, item_state, sampled, sample_seq, "
    "ledger_seq, reshelved_at, reshelve_bound, receipt_missing, reshelve_event_id"
)
ZONE_FIELDS = (
    "program_id, zone, issue_state, sampled_count, checked_count, miss_count, "
    "corrected_count, bound, stopped_at, stop_seq, updated_seq"
)
TASK_FIELDS = (
    "id, program_id, item_id, priority, task_state, origin_seq, assigned_at, completed_at, created_at"
)


def create_program(conn, program_id, run_id, actor_id, threshold, confidence, sample_size, seed, capacity):
    conn.execute(
        """INSERT INTO exemption_programs
        (id,run_id,created_by,duty_threshold,confidence,zone_sample_size,sampling_seed,recheck_capacity)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
        (program_id, run_id, actor_id, threshold, confidence, sample_size, seed, capacity),
    )


def get_program(conn, program_id, lock=False):
    suffix = " FOR UPDATE" if lock else ""
    return conn.execute(
        f"SELECT * FROM exemption_programs WHERE id=%s{suffix}", (program_id,)
    ).fetchone()


def get_program_by_run(conn, run_id):
    return conn.execute("SELECT * FROM exemption_programs WHERE run_id=%s", (run_id,)).fetchone()


def insert_item(conn, program_id, item):
    conn.execute(
        """INSERT INTO exemption_items(program_id,item_id,zone,risk_class,item_state)
        VALUES (%s,%s,%s,%s,%s)""",
        (program_id, item["item_id"], item["zone"], item["risk_class"], "waiting-reshelve"),
    )


def mark_sampled(conn, program_id, item_id, sample_seq):
    conn.execute(
        "UPDATE exemption_items SET sampled=true, sample_seq=%s WHERE program_id=%s AND item_id=%s",
        (sample_seq, program_id, item_id),
    )


def list_items(conn, program_id):
    return conn.execute(
        f"SELECT {ITEM_FIELDS} FROM exemption_items WHERE program_id=%s ORDER BY item_id", (program_id,)
    ).fetchall()


def get_item(conn, program_id, item_id, lock=False):
    suffix = " FOR UPDATE" if lock else ""
    return conn.execute(
        f"SELECT {ITEM_FIELDS} FROM exemption_items WHERE program_id=%s AND item_id=%s{suffix}",
        (program_id, item_id),
    ).fetchone()


class _Raw(str):
    """标记为直接内联的 SQL 表达式（仅用于固定常量 now()）。"""


def raw(expression: str) -> _Raw:
    return _Raw(expression)


def update_item(conn, program_id, item_id, **changes):
    if not changes:
        return
    assignments = ", ".join(
        f"{key}={value if isinstance(value, _Raw) else '%s'}" for key, value in changes.items()
    )
    args = [value for value in changes.values() if not isinstance(value, _Raw)]
    conn.execute(
        f"UPDATE exemption_items SET {assignments} WHERE program_id=%s AND item_id=%s",
        (*args, program_id, item_id),
    )


def upsert_zone(conn, program_id, zone, row):
    stopped_at = "now()" if row.get("stopped_at") is None and row["issue_state"] == "stopped" else "%s"
    args = [program_id, zone, row["issue_state"], row["sampled_count"], row["checked_count"],
            row["miss_count"], row["corrected_count"], row["bound"],
            row.get("stop_seq"), row["updated_seq"]]
    if stopped_at == "%s":
        args.insert(8, row.get("stopped_at"))
    conn.execute(
        f"""INSERT INTO exemption_zone_rollups
        (program_id,zone,issue_state,sampled_count,checked_count,miss_count,corrected_count,
         bound,stopped_at,stop_seq,updated_seq)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,{stopped_at},%s,%s)
        ON CONFLICT (program_id,zone) DO UPDATE SET
         issue_state=EXCLUDED.issue_state, sampled_count=EXCLUDED.sampled_count,
         checked_count=EXCLUDED.checked_count, miss_count=EXCLUDED.miss_count,
         corrected_count=EXCLUDED.corrected_count, bound=EXCLUDED.bound,
         stopped_at=EXCLUDED.stopped_at, stop_seq=EXCLUDED.stop_seq,
         updated_seq=EXCLUDED.updated_seq""",
        args,
    )


def get_zone(conn, program_id, zone, lock=False):
    suffix = " FOR UPDATE" if lock else ""
    return conn.execute(
        f"SELECT {ZONE_FIELDS} FROM exemption_zone_rollups WHERE program_id=%s AND zone=%s{suffix}",
        (program_id, zone),
    ).fetchone()


def list_zones(conn, program_id):
    return conn.execute(
        f"SELECT {ZONE_FIELDS} FROM exemption_zone_rollups WHERE program_id=%s ORDER BY zone", (program_id,)
    ).fetchall()


def list_exempt_items_in_zone(conn, program_id, zone):
    return conn.execute(
        f"""SELECT {ITEM_FIELDS} FROM exemption_items
        WHERE program_id=%s AND zone=%s AND risk_class='low-risk'
        AND item_state IN ('exempt-reshelved','sampled-pending-receipt')
        ORDER BY ledger_seq, item_id FOR UPDATE""",
        (program_id, zone),
    ).fetchall()


def next_seq(conn, program_id):
    row = conn.execute(
        "SELECT COALESCE(max(seq),0)+1 AS next FROM exemption_events WHERE program_id=%s", (program_id,)
    ).fetchone()
    return row["next"]


def append_event(conn, program_id, seq, event_type, payload, actor_id, item_id=None, request_key=None):
    conn.execute(
        """INSERT INTO exemption_events(program_id,seq,event_type,item_id,request_key,payload,actor_id)
        VALUES (%s,%s,%s,%s,%s,%s,%s)""",
        (program_id, seq, event_type, item_id, request_key, Jsonb(payload), actor_id),
    )


def find_event_by_key(conn, program_id, actor_id, request_key):
    if request_key is None:
        return None
    return conn.execute(
        "SELECT * FROM exemption_events WHERE program_id=%s AND actor_id=%s AND request_key=%s",
        (program_id, actor_id, request_key),
    ).fetchone()


def list_events(conn, program_id, limit, offset):
    return conn.execute(
        """SELECT id, program_id, seq, event_type, item_id, payload, actor_id, created_at
        FROM exemption_events WHERE program_id=%s ORDER BY seq DESC, id DESC LIMIT %s OFFSET %s""",
        (program_id, limit, offset),
    ).fetchall()


def create_task(conn, program_id, item_id, priority, origin_seq):
    conn.execute(
        """INSERT INTO recheck_tasks(id,program_id,item_id,priority,task_state,origin_seq)
        VALUES (%s,%s,%s,%s,'waiting',%s) ON CONFLICT (program_id,item_id) DO NOTHING""",
        (uuid4(), program_id, item_id, priority, origin_seq),
    )


def get_task_by_item(conn, program_id, item_id):
    return conn.execute(
        f"SELECT {TASK_FIELDS} FROM recheck_tasks WHERE program_id=%s AND item_id=%s",
        (program_id, item_id),
    ).fetchone()


def get_task(conn, task_id, lock=False):
    suffix = " FOR UPDATE" if lock else ""
    return conn.execute(
        f"SELECT {TASK_FIELDS} FROM recheck_tasks WHERE id=%s{suffix}", (task_id,)
    ).fetchone()


def list_waiting_tasks(conn, program_id, lock=False):
    suffix = " FOR UPDATE SKIP LOCKED" if lock else ""
    return conn.execute(
        f"""SELECT {TASK_FIELDS} FROM recheck_tasks
        WHERE program_id=%s AND task_state='waiting' ORDER BY priority, origin_seq, id{suffix}""",
        (program_id,),
    ).fetchall()


def list_tasks(conn, program_id):
    return conn.execute(
        f"SELECT {TASK_FIELDS} FROM recheck_tasks WHERE program_id=%s ORDER BY origin_seq, id", (program_id,)
    ).fetchall()


def mark_task_assigned(conn, task_id):
    conn.execute(
        "UPDATE recheck_tasks SET task_state='assigned', assigned_at=now() WHERE id=%s AND task_state='waiting'",
        (task_id,),
    )


def mark_task_done(conn, task_id):
    conn.execute(
        "UPDATE recheck_tasks SET task_state='done', completed_at=now() WHERE id=%s", (task_id,)
    )
