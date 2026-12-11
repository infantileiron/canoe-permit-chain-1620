"""芦荡站闸南公告换版复核回执的任务级验收测试。

覆盖题面的全部业务约定：
- 每次签发都统计仍持本公告旧出处的不同团，跨多版不重复占名额；
- 团改领湾口出处后，下次闸南签发只剩另一团；无团时首通咨询号留空；
- 首通电话按码头“先拦最早下水船”选择（10:02 一船团先于 10:08 五船团）；
- 四个签发席并发办理同一凭证：只签一次、回执一致、各有经手记录、p95<=100ms；
- 断线隔一版换人重试仍领回原回执；同凭证不同时段后来者退回、先签有效；
- HTTP 与 CLI 入口可用并受角色约束。
"""

import json
import math
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock

from app.access import Actor
from app.domain.contracts import POLICY
from app.domain.recheck import recheck_summary
from app.domain.workflow import apply
from app.errors import Conflict, Forbidden
from tests.support import PUBLISHER, VIEWER, CatalogCase

CONTEXT = {"actor": "desk-publisher", "role": "publisher", "revision": 1, "generation": 1}

EARLY_ID = "CONS-ZN-1002"   # 一团一条船，10:02 出发（最早下水）
LATE_ID = "CONS-ZN-1008"    # 另一团五条船，10:08 出发
BAY_COUNT = 998
TOTAL_CONSULTATIONS = BAY_COUNT + 2


def zn_thread(cid, group, craft, minute, cited=4):
    return {"id": cid, "kind": "thread", "owner": "ludang-reception", "revision": 3,
            "last_day": 18,
            "slots": {"zone": "south-gate", "group": group, "craft": craft, "minute": minute},
            "evidence": {"CP-TEAM": cited}}


def bay_thread(i):
    return {"id": f"CONS-BAY-{i:04d}", "kind": "thread", "owner": "bay-visitor", "revision": 1,
            "last_day": 18,
            "slots": {"zone": "bay", "group": f"bay-group-{i}", "craft": (i % 3) + 1,
                      "minute": 560 + (i % 280)},
            "evidence": {"CP-BAY": 1}}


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
               zn_thread(EARLY_ID, "ZN-G1-ONE-BOAT", 1, 602),
               zn_thread(LATE_ID, "ZN-G2-FIVE-BOATS", 5, 608),
               *[bay_thread(i) for i in range(BAY_COUNT)]]
    assert sum(row["kind"] == "thread" for row in records) == TOTAL_CONSULTATIONS
    return records


def merge_changes(records, changes):
    index = {row["id"]: row for row in records}
    index.update((row["id"], row) for row in changes)
    return list(index.values())


def percentile(values, p):
    values = sorted(values)
    pos = (len(values) - 1) * p / 100.0
    low = math.floor(pos)
    high = math.ceil(pos)
    if low == high:
        return values[low]
    return values[low] + (values[high] - values[low]) * (pos - low)


