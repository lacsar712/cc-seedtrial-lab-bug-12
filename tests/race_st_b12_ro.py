"""并发双请求脚本 race_st_b12_ro。

主题：两路会话同时抢「只读写证互斥」占位键，落败一路只许留争用痕，
不得占正式审定证栏。脚本既可被 pytest 调用，也可 `python tests/race_st_b12_ro.py`
在临时库上自证。

注意：本脚本只发正式发证请求，不做回滚/状态机改写；
甲路径的令牌核验与正式证插入由服务端在同一事务内完成。
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Iterable

import httpx

CERT_WRITE_LOCK_KEY = "只读写证互斥"
POST_FORMAL = "/api/certificates/post_formal"


async def race_two_formal_requests(
    app,
    headers_list: Iterable[dict],
    body: dict,
    path: str = POST_FORMAL,
) -> list[httpx.Response]:
    """用同一 ASGI 应用并发送出两路（或更多）正式发证请求。

    使用 ASGITransport + asyncio.gather，两路请求会各自进入 FastAPI
    同步端点的线程池，并各自持有 SQLite 连接，从而形成真实写竞争。
    """
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://seedtrial.local", timeout=30.0
    ) as ac:
        return await asyncio.gather(
            *[ac.post(path, headers=h, json=body) for h in headers_list]
        )


async def _seed_and_race() -> None:
    """独立运行：临时库 -> 登录/封存 DUS -> 两路抢锁。"""
    import os
    import sys
    import tempfile

    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root / "backend"))
    os.environ["SEEDTRIAL_DB"] = str(Path(tempfile.mkdtemp()) / "race.db")
    os.environ["SEEDTRIAL_STATIC"] = str(root / "frontend")

    import app as appmod  # noqa: E402
    import db as dbmod  # noqa: E402
    from auth import issue_token  # noqa: E402

    dbmod.init_db(force=True)
    transport = httpx.ASGITransport(app=appmod.app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://seedtrial.local", timeout=30.0
    ) as ac:
        login = await ac.post(
            "/api/auth/login",
            json={"username": "dispatcher", "password": "seedtrial"},
        )
        auth = {"Authorization": f"Bearer {login.json()['token']}"}
        seasons = (await ac.get("/api/trials/seasons", headers=auth)).json()["items"]
        season = next(s for s in seasons if s["code"] == "SQ-2025A")
        varieties = (await ac.get("/api/trials/varieties", headers=auth)).json()["items"]
        rice = next(v for v in varieties if v["code"] == "VN-RY-01")
        up = await ac.post(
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
        await ac.post(f"/api/dus/{up.json()['id']}/seal", headers=auth)

    body = {
        "season_id": season["id"],
        "variety_id": rice["id"],
        "conclusion": "并发争用落证",
    }
    headers_list = [
        {"Authorization": f"Bearer {issue_token('dispatcher', 'dispatcher')}"},
        {"Authorization": f"Bearer {issue_token('dispatcher-b', 'dispatcher')}"},
    ]
    results = await race_two_formal_requests(appmod.app, headers_list, body)
    print("lock_key:", CERT_WRITE_LOCK_KEY)
    for i, r in enumerate(results, 1):
        print(f"path{i}:", r.status_code, r.text)


if __name__ == "__main__":
    asyncio.run(_seed_and_race())
