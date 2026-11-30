"""补查派位：已开查照查不回挪，余位先实物冲突、再停发区免检件，排不下待查。"""

PRIORITY_ORDER = {"physical-conflict": 0, "stopped-zone-exempt": 1, "manual": 2}


def allocate(waiting_tasks: list[dict], capacity: int) -> list[str]:
    """返回本次新占位的任务 id，按优先级与入账次序排序；重试不会重复占位。"""
    if capacity <= 0:
        return []
    ordered = sorted(
        waiting_tasks,
        key=lambda task: (PRIORITY_ORDER[task["priority"]], task["origin_seq"], str(task["id"])),
    )
    return [str(task["id"]) for task in ordered[:capacity]]
