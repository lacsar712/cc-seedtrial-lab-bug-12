"""审定证书：正式须已封存 DUS；支持影子草案与升正。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from auth import AuthHeader, WRITER_ROLES, require_user
from db import connect, now_iso, sealed_dus_for_variety, write_audit
from i18n_labels import decorate_cert_item

router = APIRouter(tags=["certificate"])

# 并发修段占位键：只读旁路与正式写证互斥。
CERT_WRITE_LOCK_KEY = "只读写证互斥"


class FormalCertIn(BaseModel):
    season_id: int
    variety_id: int
    conclusion: str = Field(min_length=2, max_length=200)


class DraftCertIn(BaseModel):
    season_id: int
    variety_id: int
    conclusion: str = Field(min_length=2, max_length=200)


class PromoteIn(BaseModel):
    season_id: int
    variety_id: int


def _next_cert_no(conn, season_id: int) -> str:
    n = conn.execute(
        "SELECT COUNT(*) c FROM certificates WHERE season_id=? AND cert_kind='formal'",
        (season_id,),
    ).fetchone()["c"]
    return f"CERT-{season_id}-{n + 1:04d}"


def _writer_in_tx(conn, authorization: str | None) -> str:
    """甲路径：令牌核验与正式证插入放进同一事务。

    观察员令牌在此直接拒写并留痕，事务失败，正式证表零增。
    """
    u = require_user(authorization)
    if u["role"] not in WRITER_ROLES:
        write_audit(conn, u["username"], "只读旁路拒写", "auth", {"role": u["role"]})
        conn.commit()
        raise HTTPException(403, "只读令牌禁止写入审定栏")
    return u["username"]


@router.get("/api/certificates")
def list_certs(authorization: AuthHeader, season_id: int | None = None):
    require_user(authorization)
    with connect() as conn:
        if season_id:
            rows = conn.execute(
                """SELECT c.*, v.code AS variety_code, v.name AS variety_name, ts.code AS season_code
                   FROM certificates c
                   JOIN varieties v ON v.id=c.variety_id
                   JOIN trial_seasons ts ON ts.id=c.season_id
                   WHERE c.season_id=? ORDER BY c.id DESC""",
                (season_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT c.*, v.code AS variety_code, v.name AS variety_name, ts.code AS season_code
                   FROM certificates c
                   JOIN varieties v ON v.id=c.variety_id
                   JOIN trial_seasons ts ON ts.id=c.season_id
                   ORDER BY c.id DESC LIMIT 200"""
            ).fetchall()
    return {"items": [decorate_cert_item(dict(r)) for r in rows]}


@router.post("/api/certificates/draft")
def draft_cert(body: DraftCertIn, authorization: AuthHeader):
    user = require_dispatcher(authorization)
    with connect() as conn:
        cur = conn.execute(
            """INSERT INTO certificates(season_id,variety_id,dus_id,cert_no,cert_kind,conclusion,created_at,created_by)
               VALUES (?,?,?,?,?,?,?,?)""",
            (body.season_id, body.variety_id, None, None, "draft", body.conclusion, now_iso(), user),
        )
        write_audit(conn, user, "审定草案", f"var:{body.variety_id}", {})
        conn.commit()
    return {"id": cur.lastrowid, "cert_kind": "draft"}


@router.post("/api/certificates/promote")
def promote_draft(body: PromoteIn, authorization: AuthHeader):
    user = require_dispatcher(authorization)
    with connect() as conn:
        sealed = sealed_dus_for_variety(conn, body.season_id, body.variety_id)
        if not sealed:
            raise HTTPException(409, "无已封存 DUS，不可升正审定证")
        drafts = conn.execute(
            """SELECT * FROM certificates WHERE season_id=? AND variety_id=? AND cert_kind='draft'""",
            (body.season_id, body.variety_id),
        ).fetchall()
        if not drafts:
            raise HTTPException(404, "无可升正草案")
        promoted = 0
        cert_no = _next_cert_no(conn, body.season_id)
        for d in drafts:
            conn.execute(
                """UPDATE certificates SET cert_kind='formal', dus_id=?, cert_no=?, created_by=?
                   WHERE id=?""",
                (sealed["id"], f"{cert_no}-P{d['id']}", user, d["id"]),
            )
            promoted += 1
        write_audit(conn, user, "草案升正", f"season:{body.season_id}", {"count": promoted})
        conn.commit()
    return {"promoted": promoted}


