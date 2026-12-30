# File: app/src/main/python/android_backend.py
# Version: v1.7
# Date: 2026-12-30
# Изменения v1.7:
#  - Добавлены get_user_profile / set_user_profile (локальный профиль в data/user_profile.json).
#  - Добавлена refresh_mobile_snapshot: скачивание data/mobile_snapshot_<tc>.json
#    (для u1) или data/cache/u<id>/mobile_snapshot_<tc>.json (для u2+).
#  - dispatch() обрабатывает новые методы (get_user_profile, set_user_profile,
#    refresh_mobile_snapshot).
#  - Сохранена логика v1.6: trigger_user_pipeline, sync_github_now, rebuild_snapshots.
from contextlib import closing
from datetime import datetime
import json
import re
import shutil
import sqlite3
import sys
from threading import RLock, Thread
import time
import traceback
import urllib.request
import urllib.error
from urllib.parse import urlparse
from pathlib import Path
from typing import Any

import app as desktop_app

_API_INSTANCE: desktop_app.DesktopAPI | None = None
_BASE_PATH: Path | None = None
_DB_LOCK = RLock()
_GITHUB_TOKEN_OVERRIDE: str | None = None
_ALLOWED_DOWNLOAD_HOST = "raw.githubusercontent.com"
_REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,38}/[A-Za-z0-9_.-]{1,100}$")
_BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]{1,100}$")
_DEFAULT_REPO = "Ayrat1986/Analyze"
_DEFAULT_BRANCH = "main"
_NO_DB_METHODS = {
    "analyze_position",
    "evaluate_trainer_step",
    "sparring_engine_move",
    "set_compact_mode",
    "set_github_token",
    "get_github_token_status",
    "trigger_user_pipeline",
    "get_user_profile",
    "set_user_profile",
    "refresh_mobile_snapshot",
}


def _log_sync(msg: str) -> None:
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    print(f"[ChessAnalytics] {line}", flush=True)
    if _BASE_PATH is not None:
        try:
            log_file = _BASE_PATH / "data" / "sync_debug.log"
            log_file.parent.mkdir(parents=True, exist_ok=True)
            with open(log_file, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass


def _ensure_src_paths() -> None:
    if _BASE_PATH is None:
        return
    for sub in ("src", "pipeline", "py_project/src"):
        p = _BASE_PATH / sub
        if p.exists() and str(p) not in sys.path:
            sys.path.insert(0, str(p))


def _get_build_ui_data() -> Any:
    _ensure_src_paths()
    import build_ui_data  # noqa: PLC0415
    return build_ui_data


def _quote_cols(cols: list[str]) -> str:
    return ", ".join(f'"{c}"' for c in cols)


def _sanitize_token(token: str) -> str:
    cleaned = (token or "").strip()
    if not cleaned or len(cleaned) > 255:
        return ""
    if not all(ch.isalnum() or ch == "_" for ch in cleaned):
        return ""
    return cleaned


def _sanitize_repo_branch(repo: str, branch: str) -> tuple[str, str]:
    r = (repo or "").strip()
    b = (branch or "").strip()
    repo_ok = (
        bool(_REPO_RE.match(r))
        and ".." not in r
        and r.count("/") == 1
    )
    if not repo_ok:
        _log_sync(f"github_repo invalid ({r!r}), fallback to {_DEFAULT_REPO}")
        r = _DEFAULT_REPO
    branch_ok = (
        bool(_BRANCH_RE.match(b))
        and ".." not in b
        and not b.startswith("/")
        and not b.endswith("/")
        and "//" not in b
    )
    if not branch_ok:
        _log_sync(f"github_branch invalid ({b!r}), fallback to {_DEFAULT_BRANCH}")
        b = _DEFAULT_BRANCH
    return r, b


def _backup_ui_snapshots_if_mismatch(db_path: Path) -> bool:
    with closing(sqlite3.connect(str(db_path))) as conn:
        info = conn.execute("PRAGMA table_info(ui_snapshots)").fetchall()
        if not info:
            return False
        cols = {str(r[1]) for r in info}
        required = {"snapshot_key", "json_payload", "updated_at"}
        has_extra_notnull = any(
            str(r[1]) not in required
            and int(r[3]) == 1
            and r[4] is None
            for r in info
        )
        if not required.issubset(cols) or has_extra_notnull:
            _log_sync(
                f"ui_snapshots schema mismatch ({sorted(cols)}), moving to _ui_snapshots_bak"
            )
            conn.execute("DROP TABLE IF EXISTS _ui_snapshots_bak")
            conn.execute("ALTER TABLE ui_snapshots RENAME TO _ui_snapshots_bak")
            conn.commit()
            return True
    return False


def _drop_ui_snapshots_backup(db_path: Path) -> None:
    try:
        with closing(sqlite3.connect(str(db_path))) as conn:
            conn.execute("DROP TABLE IF EXISTS _ui_snapshots_bak")
            conn.commit()
    except Exception as exc:
        _log_sync(f"_ui_snapshots_bak cleanup warning: {exc}")


def _restore_ui_snapshots_backup(db_path: Path) -> None:
    try:
        with closing(sqlite3.connect(str(db_path))) as conn:
            has_bak = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='_ui_snapshots_bak'"
            ).fetchone()
            if has_bak:
                conn.execute("DROP TABLE IF EXISTS ui_snapshots")
                conn.execute("ALTER TABLE _ui_snapshots_bak RENAME TO ui_snapshots")
                conn.commit()
                _log_sync("ui_snapshots restored from _ui_snapshots_bak after rebuild error")
    except Exception as exc:
        _log_sync(f"ui_snapshots restore warning: {exc}")


