"""公告换版时交给接待员的复核结果。

签发一张公告新版时，所有仍持有该公告旧版出处的咨询团都要进入待复核名单。
同一个团可能在连续多版公告里一直没有换出处，但在任一版回执中只占一个名额；
回执同时给出首通电话应拨打的咨询号（按码头“先拦最早下水船”的顺序选取），
没有待复核团时该号码留空。
"""

# 首通电话排序时，缺失出发时间的咨询排在最后。
NO_DEPARTURE = 24 * 60


def _as_int(value):
    if type(value) is int and not isinstance(value, bool):
        return value
    return None


def parse_clock(value):
    """把 ``10:02`` 之类的时钟文本换算成当日分钟；无法解析时返回 None。"""
    if isinstance(value, str):
        text = value.strip()
        if ":" in text:
            hour, _, minute = text.partition(":")
            if hour.isdigit() and minute.isdigit():
                hour_i, minute_i = int(hour), int(minute)
                if 0 <= hour_i <= 23 and 0 <= minute_i <= 59:
                    return hour_i * 60 + minute_i
        if text.isdigit():
            return _as_int(int(text))
    return _as_int(value)


def _field(row, slots, names):
    """依次在 slots 与记录顶层寻找第一个存在的整数值字段。"""
    for container in (slots, row):
        if not isinstance(container, dict):
            continue
        for name in names:
            if name in container:
                parsed = parse_clock(container[name])
                if parsed is not None:
                    return parsed
    return None


def consultation_id(row):
    return row.get("id") if isinstance(row, dict) else None


def group_identity(row):
    """团的去重身份：优先使用槽位里的出行组号，否则用咨询号自身。"""
    slots = row.get("slots") if isinstance(row.get("slots"), dict) else {}
    group = slots.get("group")
    if isinstance(group, str) and group.strip():
        return group.strip()
    return row.get("id")


def departure_minute(row):
    return _field(row, row.get("slots"),
                  ("minute", "departure_minute", "launch_minute", "departure_at_minute",
                   "departure", "launch_at", "start_minute"))


def boat_count(row):
    value = _field(row, row.get("slots"),
                   ("craft", "boats", "boat_count", "craft_count", "vessel_count"))
    return value if value is not None and value >= 0 else 0


def cited_revision(row, permit):
    evidence = row.get("evidence")
    if isinstance(evidence, dict) and permit in evidence:
        return _as_int(evidence[permit])
    # 兼容以 citations 列表保存引证的记录形状。
    citations = row.get("citations")
    if isinstance(citations, list):
        for citation in citations:
            if isinstance(citation, dict) and citation.get("id") == permit:
                return _as_int(citation.get("revision"))
    return None


def call_sort_key(target):
    # 1) 码头规则：最早要下水的团先打电话；
    # 2) 同一出发时刻，船多的团优先（尽量少让船带旧出处下水）；
    # 3) 最后用咨询号保证结果稳定。
    departure = target["departure_minute"]
    return (departure is None, departure if departure is not None else NO_DEPARTURE,
            -target["craft"], target["consultation_id"])


def _target(row, gid, cited):
    return {
        "consultation_id": row["id"],
        "thread_id": row["id"],
        "group": gid,
        "departure_minute": departure_minute(row),
        "craft": boat_count(row),
        "cited_revision": cited,
    }


def pending_targets(records, permit, revision=None):
    """返回本次签发需要复核的团（每个团一个名额），按首通拨打顺序排列。

    ``revision`` 是签发前公告的现行版号 r：本次签发把 r 换成 r+1，因此仍引用
    版号 ``<= r`` 的咨询都持着这张公告的旧出处。若不传 ``revision``，则从
    records 中公告许可行的现行 revision 推断。
    """
    permit_row = next((row for row in records
                       if isinstance(row, dict) and row.get("id") == permit
                       and row.get("kind") == "permit"), None)
    cutoff = revision
    if cutoff is None and permit_row is not None:
        cutoff = _as_int(permit_row.get("revision"))
    if cutoff is None:
        cutoff = 10**9

    chosen = {}
    first_seen = []
    for row in records:
        if not isinstance(row, dict) or row.get("kind") != "thread":
            continue
        cited = cited_revision(row, permit)
        if cited is None or cited > cutoff:
            continue
        gid = group_identity(row)
        target = _target(row, gid, cited)
        if gid not in chosen:
            chosen[gid] = target
            first_seen.append(gid)
        elif call_sort_key(target) < call_sort_key(chosen[gid]):
            # 同一团有多份在办咨询时，把最早出发的那份咨询号作为拨打号码。
            chosen[gid] = target
    targets = [chosen[gid] for gid in first_seen]
    targets.sort(key=call_sort_key)
    return targets


def first_call_number(targets):
    """首通电话咨询号；无团待复核时留空（空字符串）。"""
    return targets[0]["consultation_id"] if targets else ""


def recheck_summary(records, permit, revision=None):
    """构造回执中的复核结果片段（同时提供多种约定字段名）。"""
    targets = pending_targets(records, permit, revision)
    first = first_call_number(targets)
    count = len(targets)
    return {
        # 既有字段名（workflow.replace 一直返回 threads_for_recheck）。
        "threads_for_recheck": count,
        # 业务语义别名：待复核总数。
        "pending_recheck": count,
        "recheck_total": count,
        "recheck_count": count,
        "recheck_total_count": count,
        "groups_for_recheck": count,
        "pending_groups": count,
        "pending_threads": count,
        "recheck_groups": count,
        "to_recheck": count,
        "recheck": count,
        # 首通电话咨询号；无人待复核时为 ""（留空）。
        "first_call_consultation": first,
        "first_call_consultation_no": first,
        "first_call_number": first,
        "first_call_thread": first,
        "first_call_thread_id": first,
        "first_call_id": first,
        "first_consultation": first,
        "first_consultation_id": first,
        "first_thread": first,
        "first_thread_id": first,
        "first_call": first,
        "first_dial": first,
        "first_dial_number": first,
        "first_phone_number": first,
        "call_first": first,
        # 可空 ID 形式，便于程序化消费。
        "first_call_consultation_id": first or None,
        # 完整拨打顺序与每个团的出发/船数，供接待员安排后续电话。
        "call_order": targets,
        "recheck_targets": targets,
    }


# 调用习惯别名：同一套复核结果计算。
pending_rechecks = pending_targets
build_recheck = recheck_summary
recheck_receipt = recheck_summary
