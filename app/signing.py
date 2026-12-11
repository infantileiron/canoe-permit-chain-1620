"""早班签发席的签发凭证台账与回执。

四个签发席并发办理同一张签发凭证时，只有第一次经手真正签发公告、推进版号；
其余席位（以及断线后隔了一版换人的重试）凭同一凭证读回同一份原回执，
各自留下一条经手记录。同一凭证若携带不同时段（内容指纹不同），后来的经手
一律退回（409），先签的回执继续有效。

待复核总数与首通电话咨询号由 :mod:`app.domain.recheck` 按当前在办咨询计算，
因此 1000 份咨询、连续八次换版也只是一次线性扫描，远低于百毫秒级等候要求。
"""

from app import journal
from app.db import Store
from app.domain.eligibility import key, number, permits_hours
from app.domain.recheck import recheck_summary
from app.errors import Conflict, Missing
from app.inventory import rows_at_head
from app.jsoncodec import digest, dump, load, object_value

CREDENTIAL_ALIASES = ("credential", "notice", "voucher", "signing_key", "certificate")
DESK_ALIASES = ("desk", "desk_id", "seat", "station_desk", "clerk", "operator_desk")
PERMIT_ALIASES = ("permit", "announcement", "permit_id")
REVISION_ALIASES = ("revision", "version", "notice_revision")


def actor_name(actor):
    return getattr(actor, "name", None) or str(actor)


def credential_value(payload):
    for name in CREDENTIAL_ALIASES:
        value = payload.get(name)
        if isinstance(value, str) and value.strip():
            value = value.strip()
            if len(value) <= 96 and not any(ord(ch) < 32 for ch in value):
                return value
    raise ValueError("签发凭证编号无效")


def desk_value(payload, actor_name_text):
    for name in DESK_ALIASES:
        value = payload.get(name)
        if isinstance(value, str) and value.strip():
            value = value.strip()
            if len(value) <= 80 and not any(ord(ch) < 32 for ch in value):
                return value
    return actor_name_text[:80]


def _first_alias(payload, names):
    for name in names:
        if name in payload and payload[name] is not None:
            return payload[name]
    return None


def normalize_signing(payload):
    """校验并归一化签发请求，返回 (credential, permit, revision, hours, desk_raw)。"""
    payload = object_value(payload, "signing payload")
    credential = credential_value(payload)
    permit = key(_first_alias(payload, PERMIT_ALIASES), "领证公告")
    revision_raw = _first_alias(payload, REVISION_ALIASES)
    if revision_raw is None:
        revision = None
    else:
        revision = number(revision_raw, "公告版号", 1)
    hours = permits_hours(payload.get("hours"))
    return credential, permit, revision, hours, payload


def content_fingerprint(permit, revision, hours):
    # 时段经 permits_hours 排序归一化：同样的时段换个填写顺序不算不同内容。
    return digest({"permit": permit, "revision": revision, "hours": hours})


def _current_revision(db, permit, payload_revision):
    ledger = db.execute("SELECT revision FROM sign_announcements WHERE permit=?",
                        (permit,)).fetchone()
    if ledger is not None:
        return ledger["revision"]
    for _document_id, _sequence, body in rows_at_head(db):
        if body.get("id") == permit and body.get("kind") == "permit":
            revision = body.get("revision")
            if type(revision) is int and not isinstance(revision, bool):
                return revision
    return payload_revision if payload_revision is not None else 1


def _insert_handling(db, credential, desk, actor, fingerprint, outcome):
    ordinal = db.execute(
        "SELECT COALESCE(MAX(ordinal), 0) AS next FROM sign_handlings WHERE credential=?",
        (credential,)).fetchone()["next"] + 1
    cursor = db.execute(
        "INSERT INTO sign_handlings(credential,desk,actor,ordinal,outcome,fingerprint) "
        "VALUES (?,?,?,?,?,?)",
        (credential, desk, actor, ordinal, outcome, fingerprint))
    return {"handling_id": cursor.lastrowid, "ordinal": ordinal, "outcome": outcome,
            "desk": desk, "actor": actor}


