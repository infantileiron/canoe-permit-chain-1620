"""芦荡站闸南复核回执的端到端演示。

在临时 SQLite 库中复原题面场景：1000 份在办咨询、两团持闸南第四版出处
（10:02 一船 / 10:08 五船）、公告连改八次时段，然后由四个签发席并发办理
十点那张凭证，并演示断线重试与同凭证异时段退回。运行：

    python3 -m app recheck-demo
"""

import math
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock
from pathlib import Path

from app.access import Actor
from app.errors import Conflict
from app.service import CatalogService

PUBLISHER = Actor("ludang-publisher", "publisher")
EARLY_ID = "CONS-ZN-1002"
LATE_ID = "CONS-ZN-1008"


def _thread(cid, group, craft, minute, permit="CP-TEAM", revision=4):
    zone = "south-gate" if permit == "CP-TEAM" else "bay"
    return {"id": cid, "kind": "thread", "owner": "ludang", "revision": 3, "last_day": 18,
            "slots": {"zone": zone, "group": group, "craft": craft, "minute": minute},
            "evidence": {permit: revision}}


def story_records():
    team = {"id": "CP-TEAM", "kind": "permit", "zone": "south-gate",
            "title": "闸南第四版团办出处", "tags": ["领证", "闸南"], "role": "trail-team",
            "revision": 4, "days": [5, 40], "hours": [[490, 710]], "craft": 5,
            "clause": "清水团发-4.1", "desk": "南闸联络棚", "priority": 30}
    bay = {"id": "CP-BAY", "kind": "permit", "zone": "bay", "title": "湾口公众领证渠道",
           "tags": ["领证", "湾口"], "role": "public", "revision": 1, "days": [5, 40],
           "hours": [[560, 850]], "craft": 2, "clause": "湾口接待-1.3", "desk": "芦棚站",
           "priority": 20}
    records = [team, bay,
               _thread(EARLY_ID, "zn-one-boat", 1, 602),
               _thread(LATE_ID, "zn-five-boats", 5, 608)]
    records += [_thread(f"CONS-BAY-{i:04d}", f"bay-{i}", (i % 3) + 1, 560 + i % 280,
                        "CP-BAY", 1) for i in range(998)]
    return records


def _percentile(values, p):
    values = sorted(values)
    pos = (len(values) - 1) * p / 100.0
    low, high = math.floor(pos), math.ceil(pos)
    if low == high:
        return values[low]
    return values[low] + (values[high] - values[low]) * (pos - low)


def run_demo():
    temporary = tempfile.TemporaryDirectory(prefix="ludang-recheck-")
    catalog = CatalogService(Path(temporary.name) / "recheck.sqlite3")
    records = story_records()
    catalog.edit(PUBLISHER, "ingest",
                 {"events": [{"id": row["id"], "sequence": 1, "record": row} for row in records]},
                 "demo-ingest-1000")

    history = []
    for i in range(8):  # 签第五版到第十二版（连改八次时段）
        receipt = catalog.signing(PUBLISHER, {
            "credential": f"PN-CHG-{i + 1}", "permit": "CP-TEAM", "revision": 4 + i,
            "hours": [[600 + i * 5, 660 + i * 5]], "desk": f"version-desk-{i % 4 + 1}"})
        history.append({"signed_version": receipt["revision"],
                        "pending_recheck": receipt["threads_for_recheck"],
                        "first_call_consultation": receipt["first_call_consultation"]})

    # 十点签发：四个签发席并发办理同一张凭证 PN-10AM（现行版号 12 -> 13）。
    payload = {"credential": "PN-10AM", "permit": "CP-TEAM", "revision": 12,
               "hours": [[600, 620], [640, 700]]}
    workers = 4
    gate = Barrier(workers)
    samples, receipts = [], []
    lock = Lock()

    def desk(index):
        gate.wait(timeout=10)
        started = time.perf_counter()
        receipt = catalog.signing(PUBLISHER, dict(payload, desk=f"desk-{index + 1}"))
        elapsed = (time.perf_counter() - started) * 1000.0
        with lock:
            samples.append(round(elapsed, 3))
            receipts.append(receipt)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(desk, range(workers)))
    ten_am = receipts[0]
    handlings = catalog.signing_receipt(PUBLISHER, "PN-10AM")["handlings"]

    # 断线隔一版换人重试：先签 PN-NEXT（v13 -> v14），再用原凭证重试 PN-10AM。
    catalog.signing(PUBLISHER, {"credential": "PN-NEXT", "permit": "CP-TEAM", "revision": 13,
                                "hours": [[700, 760]], "desk": "desk-next"})
    retry = catalog.signing(PUBLISHER, dict(payload, desk="desk-replacement"))

    # 同凭证异时段：后来那次退回，原回执不变。
    conflict = None
    try:
        catalog.signing(PUBLISHER, dict(payload, hours=[[608, 618]], desk="desk-conflict"))
    except Conflict as error:
        conflict = str(error)
    standing = catalog.signing_receipt(PUBLISHER, "PN-10AM")["receipt"]

    return {
        "station": "芦荡站",
        "consultations_in_hand": sum(r["kind"] == "thread" for r in records),
        "version_history": history,
        "ten_am_receipt": {
            "credential": ten_am["credential"],
            "issued_version": ten_am["revision"],
            "pending_recheck_total": ten_am["threads_for_recheck"],
            "first_call_consultation": ten_am["first_call_consultation"],
            "call_order": [{"consultation": t["consultation_id"], "group": t["group"],
                             "departure_minute": t["departure_minute"], "boats": t["craft"]}
                            for t in ten_am["call_order"]],
        },
        "four_desks": {
            "responses_identical": receipts == [receipts[0]] * workers,
            "handling_records": [{"desk": h["desk"], "outcome": h["outcome"],
                                   "ordinal": h["ordinal"]} for h in handlings],
            "wait_ms_samples": samples,
            "p95_wait_ms": round(_percentile(samples, 95), 3),
            "limit_ms": 100,
            "within_limit": _percentile(samples, 95) <= 100,
        },
        "disconnect_retry": {
            "returns_original_receipt": retry == ten_am,
            "original_receipt_id": retry["receipt_id"],
            "original_version": retry["revision"],
        },
        "credential_conflict": {"rejected_message": conflict,
                                 "first_receipt_hours": standing["hours"],
                                 "first_receipt_still_valid": standing["revision"] == 13},
    }