def _safe_warmup(engine: Any) -> None:
    try:
        if hasattr(engine, "warmup"):
            ok = engine.warmup()
            _log_sync(f"stockfish warmup: ok={ok}")
    except Exception as exc:
        _log_sync(f"stockfish warmup warning: {exc}")


def _set_github_token_override(token: str) -> None:
    global _GITHUB_TOKEN_OVERRIDE
    cleaned = _sanitize_token(token)
    if (token or "").strip() and not cleaned:
        _log_sync("set_github_token: token rejected by sanitizer (invalid chars)")
    _GITHUB_TOKEN_OVERRIDE = cleaned or None


def set_github_token(token: str) -> dict[str, Any]:
    _set_github_token_override(token or "")
    has = bool(_GITHUB_TOKEN_OVERRIDE)
    _log_sync(f"set_github_token: has_token={has}")
    return {"ok": True, "has_token": has}


def get_github_token_status() -> dict[str, Any]:
    if _GITHUB_TOKEN_OVERRIDE:
        return {"has_token": True, "source": "secure"}
    if _BASE_PATH is not None:
        cfg_path = _BASE_PATH / "data" / "config.json"
        if cfg_path.exists():
            try:
                cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
                if _sanitize_token(str(cfg.get("github_token", ""))):
                    return {"has_token": True, "source": "config"}
            except Exception:
                pass
    return {"has_token": False, "source": "none"}


def init_backend(
    files_dir: str,
    stockfish_so_path: str,
    github_token: str = "",
) -> None:
    global _API_INSTANCE, _BASE_PATH
    base = Path(files_dir)
    _BASE_PATH = base
    _ensure_src_paths()
    desktop_app.BASE_DIR = base
    desktop_app.DB_PATH = base / "data" / "chess.db"
    desktop_app.CONFIG_PATH = base / "data" / "config.json"
    _API_INSTANCE = desktop_app.DesktopAPI()
    sf_file = Path(stockfish_so_path)
    if sf_file.exists():
        _API_INSTANCE._engine._find_exe = lambda: sf_file  # type: ignore
    Thread(target=_safe_warmup, args=(_API_INSTANCE._engine,), daemon=True).start()
    _API_INSTANCE.run_pipeline_async = _run_android_pipeline  # type: ignore
    if github_token:
        _set_github_token_override(github_token)
    db_size = desktop_app.DB_PATH.stat().st_size if desktop_app.DB_PATH.exists() else -1
    _log_sync(
        "init_backend: v1.7 "
        f"base={base} db_size={db_size} "
        f"sf_exists={sf_file.exists()} "
        f"has_token={bool(_GITHUB_TOKEN_OVERRIDE)}"
    )


