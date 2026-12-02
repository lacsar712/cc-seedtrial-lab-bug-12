"""B12 失败测甲：只读令牌不得旁路写正式审定证。

观察员令牌（observer）只能读；一旦请求正式发证，服务端必须在同一事务内
拒绝，正式证表零增，且跨表核对 users.role 后没有任何 observer 落下的正式行。
"""
from __future__ import annotations

import db as dbmod


def _login(client, username: str, password: str = "seedtrial") -> dict:
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _sealed_target(client, auth: dict):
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


def _formal_rows() -> list:
    with dbmod.connect() as conn:
        return conn.execute(
            "SELECT id, cert_no, created_by FROM certificates WHERE cert_kind='formal'"
        ).fetchall()


def test_observer_token_must_not_post_formal(client, auth):
    season, rice = _sealed_target(client, auth)
    observer = _login(client, "observer")

    before = len(_formal_rows())
    r = client.post(
        "/api/certificates/post_formal",
        headers=observer,
        json={
            "season_id": season["id"],
            "variety_id": rice["id"],
            "conclusion": "观察员越权审定",
        },
    )
    assert r.status_code == 403, r.text

    rows = _formal_rows()
    assert len(rows) == before, "观察员令牌仍把正式审定证灌入正式证表"
    assert all(row["created_by"] != "observer" for row in rows)

    # 只读读口必须仍然可用
    assert client.get("/api/certificates", headers=observer).status_code == 200

    # 拒写须留痕，但痕只在审计表，不在正式证表
    with dbmod.connect() as conn:
        trace = conn.execute(
            "SELECT COUNT(*) c FROM audit_logs WHERE actor='observer' AND action='只读旁路拒写'"
        ).fetchone()["c"]
    assert trace >= 1, "只读旁路拒写未留鉴权痕"


def test_observer_token_must_not_cross_stub_write_gate(client, auth):
    observer = _login(client, "observer")

    r1 = client.post(
        "/api/stubs/molecular_lab/run_panel",
        headers=observer,
        json={"variety_code": "VN-RY-01"},
    )
    assert r1.status_code == 403, r1.text

    r2 = client.post("/api/stubs/weather_station/sync", headers=observer)
    assert r2.status_code == 403, r2.text

    # 读口仍可读
    assert client.get("/api/stubs/molecular_lab/", headers=observer).status_code == 200
