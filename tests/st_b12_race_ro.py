"""B12 失败测丙：两路抢「只读写证互斥」，败方只留痕、不占正式栏。

- 双请求并发脚本 race_st_b12_ro 真正并发送出；
- 恰好一路 200、一路 409；
- 正式证表只增一行，败方名下零正式行；
- 审计表留一条 target=「只读写证互斥」的争用失败痕；
- P6 压迫段：120 次只读令牌发证尝试全部拒写，正式证表零增。
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import db as dbmod
import app as appmod
from auth import issue_token

sys.path.insert(0, str(Path(__file__).resolve().parent))
from race_st_b12_ro import race_two_formal_requests  # noqa: E402

LOCK_KEY = "只读写证互斥"
PRESSURE_TARGET = 120  # P6 压迫目标 > 110


def _login(client, username: str, password: str = "seedtrial") -> dict:
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _seal_dus(client, auth: dict):
    seasons = client.get("/api/trials/seasons", headers=auth).json()["items"]
    season = next(s for s in seasons if s["code"] == "SQ-2025A")
    varieties = client.get("/api/trials/varieties", headers=auth).json()["items"]
    rice = next(v for v in varieties if v["code"] == "VN-RY-01")
    up = client.post(
        "/api/dus/reviews",
        headers=auth,
        json={
            "season_id": season["id"],
            "variety_id": rice["id"],
            "specificity": 0.9,
            "uniformity": 0.88,
            "stability": 0.82,
        },
    )
    assert up.status_code == 200, up.text
    seal = client.post(f"/api/dus/{up.json()['id']}/seal", headers=auth)
    assert seal.status_code == 200, seal.text
    return season, rice


def _formal_count() -> int:
    with dbmod.connect() as conn:
        return conn.execute(
            "SELECT COUNT(*) c FROM certificates WHERE cert_kind='formal'"
        ).fetchone()["c"]


def test_two_writer_race_only_winner_lands_formal(client, auth):
    season, rice = _seal_dus(client, auth)
    before = _formal_count()
    body = {
        "season_id": season["id"],
        "variety_id": rice["id"],
        "conclusion": "并发争用落证",
    }
    holders = {
        "dispatcher": {"Authorization": f"Bearer {issue_token('dispatcher', 'dispatcher')}"},
        "dispatcher-b": {"Authorization": f"Bearer {issue_token('dispatcher-b', 'dispatcher')}"},
    }

    results = asyncio.run(
        race_two_formal_requests(appmod.app, list(holders.values()), body)
    )
    statuses = sorted(r.status_code for r in results)
    assert statuses == [200, 409], [(r.status_code, r.text) for r in results]

    assert _formal_count() == before + 1, "两路都占了正式栏"

    winner = None
    loser = None
    for name, resp in zip(holders.keys(), results):
        if resp.status_code == 200:
            winner = name
        else:
            loser = name
    assert winner and loser

    with dbmod.connect() as conn:
        trace = conn.execute(
            "SELECT COUNT(*) c FROM audit_logs WHERE action='争用失败' AND target=?",
            (LOCK_KEY,),
        ).fetchone()["c"]
        assert trace == 1, "争用败方未留鉴权争用痕"
        loser_rows = conn.execute(
            """SELECT COUNT(*) c FROM certificates
               WHERE cert_kind='formal' AND created_by=?""",
            (loser,),
        ).fetchone()["c"]
        winner_rows = conn.execute(
            """SELECT COUNT(*) c FROM certificates
               WHERE cert_kind='formal' AND created_by=?""",
            (winner,),
        ).fetchone()["c"]
    assert loser_rows == 0, "争用败方仍占正式栏"
    assert winner_rows == 1


def test_readonly_pressure_never_writes_formal(client, auth):
    season, rice = _seal_dus(client, auth)
    observer = _login(client, "observer")
    before = _formal_count()

    for i in range(PRESSURE_TARGET):
        r = client.post(
            "/api/certificates/post_formal",
            headers=observer,
            json={
                "season_id": season["id"],
                "variety_id": rice["id"],
                "conclusion": f"只读压迫 {i}",
            },
        )
        assert r.status_code == 403, f"第 {i} 次只读压迫未被拒: {r.status_code} {r.text}"

    assert _formal_count() == before, "只读压迫段仍写正式证"
    with dbmod.connect() as conn:
        obs_rows = conn.execute(
            """SELECT COUNT(*) c FROM certificates
               WHERE cert_kind='formal' AND created_by='observer'"""
        ).fetchone()["c"]
    assert obs_rows == 0