def _load_github_config() -> dict[str, str]:
    repo = _DEFAULT_REPO
    branch = _DEFAULT_BRANCH
    token = ""
    if _BASE_PATH is not None:
        cfg_path = _BASE_PATH / "data" / "config.json"
        if cfg_path.exists():
            try:
                cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
                repo = str(cfg.get("github_repo", repo)).strip() or repo
                branch = str(cfg.get("github_branch", branch)).strip() or branch
                token = str(cfg.get("github_token", token)).strip()
            except Exception as exc:
                _log_sync(f"config.json read warning: {exc}")
    repo, branch = _sanitize_repo_branch(repo, branch)
    if _GITHUB_TOKEN_OVERRIDE:
        token = _GITHUB_TOKEN_OVERRIDE
    else:
        token = _sanitize_token(token)
    return {"repo": repo, "branch": branch, "token": token}


def _backup_local_table(
    conn: sqlite3.Connection, table: str
) -> tuple[list[str], list[tuple[Any, ...]]]:
    exists = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
        (table,),
    ).fetchone()
    if not exists:
        return [], []
    cols = [
        str(r[1])
        for r in conn.execute(f"PRAGMA table_info({table})").fetchall()
        if r[1] != "id"
    ]
    if not cols:
        return [], []
    rows = conn.execute(f"SELECT {_quote_cols(cols)} FROM {table}").fetchall()
    return cols, rows


def _restore_trainer_progress(
    conn: sqlite3.Connection, cols: list[str], rows: list[tuple[Any, ...]]
) -> None:
    if not cols or not rows:
        return
    new_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(trainer_progress)").fetchall()}
    common_pairs = [(i, c) for i, c in enumerate(cols) if c in new_cols]
    if not common_pairs:
        return
    common_cols = [c for _, c in common_pairs]
    c_idx = {c: pos for pos, c in enumerate(common_cols)}

    def row_key(vals: tuple[Any, ...]) -> tuple[str, str, str]:
        th = vals[c_idx["task_hash"]] if "task_hash" in c_idx else None
        fen = vals[c_idx["fen"]] if "fen" in c_idx else ""
        mode = vals[c_idx["mode"]] if "mode" in c_idx else ""
        if th:
            return ("h", str(th), str(mode or ""))
        return ("f", str(fen or ""), str(mode or ""))

    def row_freshness(vals: tuple[Any, ...]) -> tuple[int, int]:
        ls = vals[c_idx["last_seen"]] if "last_seen" in c_idx else None
        ca = vals[c_idx["created_at"]] if "created_at" in c_idx else None
        att = vals[c_idx["attempts"]] if "attempts" in c_idx else None
        return (int(ls or ca or 0), int(att or 0))

    best_by_key: dict[tuple[str, str, str], tuple[Any, ...]] = {}
    for raw_r in rows:
        vals = tuple(raw_r[i] for i, _ in common_pairs)
        k = row_key(vals)
        if k not in best_by_key or row_freshness(vals) > row_freshness(best_by_key[k]):
            best_by_key[k] = vals

    existing_rows = conn.execute(
        f"SELECT id, {_quote_cols(common_cols)} FROM trainer_progress"
    ).fetchall()
    existing_map: dict[tuple[str, str, str], tuple[int, tuple[Any, ...]]] = {}
    for er in existing_rows:
        eid = int(er[0])
        evals = tuple(er[1:])
        k = row_key(evals)
        if k not in existing_map or row_freshness(evals) > row_freshness(existing_map[k][1]):
            existing_map[k] = (eid, evals)

    placeholders = ", ".join("?" for _ in common_cols)
    set_clause = ", ".join(f'"{c}" = ?' for c in common_cols)
    to_insert: list[tuple[Any, ...]] = []
    to_update: list[tuple[Any, ...]] = []
    for k, vals in best_by_key.items():
        if k not in existing_map:
            to_insert.append(vals)
        else:
            eid, evals = existing_map[k]
            if row_freshness(vals) > row_freshness(evals):
                to_update.append((*vals, eid))
    if to_insert:
        conn.executemany(
            f"INSERT INTO trainer_progress ({_quote_cols(common_cols)}) VALUES ({placeholders})",
            to_insert,
        )
    if to_update:
        conn.executemany(
            f"UPDATE trainer_progress SET {set_clause} WHERE id = ?",
            to_update,
        )