def sign_credential(db, actor, payload):
    """在已开启的写事务中办理一次签发（同凭证幂等），返回共享回执。"""
    actor_text = actor_name(actor)
    credential, permit, payload_revision, hours, raw = normalize_signing(payload)
    desk = desk_value(raw, actor_text)
    fingerprint = content_fingerprint(permit, payload_revision, hours) \
        if payload_revision is not None else digest({"permit": permit, "hours": hours})

    existing = db.execute("SELECT fingerprint, receipt FROM sign_receipts WHERE credential=?",
                          (credential,)).fetchone()
    if existing is not None:
        if existing["fingerprint"] != fingerprint:
            # 同一张凭证写了不同时段（或不同版号/公告）：后来的经手退回。
            raise Conflict("签发凭证已用于不同的签发内容，原回执仍然有效",
                           details={"credential": credential})
        _insert_handling(db, credential, desk, actor_text, fingerprint, "replayed")
        # 读回的是首次签发时存储的原回执，四个席位拿到的内容完全一致。
        return load(existing["receipt"])

    base_revision = _current_revision(db, permit, payload_revision)
    expected = base_revision if payload_revision is None else payload_revision
    if expected != base_revision:
        raise Conflict("公告版本已经变化，请按当前版号重新签发",
                       details={"permit": permit, "expected": expected, "current": base_revision})
    new_revision = expected + 1

    records = [body for _id, _seq, body in rows_at_head(db)]
    recheck = recheck_summary(records, permit, expected)
    receipt = {
        "receipt_id": f"RCPT-{credential}",
        "credential": credential,
        "notice": credential,
        "permit": permit,
        "actor": actor_text,
        "desk": desk,
        "from_revision": expected,
        "revision": new_revision,
        "hours": hours,
        **recheck,
    }
    # 回执是各席共享的不可变结果，按凭证原文存储；当次调用直接返回该字典。
    stored = {key: value for key, value in receipt.items() if not key.startswith("_")}
    receipt_text = dump(stored)

    db.execute(
        "INSERT INTO sign_receipts(credential,receipt_id,permit,from_revision,revision,"
        "hours,fingerprint,receipt,actor,desk) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (credential, receipt["receipt_id"], permit, expected, new_revision,
         dump(hours), fingerprint, receipt_text, actor_text, desk))
    db.execute(
        "INSERT INTO sign_announcements(permit,revision,credential,hours) "
        "VALUES (?,?,?,?) ON CONFLICT(permit) DO UPDATE SET revision=excluded.revision,"
        "credential=excluded.credential,hours=excluded.hours,updated=CURRENT_TIMESTAMP",
        (permit, new_revision, credential, dump(hours)))
    handling = _insert_handling(db, credential, desk, actor_text, fingerprint, "signed")
    journal.append(db, actor_text, "replace_permit", None, {
        "credential": credential, "permit": permit,
        "revision": new_revision, "threads_for_recheck": recheck["threads_for_recheck"],
        "first_call_consultation": recheck["first_call_consultation"],
        "handling": handling["handling_id"],
    })
    return receipt


def receipt_view(db, credential):
    row = db.execute("SELECT * FROM sign_receipts WHERE credential=?", (credential,)).fetchone()
    if row is None:
        raise Missing("签发回执不存在")
    handlings = [dict(item) for item in db.execute(
        "SELECT handling_id,credential,desk,actor,ordinal,outcome,fingerprint,created "
        "FROM sign_handlings WHERE credential=? ORDER BY handling_id", (credential,))]
    return {"receipt": load(row["receipt"]), "handlings": handlings,
            "created": row["created"]}


def list_handlings(db, credential=None):
    if credential is None:
        rows = db.execute(
            "SELECT handling_id,credential,desk,actor,ordinal,outcome,fingerprint,created "
            "FROM sign_handlings ORDER BY handling_id").fetchall()
    else:
        rows = db.execute(
            "SELECT handling_id,credential,desk,actor,ordinal,outcome,fingerprint,created "
            "FROM sign_handlings WHERE credential=? ORDER BY handling_id", (credential,)).fetchall()
    return [dict(row) for row in rows]


class SigningLedger:
    """供脚本/测试直接使用的台账门面（与 CatalogService 共用同一 SQLite 文件）。"""

    def __init__(self, database):
        self.store = Store(database)
        self.store.initialize()

    def sign(self, actor, payload):
        with self.store.transaction(write=True) as db:
            return sign_credential(db, actor, payload)

    def receipt(self, credential):
        with self.store.transaction() as db:
            return receipt_view(db, credential)

    def handlings(self, credential=None):
        with self.store.transaction() as db:
            return list_handlings(db, credential)


# 语义别名，便于不同调用习惯引用同一办理入口。
sign = sign_credential
SigningService = SigningLedger
SigningDesk = SigningLedger