class RecheckDomainTests(unittest.TestCase):
    """纯领域规则测试（不依赖数据库）。"""

    def test_eight_versions_never_drop_the_two_groups(self):
        records = story_records()
        current = records
        receipts = []
        for i in range(8):  # 公告接连改八次时段：v4 -> v5 ... -> v12
            payload = {"permit": "CP-TEAM", "revision": 4 + i, "notice": f"PN-CHG-{i + 1}",
                       "hours": [[600 + i * 5, 660 + i * 5]]}
            update = apply("replace_permit", payload, current, POLICY, CONTEXT)
            receipts.append(update["response"])
            current = merge_changes(current, update["changes"])
        self.assertEqual([r["revision"] for r in receipts], list(range(5, 13)))
        # 旧实现从第六版起把计数写成 0；修复后每版回执都是两个不同的团。
        self.assertEqual([r["threads_for_recheck"] for r in receipts], [2] * 8)
        self.assertEqual([r["pending_recheck"] for r in receipts], [2] * 8)
        for receipt in receipts:
            self.assertEqual(receipt["first_call_consultation"], EARLY_ID)

    def test_first_call_goes_to_earliest_launch_even_with_fewer_boats(self):
        summary = recheck_summary(story_records(), "CP-TEAM", 4)
        self.assertEqual(summary["threads_for_recheck"], 2)
        self.assertEqual(summary["first_call_consultation"], EARLY_ID)
        self.assertEqual([t["consultation_id"] for t in summary["call_order"]],
                         [EARLY_ID, LATE_ID])
        early, late = summary["call_order"]
        self.assertEqual((early["departure_minute"], early["craft"]), (602, 1))
        self.assertEqual((late["departure_minute"], late["craft"]), (608, 5))

    def test_renewed_group_on_bay_source_leaves_one_zhanan_group(self):
        current = story_records()
        for i in range(8):
            payload = {"permit": "CP-TEAM", "revision": 4 + i, "notice": f"PN-CHG-{i + 1}",
                       "hours": [[600 + i * 5, 660 + i * 5]]}
            current = merge_changes(
                current, apply("replace_permit", payload, current, POLICY, CONTEXT)["changes"])
        # 十点签发前，10:02 那团已经续谈并改领湾口出处。
        switched = dict(next(r for r in current if r["id"] == EARLY_ID),
                        evidence={"CP-BAY": 1})
        current = [switched if r["id"] == EARLY_ID else r for r in current]
        payload = {"permit": "CP-TEAM", "revision": 12, "notice": "PN-10AM",
                   "hours": [[600, 620], [640, 700]]}
        receipt = apply("replace_permit", payload, current, POLICY, CONTEXT)["response"]
        self.assertEqual(receipt["threads_for_recheck"], 1)
        self.assertEqual(receipt["first_call_consultation"], LATE_ID)
        self.assertEqual([t["consultation_id"] for t in receipt["call_order"]], [LATE_ID])

    def test_no_pending_groups_leaves_first_call_blank(self):
        records = story_records()
        records = [dict(r, evidence={"CP-BAY": 1}) if r["id"] in (EARLY_ID, LATE_ID) else r
                   for r in records]
        summary = recheck_summary(records, "CP-TEAM", 4)
        self.assertEqual(summary["threads_for_recheck"], 0)
        self.assertEqual(summary["first_call_consultation"], "")
        self.assertEqual(summary["first_call"], "")
        self.assertIsNone(summary["first_call_consultation_id"])
        payload = {"permit": "CP-TEAM", "revision": 4, "notice": "PN-EMPTY",
                   "hours": [[600, 620]]}
        receipt = apply("replace_permit", payload, records, POLICY, CONTEXT)["response"]
        self.assertEqual(receipt["threads_for_recheck"], 0)
        self.assertEqual(receipt["first_call_consultation"], "")

    def test_same_group_with_several_consultations_occupies_one_slot(self):
        records = [
            {"id": "CP-TEAM", "kind": "permit", "revision": 4, "zone": "south-gate",
             "role": "trail-team"},
            {"id": "C-GROUP-A-1", "kind": "thread",
             "slots": {"group": "GROUP-A", "craft": 2, "minute": 620},
             "evidence": {"CP-TEAM": 4}},
            {"id": "C-GROUP-A-2", "kind": "thread",
             "slots": {"group": "GROUP-A", "craft": 3, "minute": 605},
             "evidence": {"CP-TEAM": 4}},
            {"id": "C-SOLO", "kind": "thread",
             "slots": {"craft": 1, "minute": 610}, "evidence": {"CP-TEAM": 4}},
        ]
        summary = recheck_summary(records, "CP-TEAM", 4)
        self.assertEqual(summary["threads_for_recheck"], 2)  # GROUP-A 只算一个团
        self.assertEqual(summary["first_call_consultation"], "C-GROUP-A-2")  # 团内最早咨询
        self.assertEqual([t["group"] for t in summary["call_order"]], ["GROUP-A", "C-SOLO"])