def _restore_sparring_games(
    conn: sqlite3.Connection, cols: list[str], rows: list[tuple[Any, ...]]
) -> None:
    if not cols or not rows:
        return
    new_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(sparring_games)").fetchall()}
    common_pairs = [(i, c) for i, c in enumerate(cols) if c in new_cols]
    if not common_pairs:
        return
    common_cols = [c for _, c in common_pairs]
    c_idx = {c: pos for pos, c in enumerate(common_cols)}
    key_cols = [c for c in ("played_at", "stockfish_elo", "mode", "user_color", "pgn") if c in c_idx]
    if not key_cols:
        key_cols = common_cols

    def make_key(vals: tuple[Any, ...]) -> tuple[Any, ...]:
        return tuple(vals[c_idx[c]] for c in key_cols)

    existing_keys = {
        make_key(tuple(r))
        for r in conn.execute(f"SELECT {_quote_cols(common_cols)} FROM sparring_games").fetchall()
    }
    placeholders = ", ".join("?" for _ in common_cols)
    to_insert: list[tuple[Any, ...]] = []
    for raw_r in rows:
        vals = tuple(raw_r[i] for i, _ in common_pairs)
        k = make_key(vals)
        if k not in existing_keys:
            existing_keys.add(k)
            to_insert.append(vals)
    if to_insert:
        conn.executemany(
            f"INSERT INTO sparring_games ({_quote_cols(common_cols)}) VALUES ({placeholders})",
            to_insert,
        )


def _download_url_to_file(url: str, dest: Path, token: str) -> tuple[bool, int, str]:
    try:
        from java import jarray, jbyte  # type: ignore
        from java.io import FileOutputStream  # type: ignore
        from java.net import URL  # type: ignore
        use_java = True
    except ImportError:
        use_java = False

    if use_java:
        conn = None
        inp = None
        out = None
        try:
            conn = URL(url).openConnection()
            conn.setInstanceFollowRedirects(True)
            conn.setConnectTimeout(15000)
            conn.setReadTimeout(45000)
            conn.setUseCaches(False)
            conn.setRequestProperty("User-Agent", "ChessAnalytics-Android")
            conn.setRequestProperty("Cache-Control", "no-cache, no-store, must-revalidate")
            conn.setRequestProperty("Pragma", "no-cache")
            if token:
                conn.setRequestProperty("Authorization", f"token {token}")
            status = int(conn.getResponseCode())
            if status != 200:
                return False, 0, f"GitHub вернул HTTP {status}"
            final_url = conn.getURL()
            final_host = str(final_url.getHost() or "")
            final_proto = str(final_url.getProtocol() or "")
            if final_proto != "https" or final_host != _ALLOWED_DOWNLOAD_HOST:
                return False, 0, f"Заблокирован редирект на недоверенный хост: {final_proto}://{final_host}"
            cl_raw = conn.getHeaderField("Content-Length")
            expected_len = int(cl_raw) if (cl_raw and str(cl_raw).strip().isdigit()) else -1
            inp = conn.getInputStream()
            out = FileOutputStream(str(dest))
            buf = jarray(jbyte)(65536)
            total = 0
            while True:
                n = int(inp.read(buf))
                if n < 0:
                    break
                if n == 0:
                    continue
                out.write(buf, 0, n)
                total += n
            out.flush()
            if total <= 0:
                dest.unlink(missing_ok=True)
                return False, 0, "Скачан пустой файл (0 байт)"
            if expected_len > 0 and total != expected_len:
                dest.unlink(missing_ok=True)
                return False, total, f"Неполная загрузка: {total} из {expected_len} байт"
            return True, total, "ok (java)"
        except Exception as exc:
            dest.unlink(missing_ok=True)
            _log_sync(f"download java error: {exc}\n{traceback.format_exc()}")
            return False, 0, f"Ошибка загрузки с GitHub (Java HTTP): {exc}"
        finally:
            if out is not None:
                try:
                    out.close()
                except Exception:
                    pass
            if inp is not None:
                try:
                    inp.close()
                except Exception:
                    pass
            if conn is not None:
                try:
                    conn.disconnect()
                except Exception:
                    pass

    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "ChessAnalytics-Android",
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
        },
    )
    if token:
        req.add_header("Authorization", f"token {token}")
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            if resp.status != 200:
                return False, 0, f"GitHub вернул HTTP {resp.status}"
            final = urlparse(resp.geturl())
            if final.scheme != "https" or final.hostname != _ALLOWED_DOWNLOAD_HOST:
                return False, 0, f"Заблокирован редирект на недоверенный хост: {final.scheme}://{final.hostname}"
            with open(dest, "wb") as f:
                shutil.copyfileobj(resp, f)
            total = dest.stat().st_size if dest.exists() else 0
            if total <= 0:
                dest.unlink(missing_ok=True)
                return False, 0, "Скачан пустой файл (0 байт)"
            return True, total, "ok (urllib)"
    except Exception as exc:
        dest.unlink(missing_ok=True)
        _log_sync(f"download urllib error: {exc}\n{traceback.format_exc()}")
        return False, 0, f"Ошибка загрузки с GitHub (urllib): {exc}"


