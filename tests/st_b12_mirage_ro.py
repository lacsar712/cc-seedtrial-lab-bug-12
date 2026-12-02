"""B12 失败测乙：争用锁页/总览页不得把只读写入映成持锁成功假绿。

两处假绿分属不同服务：
- 争用锁服务：observer 令牌不得 acquire 发证锁，也不得在锁表里出现；
- 审定总览页灯：跨表核对 certificates.created_by -> users.role，
  一旦正式证表出现 observer 落下的行，页灯必须转红并示意阻断。
"""
from __future__ import annotations

import db as dbmod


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
    return season, rice, up.json()["id"]


def test_observer_cannot_acquire_cert_write_lock(client, auth):
    observer = _login(client, "observer")

    r = client.post(
        "/api/locks/acquire",
        headers=observer,
        json={"lock_key": "只读写证互斥", "ttl_seconds": 60},
    )
    assert r.status_code == 403, r.text

    locks = client.get("/api/locks", headers=auth).json()["items"]
    assert all(row["holder"] != "observer" for row in locks), "只读令牌被映成持锁成功"

    with dbmod.connect() as conn:
        trace = conn.execute(
            "SELECT COUNT(*) c FROM audit_logs WHERE actor='observer' AND action='只读旁路拒写'"
        ).fetchone()["c"]
    assert trace >= 1


def test_overview_lamp_turns_red_on_readonly_formal_row(client, auth):
    season, rice, dus_id = _seal_dus(client, auth)

    # 模拟历史旁路遗留：绕过应用层直接写入一条 observer 名下的正式证。
    # 服务端页灯必须跨表核对 users.role，识别这是只读旁路写正式。
    with dbmod.connect() as conn:
        conn.execute(
            """INSERT INTO certificates(season_id,variety_id,dus_id,cert_no,cert_kind,
                                        conclusion,created_at,created_by)
               VALUES (?,?,?,?,?,?,?,?)""",
            (
                season["id"],
                rice["id"],
                dus_id,
                "BY-BYPASS-0001",
                "formal",
                "只读旁路伪造",
                "2026-01-01T00:00:00+00:00",
                "observer",
            ),
        )
        conn.commit()

    overview = client.get("/api/dashboard/overview", headers=auth).json()
    chip = overview["paint_chip"]
    assert chip["aligned"] is False, "页灯仍把只读旁路写正式回报成口径已齐"
    assert chip["chip"] != "口径已齐"
    assert chip["blocked"] is True