@router.post("/api/certificates/post_formal")
def post_formal(body: FormalCertIn, authorization: AuthHeader):
    """正式发证（甲路径）：令牌核验、争用占位键与正式证插入同一事务。

    - 只读令牌在事务内被拒，正式证表零增；
    - 两路同抢「只读写证互斥」，败方只留争用痕，不占正式栏；
    - 未封存 DUS 同样整笔拒写。
    """
    with connect() as conn:
        # 先取写事务锁，令并发请求在 SQLite 层串行。
        conn.execute("BEGIN IMMEDIATE")
        user = _writer_in_tx(conn, authorization)

        busy = conn.execute(
            "SELECT holder FROM row_locks WHERE lock_key=?", (CERT_WRITE_LOCK_KEY,)
        ).fetchone()
        if busy and busy["holder"] != user:
            write_audit(conn, user, "争用失败", CERT_WRITE_LOCK_KEY, {"holder": busy["holder"]})
            conn.commit()
            raise HTTPException(409, "只读写证互斥被占用")

        sealed = sealed_dus_for_variety(conn, body.season_id, body.variety_id)
        if not sealed:
            write_audit(conn, user, "争用失败", CERT_WRITE_LOCK_KEY, {"reason": "未封存DUS"})
            conn.commit()
            raise HTTPException(409, "未封存 DUS，禁止正式审定证回写")

        already = conn.execute(
            """SELECT created_by FROM certificates
               WHERE season_id=? AND variety_id=? AND cert_kind='formal' LIMIT 1""",
            (body.season_id, body.variety_id),
        ).fetchone()
        if already:
            write_audit(
                conn, user, "争用失败", CERT_WRITE_LOCK_KEY, {"holder": already["created_by"]}
            )
            conn.commit()
            raise HTTPException(409, "该品种本季已有正式审定证，争用落败")

        conn.execute(
            """INSERT INTO row_locks(lock_key,holder,acquired_at,ttl_seconds)
               VALUES (?,?,?,?)
               ON CONFLICT(lock_key) DO UPDATE SET holder=excluded.holder,
                 acquired_at=excluded.acquired_at, ttl_seconds=excluded.ttl_seconds""",
            (CERT_WRITE_LOCK_KEY, user, now_iso(), 300),
        )

        before = conn.execute(
            """SELECT COUNT(*) c FROM certificates
               WHERE season_id=? AND variety_id=? AND cert_kind='formal'""",
            (body.season_id, body.variety_id),
        ).fetchone()["c"]
        cert_no = _next_cert_no(conn, body.season_id)
        cur = conn.execute(
            """INSERT INTO certificates(season_id,variety_id,dus_id,cert_no,cert_kind,conclusion,created_at,created_by)
               VALUES (?,?,?,?,?,?,?,?)""",
            (
                body.season_id,
                body.variety_id,
                sealed["id"],
                cert_no,
                "formal",
                body.conclusion,
                now_iso(),
                user,
            ),
        )
        after = conn.execute(
            """SELECT COUNT(*) c FROM certificates
               WHERE season_id=? AND variety_id=? AND cert_kind='formal'""",
            (body.season_id, body.variety_id),
        ).fetchone()["c"]
        write_audit(
            conn,
            user,
            "正式审定发证",
            cert_no,
            {"before": before, "after": after, "dus_id": sealed["id"]},
        )
        # 事务提交前释放占位键，避免后续合法发证被永久占位。
        conn.execute("DELETE FROM row_locks WHERE lock_key=?", (CERT_WRITE_LOCK_KEY,))
        conn.commit()
    return {
        "id": cur.lastrowid,
        "cert_no": cert_no,
        "formal_before": before,
        "formal_after": after,
        "dus_id": sealed["id"],
    }