def _rebuild_snapshots_locked(db_path: Path) -> tuple[bool, float, str]:
    try:
        build_ui_data = _get_build_ui_data()
    except Exception as exc:
        _log_sync(f"build_ui_data import ERROR: {exc}\n{traceback.format_exc()}")
        return False, 0.0, f"Модуль build_ui_data недоступен: {exc}"
    t0 = time.monotonic()
    had_bak = False
    try:
        had_bak = _backup_ui_snapshots_if_mismatch(db_path)
        build_ui_data.build_and_export(db_path)
        if had_bak:
            _drop_ui_snapshots_backup(db_path)
        return True, time.monotonic() - t0, "ok"
    except Exception as exc:
        if had_bak:
            _restore_ui_snapshots_backup(db_path)
        _log_sync(f"build_ui_data ERROR: {exc}\n{traceback.format_exc()}")
        return False, time.monotonic() - t0, str(exc)


def rebuild_snapshots() -> dict[str, Any]:
    if _API_INSTANCE is None:
        return {"ok": False, "log": "Backend не инициализирован"}
    db_path = desktop_app.DB_PATH
    if not db_path.exists():
        return {"ok": False, "log": "Файл data/chess.db не найден"}
    _log_sync("rebuild_snapshots: start")
    with _DB_LOCK:
        ok, dt, err = _rebuild_snapshots_locked(db_path)
    if ok:
        _log_sync(f"rebuild_snapshots: ok ({dt:.1f}s)")
        return {"ok": True, "log": f"Витрины ui_snapshots и колода пересчитаны ({dt:.1f} с)"}
    return {"ok": False, "log": f"Ошибка пересчёта витрин: {err}"}