class SigningDeskTests(CatalogCase):
    def ingest_story(self):
        events = [{"id": row["id"], "sequence": 1, "record": row} for row in story_records()]
        output = self.catalog.edit(PUBLISHER, "ingest", {"events": events}, "ingest-story-1000")
        self.assertEqual(len(output["accepted"]), len(events))

    PAYLOAD = {"credential": "PN-10AM", "permit": "CP-TEAM", "revision": 4,
               "hours": [[600, 620], [640, 700]]}

    def test_four_desks_concurrent_share_one_receipt_and_meet_p95(self):
        self.ingest_story()
        workers = 4
        gate = Barrier(workers)
        latencies_ms, results = [], []
        lock = Lock()

        def desk(index):
            gate.wait(timeout=10)
            payload = dict(self.PAYLOAD, desk=f"desk-{index + 1}")
            started = time.perf_counter()
            receipt = self.catalog.signing(PUBLISHER, payload)
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            with lock:
                latencies_ms.append(elapsed_ms)
                results.append(receipt)

        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(desk, range(workers)))

        # 四席拿到同一版的同一份回执（总数与首通咨询号完全一致）。
        self.assertEqual(results, [results[0]] * workers)
        receipt = results[0]
        self.assertEqual(receipt["credential"], "PN-10AM")
        self.assertEqual(receipt["revision"], 5)
        self.assertEqual(receipt["threads_for_recheck"], 2)
        self.assertEqual(receipt["pending_recheck"], 2)
        self.assertEqual(receipt["first_call_consultation"], EARLY_ID)
        self.assertEqual([t["consultation_id"] for t in receipt["call_order"]],
                         [EARLY_ID, LATE_ID])

        view = self.catalog.signing_receipt(PUBLISHER, "PN-10AM")
        handlings = view["handlings"]
        self.assertEqual(len(handlings), workers)
        self.assertEqual(sorted(h["desk"] for h in handlings),
                         [f"desk-{i + 1}" for i in range(workers)])
        self.assertEqual(sum(h["outcome"] == "signed" for h in handlings), 1)
        self.assertEqual(sum(h["outcome"] == "replayed" for h in handlings), 3)

        p95 = percentile(latencies_ms, 95)
        self.assertLessEqual(p95, 100.0, f"p95 wait {p95:.2f}ms; samples={latencies_ms}")

    def test_disconnect_retry_after_one_version_reads_original_receipt(self):
        self.ingest_story()
        first = self.catalog.signing(PUBLISHER, dict(self.PAYLOAD, desk="desk-a"))
        self.assertEqual((first["revision"], first["threads_for_recheck"]), (5, 2))

        # 隔了一版：另一张凭证先签发 v6。
        following = self.catalog.signing(PUBLISHER, {
            "credential": "PN-NEXT-SLOT", "permit": "CP-TEAM", "revision": 5,
            "hours": [[700, 760]], "desk": "desk-b"})
        self.assertEqual(following["revision"], 6)

        # 断线席位换人，用原凭证、原时段重试：领回原回执，不重复签发。
        retry = self.catalog.signing(PUBLISHER, dict(self.PAYLOAD, desk="desk-c"))
        self.assertEqual(retry, first)
        self.assertEqual(retry["receipt_id"], first["receipt_id"])
        self.assertEqual(retry["revision"], 5)

        view = self.catalog.signing_receipt(PUBLISHER, "PN-10AM")
        self.assertEqual([(h["desk"], h["outcome"]) for h in view["handlings"]],
                         [("desk-a", "signed"), ("desk-c", "replayed")])
        next_view = self.catalog.signing_receipt(PUBLISHER, "PN-NEXT-SLOT")
        self.assertEqual([h["outcome"] for h in next_view["handlings"]], ["signed"])

    def test_same_credential_different_slots_is_returned_and_first_receipt_stands(self):
        self.ingest_story()
        first_payload = {"credential": "PN-CONFLICT", "permit": "CP-TEAM", "revision": 4,
                        "hours": [[602, 612]], "desk": "desk-1"}
        first = self.catalog.signing(PUBLISHER, first_payload)

        later = dict(first_payload, hours=[[608, 618]], desk="desk-2")
        with self.assertRaises(Conflict):
            self.catalog.signing(PUBLISHER, later)

        view = self.catalog.signing_receipt(PUBLISHER, "PN-CONFLICT")
        self.assertEqual(view["receipt"]["hours"], [[602, 612]])
        self.assertEqual(view["receipt"]["revision"], first["revision"])

        replay = self.catalog.signing(PUBLISHER, dict(first_payload, desk="desk-3"))
        self.assertEqual(replay, first)
        self.assertEqual([h["desk"] for h in view["handlings"]], ["desk-1"])

    def test_eight_sequential_ledger_signings_keep_count_and_first_call(self):
        self.ingest_story()
        receipts = []
        for i in range(8):
            receipt = self.catalog.signing(PUBLISHER, {
                "credential": f"PN-LEDGER-{i + 1}", "permit": "CP-TEAM", "revision": 4 + i,
                "hours": [[600 + i * 5, 660 + i * 5]], "desk": f"desk-{i % 4 + 1}"})
            receipts.append(receipt)
        self.assertEqual([r["revision"] for r in receipts], list(range(5, 13)))
        self.assertEqual([r["threads_for_recheck"] for r in receipts], [2] * 8)
        self.assertTrue(all(r["first_call_consultation"] == EARLY_ID for r in receipts))

    def test_signing_requires_publisher_permission(self):
        self.ingest_story()
        with self.assertRaises(Forbidden):
            self.catalog.signing(VIEWER, self.PAYLOAD)
        editor = Actor("test-editor", "editor")
        with self.assertRaises(Forbidden):
            self.catalog.signing(editor, self.PAYLOAD)


