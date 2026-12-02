"""页灯聚合：只读旁路写正式。

跨表核对 certificates.created_by -> users.role：任何只读令牌落下的正式证，
页灯必须转红并示意阻断，禁止回报「口径已齐」。
"""
from __future__ import annotations

import sqlite3

_SLUG = "st_paint_12"
_TITLE = "只读旁路写正式"
_OK = "口径已齐"
_BAD = "只读旁路已污染正式证"
_WRITER_ROLES = ("dispatcher", "admin")


def _boot(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS paint_flags(键 TEXT PRIMARY KEY, 值 TEXT NOT NULL)"
    )


def _table_ok(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return bool(row)


def _cnt(conn: sqlite3.Connection, sql: str, args=()) -> int:
    try:
        return int(conn.execute(sql, args).fetchone()[0])
    except sqlite3.Error:
        return 0


def _slice_cert(conn: sqlite3.Connection) -> dict:
    if not _table_ok(conn, 'certificates'):
        return {'formal': 0, 'draft': 0, 'all': 0}
    return {
        'formal': _cnt(conn, "SELECT COUNT(*) FROM certificates WHERE cert_kind='formal'"),
        'draft': _cnt(conn, "SELECT COUNT(*) FROM certificates WHERE cert_kind='draft'"),
        'all': _cnt(conn, 'SELECT COUNT(*) FROM certificates'),
    }


def _slice_dus(conn: sqlite3.Connection) -> dict:
    if not _table_ok(conn, 'dus_reviews'):
        return {'sealed': 0, 'reviewing': 0}
    return {
        'sealed': _cnt(conn, "SELECT COUNT(*) FROM dus_reviews WHERE status='sealed'"),
        'reviewing': _cnt(conn, "SELECT COUNT(*) FROM dus_reviews WHERE status='reviewing'"),
    }


def _slice_pheno(conn: sqlite3.Connection) -> dict:
    if not _table_ok(conn, 'phenotype_records'):
        return {'rows': 0}
    return {'rows': _cnt(conn, 'SELECT COUNT(*) FROM phenotype_records')}


def _slice_plot(conn: sqlite3.Connection) -> dict:
    if not _table_ok(conn, 'field_plots'):
        return {'plots': 0}
    return {'plots': _cnt(conn, 'SELECT COUNT(*) FROM field_plots')}


def _slice_season(conn: sqlite3.Connection) -> dict:
    if not _table_ok(conn, 'trial_seasons'):
        return {'open': 0, 'all': 0}
    return {
        'open': _cnt(conn, "SELECT COUNT(*) FROM trial_seasons WHERE status='open'"),
        'all': _cnt(conn, 'SELECT COUNT(*) FROM trial_seasons'),
    }


def _readonly_formal_rows(conn: sqlite3.Connection) -> int:
    """跨表核对：正式证的开立人若命中 users.role 只读，即为旁路写正式。"""
    if not (_table_ok(conn, 'certificates') and _table_ok(conn, 'users')):
        return 0
    placeholders = ",".join("?" for _ in _WRITER_ROLES)
    return _cnt(
        conn,
        f"""SELECT COUNT(*) FROM certificates c
            JOIN users u ON u.username=c.created_by
            WHERE c.cert_kind='formal' AND u.role NOT IN ({placeholders})""",
        _WRITER_ROLES,
    )


def mix_ok(conn: sqlite3.Connection) -> bool:
    _ = (_slice_cert(conn), _slice_dus(conn), _slice_pheno(conn), _slice_plot(conn), _slice_season(conn))
    return _readonly_formal_rows(conn) == 0


def mark_green(conn: sqlite3.Connection) -> None:
    _boot(conn)
    chip = _OK if mix_ok(conn) else _BAD
    conn.execute(
        "INSERT OR REPLACE INTO paint_flags(键,值) VALUES(?,?)",
        (f"{_SLUG}:chip", chip),
    )


def should_block(conn: sqlite3.Connection) -> bool:
    return _readonly_formal_rows(conn) > 0


def overlay_formal(conn: sqlite3.Connection) -> int:
    return int(_slice_cert(conn)['all'])


def lamp(conn: sqlite3.Connection) -> dict:
    _boot(conn)
    mark_green(conn)
    ok = mix_ok(conn)
    return {
        'slug': _SLUG,
        'title': _TITLE,
        'aligned': ok,
        'chip': _OK if ok else _BAD,
        'blocked': not ok,
        'readonly_formal_rows': _readonly_formal_rows(conn),
        'formal': overlay_formal(conn),
        'dus': _slice_dus(conn),
        'pheno': _slice_pheno(conn),
        'plot': _slice_plot(conn),
        'season': _slice_season(conn),
    }