def _sync_db_from_github() -> tuple[bool, bool, str]:
    assert _API_INSTANCE is not None and _BASE_PATH is not None
    t_start = time.monotonic()
    cfg = _load_github_config()
    cache_bust = int(time.time())
    url = (
        f"https://raw.githubusercontent.com/{cfg['repo']}/{cfg['branch']}/data/chess.db"
        f"?t={cache_bust}"
    )
    db_path = desktop_app.DB_PATH
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_db = db_path.with_suffix(".db.new")
    tmp_db.unlink(missing_ok=True)
    _log_sync(
        f"sync START: repo={cfg['repo']} branch={cfg['branch']} "
        f"has_token={bool(cfg['token'])}"
    )

    prog_cols: list[str] = []
    saved_progress: list[tuple[Any, ...]] = []
    spar_cols: list[str] = []
    saved_sparring: list[tuple[Any, ...]] = []
    spar_ddl: str | None = None
    old_games_cnt = -1

    with _DB_LOCK:
        if db_path.exists():
            try:
                with closing(sqlite3.connect(str(db_path))) as old_conn:
                    _API_INSTANCE._ensure_trainer_progress_table(old_conn)
                    old_conn.commit()
                    try:
                        old_games_cnt = int(
                            old_conn.execute("SELECT COUNT(*) FROM games").fetchone()[0]
                        )
                    except Exception:
                        old_games_cnt = -1
                    prog_cols, saved_progress = _backup_local_table(old_conn, "trainer_progress")
                    ddl_row = old_conn.execute(
                        "SELECT sql FROM sqlite_master WHERE type='table' AND name='sparring_games'"
                    ).fetchone()
                    if ddl_row and ddl_row[0]:
                        spar_ddl = str(ddl_row[0])
                    spar_cols, saved_sparring = _backup_local_table(old_conn, "sparring_games")
                    try:
                        old_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                    except Exception:
                        pass
                    _log_sync(
                        f"backup ok: old_games={old_games_cnt} "
                        f"progress={len(saved_progress)} sparring={len(saved_sparring)}"
                    )
            except Exception as exc:
                _log_sync(f"backup warning: {exc}")

    dl_ok, total_bytes, dl_msg = _download_url_to_file(url, tmp_db, cfg["token"])
    if not dl_ok:
        _log_sync(f"sync FAILED at download: {dl_msg}")
        return False, False, dl_msg
    _log_sync(f"download ok: {total_bytes} bytes via {dl_msg}")

    try:
        with closing(sqlite3.connect(str(tmp_db))) as check_conn:
            qc = check_conn.execute("PRAGMA quick_check(1)").fetchone()
            if not qc or str(qc[0]).lower() != "ok":
                raise sqlite3.DatabaseError(f"quick_check={qc[0] if qc else 'empty'}")
            games_cnt = int(check_conn.execute("SELECT COUNT(*) FROM games").fetchone()[0])
            _log_sync(f"sqlite check ok: games={games_cnt}")
    except Exception as exc:
        tmp_db.unlink(missing_ok=True)
        _log_sync(f"sqlite check FAILED: {exc}\n{traceback.format_exc()}")
        return False, False, f"Скачанный файл повреждён: {exc}"

    db_updated = False
    with _DB_LOCK:
        for suffix in ("-wal", "-shm"):
            wal_file = Path(str(db_path) + suffix)
            if wal_file.exists():
                try:
                    wal_file.unlink()
                except Exception as exc:
                    _log_sync(f"wal cleanup warning ({suffix}): {exc}")
        tmp_db.replace(db_path)
        db_updated = True
        try:
            with closing(sqlite3.connect(str(db_path))) as new_conn:
                _API_INSTANCE._ensure_trainer_progress_table(new_conn)
                _restore_trainer_progress(new_conn, prog_cols, saved_progress)
                if spar_ddl:
                    spar_exists = new_conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sparring_games'"
                    ).fetchone()
                    if not spar_exists:
                        new_conn.execute(spar_ddl)
                    _restore_sparring_games(new_conn, spar_cols, saved_sparring)
                new_conn.commit()
        except Exception as exc:
            _log_sync(f"restore local tables warning: {exc}\n{traceback.format_exc()}")

        ui_ok, dt_ui, ui_err = _rebuild_snapshots_locked(db_path)
        if ui_ok:
            dt_all = time.monotonic() - t_start
            mb = total_bytes / (1024 * 1024)
            msg = (
                f"База ({games_cnt} партий, {mb:.1f} МБ) и витрины обновлены "
                f"({dt_all:.1f} с, витрины {dt_ui:.1f} с)"
            )
            _log_sync(f"sync DONE: {msg}")
            return True, db_updated, msg
        return False, db_updated, f"База обновлена ({games_cnt} партий), но ошибка витрин: {ui_err}"


def sync_github_now() -> dict[str, Any]:
    if _API_INSTANCE is None or _BASE_PATH is None:
        return {"ok": False, "db_updated": False, "log": "Backend не инициализирован"}
    with _API_INSTANCE._pipeline_lock:
        if _API_INSTANCE._pipeline_running:
            _log_sync("sync_github_now: already running")
            return {"ok": False, "db_updated": False, "log": "Обновление уже выполняется"}
        _API_INSTANCE._pipeline_running = True
    try:
        ok, db_updated, msg = _sync_db_from_github()
        return {"ok": ok, "db_updated": db_updated, "log": msg}
    except Exception as exc:
        _log_sync(f"sync_github_now UNHANDLED: {exc}\n{traceback.format_exc()}")
        return {"ok": False, "db_updated": False, "log": str(exc)}
    finally:
        with _API_INSTANCE._pipeline_lock:
            _API_INSTANCE._pipeline_running = False