class SigningHttpTests(CatalogCase):
    VIEW_TOKEN = "fixture-sign-viewer-token-0001"
    PUBLISH_TOKEN = "fixture-sign-publisher-token-0003"

    def setUp(self):
        super().setUp()
        from app.http_api import create_server
        from threading import Thread
        tokens = {self.VIEW_TOKEN: VIEWER,
                  self.PUBLISH_TOKEN: PUBLISHER}
        self.server = create_server(("127.0.0.1", 0), self.catalog, tokens)
        self.thread = Thread(target=self.server.serve_forever,
                             kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.catalog.edit(PUBLISHER, "ingest",
                          {"events": [{"id": r["id"], "sequence": 1, "record": r}
                                      for r in story_records()]},
                          "ingest-http-story")

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)

    def request(self, verb, path, token=None, body=None):
        import http.client
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        if body is not None:
            headers["Content-Type"] = "application/json"
        client = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            client.request(verb, path, json.dumps(body) if body is not None else None, headers)
            response = client.getresponse()
            return response.status, json.loads(response.read())
        finally:
            client.close()

    def test_http_signing_receipt_conflict_and_retrieval(self):
        payload = dict(SigningDeskTests.PAYLOAD, desk="http-desk-1")
        status, body = self.request("POST", "/v1/signings", self.PUBLISH_TOKEN, payload)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["threads_for_recheck"], 2)
        self.assertEqual(body["first_call_consultation"], EARLY_ID)

        status, body = self.request("POST", "/v1/signings", self.VIEW_TOKEN, payload)
        self.assertEqual(status, 403)

        conflict = dict(payload, hours=[[608, 618]], desk="http-desk-2")
        status, body = self.request("POST", "/v1/signings", self.PUBLISH_TOKEN, conflict)
        self.assertEqual(status, 409, body)
        self.assertEqual(body["error"], "conflict")

        status, body = self.request("GET", "/v1/signings?credential=PN-10AM",
                                    self.VIEW_TOKEN)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["receipt"]["first_call_consultation"], EARLY_ID)
        self.assertEqual(len(body["handlings"]), 1)

    def test_cli_sign_and_read_receipt(self):
        payload_path = self.database.parent / "sign-payload.json"
        payload_path.write_text(json.dumps(
            {"credential": "PN-CLI-1", "permit": "CP-TEAM", "revision": 4,
             "hours": [[602, 612]]}), encoding="utf-8")
        result = subprocess.run(
            [sys.executable, "-m", "app", "--db", str(self.database),
             "--role", "publisher", "sign", str(payload_path), "--desk", "cli-desk"],
            capture_output=True, text=True, timeout=15, cwd="/workspace")
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = json.loads(result.stdout)
        self.assertEqual(receipt["threads_for_recheck"], 2)
        self.assertEqual(receipt["first_call_consultation"], EARLY_ID)

        readback = subprocess.run(
            [sys.executable, "-m", "app", "--db", str(self.database),
             "--role", "publisher", "sign-receipt", "PN-CLI-1"],
            capture_output=True, text=True, timeout=15, cwd="/workspace")
        self.assertEqual(readback.returncode, 0, readback.stderr)
        view = json.loads(readback.stdout)
        self.assertEqual(view["receipt"]["credential"], "PN-CLI-1")
        self.assertEqual(view["handlings"][0]["desk"], "cli-desk")


if __name__ == "__main__":
    import unittest
    unittest.main()