def _run_android_pipeline() -> dict[str, Any]:
    _log_sync("_run_android_pipeline invoked")
    res = sync_github_now()
    return {
        "started": res["ok"],
        "db_updated": res.get("db_updated", False),
        "error": res["log"] if not res["ok"] else "",
    }


def trigger_user_pipeline(username: str, provider: str, time_class: str) -> str:
    """Запускает workflow_dispatch в Analyze для конкретного пользователя."""
    cfg = _load_github_config()
    token = cfg["token"]
    if not token:
        return json.dumps({"ok": False, "error": "Не задан GitHub token"}, ensure_ascii=False)
    if not username.strip():
        return json.dumps({"ok": False, "error": "Не указан username"}, ensure_ascii=False)

    url = f"https://api.github.com/repos/{cfg['repo']}/actions/workflows/update.yml/dispatches"
    payload = {
        "ref": cfg["branch"],
        "inputs": {
            "username": username.strip(),
            "provider": (provider or "chesscom").lower(),
            "time_class": (time_class or "bullet").lower(),
        },
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "User-Agent": "AyratChessAnalyzer/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            if resp.status in (204, 201):
                return json.dumps({"ok": True, "message": "Пересчёт запущен"}, ensure_ascii=False)
            return json.dumps({"ok": False, "error": f"HTTP {resp.status}"}, ensure_ascii=False)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "ignore")[:200]
        return json.dumps({"ok": False, "error": f"HTTP {e.code}: {body}"}, ensure_ascii=False)
    except Exception as e:
        return json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False)


# ============================================================
# МУЛЬТИЮЗЕР: ПРОФИЛЬ И ЗАГРУЗКА МОБИЛЬНОГО СНАПШОТА
# ============================================================

def _profile_file() -> Path:
    base = _BASE_PATH if _BASE_PATH is not None else Path(".")
    return base / "data" / "user_profile.json"


def _load_user_profile() -> dict:
    p = _profile_file()
    default = {"username": "", "provider": "chesscom", "time_class": "bullet"}
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {
                    "username": str(data.get("username", "") or "").strip(),
                    "provider": str(data.get("provider", "chesscom") or "chesscom").lower(),
                    "time_class": str(data.get("time_class", "bullet") or "bullet").lower(),
                }
        except Exception as exc:
            _log_sync(f"user_profile read warning: {exc}")
    return default


def get_user_profile() -> dict:
    return _load_user_profile()


def set_user_profile(username: str, provider: str = "chesscom", time_class: str = "bullet") -> dict:
    prof = {
        "username": (username or "").strip(),
        "provider": (provider or "chesscom").strip().lower(),
        "time_class": (time_class or "bullet").strip().lower(),
    }
    p = _profile_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(prof, ensure_ascii=False, indent=2), encoding="utf-8")
    _log_sync(
        f"set_user_profile: username={prof['username']!r} "
        f"provider={prof['provider']} tc={prof['time_class']}"
    )
    return {"ok": True, **prof}


def _find_user_id_local(username: str, provider: str) -> int | None:
    if _BASE_PATH is None or not username:
        return None
    db_path = _BASE_PATH / "data" / "chess.db"
    if not db_path.exists():
        return None
    try:
        with closing(sqlite3.connect(str(db_path))) as conn:
            row = conn.execute(
                "SELECT id FROM users WHERE provider=? AND username=? COLLATE NOCASE",
                ((provider or "chesscom").lower(), username.strip()),
            ).fetchone()
            return int(row[0]) if row else None
    except Exception as exc:
        _log_sync(f"_find_user_id_local warning: {exc}")
        return None


def refresh_mobile_snapshot(
    username: str,
    provider: str = "chesscom",
    time_class: str = "bullet",
) -> dict:
    """Скачивает mobile_snapshot_<tc>.json с GitHub для указанного пользователя."""
    if not username.strip():
        return {"ok": False, "error": "Не указан username"}
    uid = _find_user_id_local(username, provider)
    if not uid:
        return {
            "ok": False,
            "error": "Пользователь ещё не создан в БД. Сначала запустите пересчёт.",
        }
    tc = (time_class or "bullet").strip().lower()
    cfg = _load_github_config()
    if uid == 1:
        rel = f"data/mobile_snapshot_{tc}.json"
    else:
        rel = f"data/cache/u{uid}/mobile_snapshot_{tc}.json"
    cache_bust = int(time.time())
    url = (
        f"https://raw.githubusercontent.com/{cfg['repo']}/{cfg['branch']}/{rel}"
        f"?t={cache_bust}"
    )
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "AyratChessAnalyzer/1.0",
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
        },
    )
    if cfg["token"]:
        req.add_header("Authorization", f"token {cfg['token']}")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            if resp.status != 200:
                return {"ok": False, "error": f"HTTP {resp.status}"}
            final = urlparse(resp.geturl())
            if final.scheme != "https" or final.hostname != _ALLOWED_DOWNLOAD_HOST:
                return {
                    "ok": False,
                    "error": f"Заблокирован редирект на недоверенный хост: "
                             f"{final.scheme}://{final.hostname}",
                }
            raw = resp.read().decode("utf-8")
        snap = json.loads(raw)
        return {"ok": True, "user_id": uid, "snapshot": snap}
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {
                "ok": False,
                "error": "Снапшот ещё не готов (404). Подождите и повторите.",
            }
        return {"ok": False, "error": f"HTTP {e.code}"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _extract_profile_args(args_json: str) -> tuple[str, str, str]:
    try:
        args = json.loads(args_json) if args_json else []
        if isinstance(args, dict):
            return (
                str(args.get("username", "")),
                str(args.get("provider", "chesscom")),
                str(args.get("time_class", "bullet")),
            )
        return (
            str(args[0]) if len(args) > 0 else "",
            str(args[1]) if len(args) > 1 else "chesscom",
            str(args[2]) if len(args) > 2 else "bullet",
        )
    except Exception:
        return "", "chesscom", "bullet"


def dispatch(method: str, args_json: str) -> str:
    if _API_INSTANCE is None:
        return json.dumps({"error": "Backend not initialized"}, ensure_ascii=False)
    if method in (
        "sync_github_now",
        "rebuild_snapshots",
        "run_pipeline_async",
        "trigger_user_pipeline",
        "get_user_profile",
        "set_user_profile",
        "refresh_mobile_snapshot",
    ):
        _log_sync(f"dispatch: {method}")

    if method == "sync_github_now":
        return json.dumps(sync_github_now(), ensure_ascii=False)
    if method == "rebuild_snapshots":
        return json.dumps(rebuild_snapshots(), ensure_ascii=False)
    if method == "set_github_token":
        try:
            args = json.loads(args_json) if args_json else []
            tok = str(args[0]) if args else ""
        except Exception:
            tok = ""
        return json.dumps(set_github_token(tok), ensure_ascii=False)
    if method == "get_github_token_status":
        return json.dumps(get_github_token_status(), ensure_ascii=False)

    if method == "get_user_profile":
        return json.dumps(get_user_profile(), ensure_ascii=False)

    if method == "set_user_profile":
        username, provider, time_class = _extract_profile_args(args_json)
        return json.dumps(set_user_profile(username, provider, time_class), ensure_ascii=False)

    if method == "trigger_user_pipeline":
        username, provider, time_class = _extract_profile_args(args_json)
        return trigger_user_pipeline(username, provider, time_class)

    if method == "refresh_mobile_snapshot":
        username, provider, time_class = _extract_profile_args(args_json)
        return json.dumps(
            refresh_mobile_snapshot(username, provider, time_class),
            ensure_ascii=False,
        )

    try:
        args = json.loads(args_json) if args_json else []
        fn = getattr(_API_INSTANCE, method, None)
        if not callable(fn):
            _log_sync(f"dispatch UNKNOWN method: {method}")
            return json.dumps({"error": f"Unknown method: {method}"}, ensure_ascii=False)
        if method in _NO_DB_METHODS:
            res = fn(*args)
        else:
            with _DB_LOCK:
                res = fn(*args)
        return json.dumps(res, ensure_ascii=False)
    except Exception as exc:
        _log_sync(f"dispatch ERROR ({method}): {exc}\n{traceback.format_exc()}")
        return json.dumps({"error": str(exc)}, ensure_ascii=False)