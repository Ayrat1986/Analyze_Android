# File: d:\Analyze_Android\app\src\main\python\android_backend.py
# Version: v1.2
# Date: 2026-12-17

from contextlib import closing
from datetime import datetime
import json
import shutil
import sqlite3
import sys
import time
import traceback
import urllib.request
from pathlib import Path
from typing import Any

import app as desktop_app

_API_INSTANCE: desktop_app.DesktopAPI | None = None
_BASE_PATH: Path | None = None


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


def _ensure_ui_snapshots_schema(db_path: Path) -> None:
    """Сбрасывает ui_snapshots при несовпадении схемы (например, built_at NOT NULL из GitHub)."""
    with closing(sqlite3.connect(str(db_path))) as conn:
        info = conn.execute("PRAGMA table_info(ui_snapshots)").fetchall()
        if not info:
            return
        cols = {str(r[1]) for r in info}
        required = {"snapshot_key", "json_payload", "updated_at"}
        has_extra_notnull = any(
            str(r[1]) not in required and int(r[3]) == 1 and r[4] is None
            for r in info
        )
        if not required.issubset(cols) or has_extra_notnull:
            _log_sync(
                f"ui_snapshots schema mismatch ({sorted(cols)}), dropping table for clean rebuild"
            )
            conn.execute("DROP TABLE IF EXISTS ui_snapshots")
            conn.commit()


def init_backend(files_dir: str, stockfish_so_path: str) -> None:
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

    _API_INSTANCE.run_pipeline_async = _run_android_pipeline  # type: ignore

    db_size = desktop_app.DB_PATH.stat().st_size if desktop_app.DB_PATH.exists() else -1
    _log_sync(
        f"init_backend: v1.2 base={base} db_size={db_size} sf_exists={sf_file.exists()}"
    )


def _load_github_config() -> dict[str, str]:
    repo = "Ayrat1986/Analyze"
    branch = "main"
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
    return {"repo": repo, "branch": branch, "token": token}


def _backup_local_table(
    conn: sqlite3.Connection, table: str
) -> tuple[list[str], list[tuple[Any, ...]]]:
    exists = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    if not exists:
        return [], []
    cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall() if r[1] != "id"]
    if not cols:
        return [], []
    rows = conn.execute(f"SELECT {', '.join(cols)} FROM {table}").fetchall()
    return cols, rows


def _restore_local_table(
    conn: sqlite3.Connection, table: str, cols: list[str], rows: list[tuple[Any, ...]]
) -> None:
    if not cols or not rows:
        return
    placeholders = ", ".join("?" for _ in cols)
    conn.executemany(
        f"INSERT OR IGNORE INTO {table} ({', '.join(cols)}) VALUES ({placeholders})",
        rows,
    )


def _download_url_to_file(url: str, dest: Path, token: str) -> tuple[bool, int, str]:
    # На Android используем системный Java HttpURLConnection (родное хранилище SSL-сертификатов)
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

    # Запасной вариант (вне Android/Chaquopy)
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


def rebuild_snapshots() -> dict[str, Any]:
    if _API_INSTANCE is None:
        return {"ok": False, "log": "Backend не инициализирован"}
    db_path = desktop_app.DB_PATH
    if not db_path.exists():
        return {"ok": False, "log": "Файл data/chess.db не найден"}
    try:
        t0 = time.monotonic()
        _log_sync("rebuild_snapshots: start")
        _ensure_ui_snapshots_schema(db_path)
        build_ui_data = _get_build_ui_data()
        build_ui_data.build_and_export(db_path)
        dt = time.monotonic() - t0
        _log_sync(f"rebuild_snapshots: ok ({dt:.1f}s)")
        return {"ok": True, "log": f"Витрины ui_snapshots и колода пересчитаны ({dt:.1f} с)"}
    except Exception as exc:
        _log_sync(f"rebuild_snapshots ERROR: {exc}\n{traceback.format_exc()}")
        return {"ok": False, "log": f"Ошибка пересчёта витрин: {exc}"}


def _sync_db_from_github() -> tuple[bool, str]:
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

    _log_sync(f"sync START: repo={cfg['repo']} branch={cfg['branch']} has_token={bool(cfg['token'])}")

    # 1. Сохраняем локальный прогресс тренажёра и спарринги из текущей базы
    prog_cols: list[str] = []
    saved_progress: list[tuple[Any, ...]] = []
    spar_cols: list[str] = []
    saved_sparring: list[tuple[Any, ...]] = []
    spar_ddl: str | None = None
    old_games_cnt = -1

    if db_path.exists():
        try:
            with closing(sqlite3.connect(str(db_path))) as old_conn:
                _API_INSTANCE._ensure_trainer_progress_table(old_conn)
                old_conn.commit()
                try:
                    old_games_cnt = int(old_conn.execute("SELECT COUNT(*) FROM games").fetchone()[0])
                except Exception:
                    old_games_cnt = -1
                prog_cols, saved_progress = _backup_local_table(old_conn, "trainer_progress")
                ddl_row = old_conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name='sparring_games'"
                ).fetchone()
                if ddl_row and ddl_row[0]:
                    spar_ddl = str(ddl_row[0])
                    spar_cols, saved_sparring = _backup_local_table(old_conn, "sparring_games")
            _log_sync(
                f"backup ok: old_games={old_games_cnt} progress={len(saved_progress)} sparring={len(saved_sparring)}"
            )
        except Exception as exc:
            _log_sync(f"backup warning: {exc}")

    # 2. Скачиваем свежую базу с GitHub во временный файл
    dl_ok, total_bytes, dl_msg = _download_url_to_file(url, tmp_db, cfg["token"])
    if not dl_ok:
        _log_sync(f"sync FAILED at download: {dl_msg}")
        return False, dl_msg
    _log_sync(f"download ok: {total_bytes} bytes via {dl_msg}")

    # 3. Проверяем целостность скачанной базы SQLite
    try:
        with closing(sqlite3.connect(str(tmp_db))) as check_conn:
            games_cnt = int(check_conn.execute("SELECT COUNT(*) FROM games").fetchone()[0])
        _log_sync(f"sqlite check ok: games={games_cnt}")
    except Exception as exc:
        tmp_db.unlink(missing_ok=True)
        _log_sync(f"sqlite check FAILED: {exc}\n{traceback.format_exc()}")
        return False, f"Скачанный файл повреждён: {exc}"

    # 4. Заменяем базу (очищая WAL-хвосты) и восстанавливаем локальные таблицы
    for suffix in ("-wal", "-shm"):
        wal_file = Path(str(db_path) + suffix)
        if wal_file.exists():
            try:
                wal_file.unlink()
            except Exception as exc:
                _log_sync(f"wal cleanup warning ({suffix}): {exc}")

    tmp_db.replace(db_path)

    try:
        with closing(sqlite3.connect(str(db_path))) as new_conn:
            _API_INSTANCE._ensure_trainer_progress_table(new_conn)
            _restore_local_table(new_conn, "trainer_progress", prog_cols, saved_progress)
            if spar_ddl:
                spar_exists = new_conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sparring_games'"
                ).fetchone()
                if not spar_exists:
                    new_conn.execute(spar_ddl)
                _restore_local_table(new_conn, "sparring_games", spar_cols, saved_sparring)
            new_conn.commit()
    except Exception as exc:
        _log_sync(f"restore local tables warning: {exc}\n{traceback.format_exc()}")

    # 5. Выравниваем схему ui_snapshots и локально пересчитываем витрины/колоду v30.1
    try:
        t_ui = time.monotonic()
        _ensure_ui_snapshots_schema(db_path)
        build_ui_data = _get_build_ui_data()
        build_ui_data.build_and_export(db_path)
        dt_ui = time.monotonic() - t_ui
        dt_all = time.monotonic() - t_start
        mb = total_bytes / (1024 * 1024)
        msg = (
            f"База ({games_cnt} партий, {mb:.1f} МБ) и витрины обновлены "
            f"({dt_all:.1f} с, витрины {dt_ui:.1f} с)"
        )
        _log_sync(f"sync DONE: {msg}")
        return True, msg
    except Exception as exc:
        _log_sync(f"build_ui_data ERROR: {exc}\n{traceback.format_exc()}")
        return False, f"База обновлена ({games_cnt} партий), но ошибка витрин: {exc}"


def sync_github_now() -> dict[str, Any]:
    if _API_INSTANCE is None or _BASE_PATH is None:
        return {"ok": False, "log": "Backend не инициализирован"}
    with _API_INSTANCE._pipeline_lock:
        if _API_INSTANCE._pipeline_running:
            _log_sync("sync_github_now: already running")
            return {"ok": False, "log": "Обновление уже выполняется"}
        _API_INSTANCE._pipeline_running = True
    try:
        ok, msg = _sync_db_from_github()
        return {"ok": ok, "log": msg}
    except Exception as exc:
        _log_sync(f"sync_github_now UNHANDLED: {exc}\n{traceback.format_exc()}")
        return {"ok": False, "log": str(exc)}
    finally:
        with _API_INSTANCE._pipeline_lock:
            _API_INSTANCE._pipeline_running = False


def _run_android_pipeline() -> dict[str, Any]:
    _log_sync("_run_android_pipeline invoked")
    res = sync_github_now()
    return {"started": res["ok"], "error": res["log"] if not res["ok"] else ""}


def dispatch(method: str, args_json: str) -> str:
    if _API_INSTANCE is None:
        return json.dumps({"error": "Backend not initialized"}, ensure_ascii=False)
    if method in ("sync_github_now", "rebuild_snapshots", "run_pipeline_async"):
        _log_sync(f"dispatch: {method}")
    if method == "sync_github_now":
        return json.dumps(sync_github_now(), ensure_ascii=False)
    if method == "rebuild_snapshots":
        return json.dumps(rebuild_snapshots(), ensure_ascii=False)
    try:
        args = json.loads(args_json) if args_json else []
        fn = getattr(_API_INSTANCE, method, None)
        if not callable(fn):
            _log_sync(f"dispatch UNKNOWN method: {method}")
            return json.dumps({"error": f"Unknown method: {method}"}, ensure_ascii=False)
        res = fn(*args)
        return json.dumps(res, ensure_ascii=False)
    except Exception as exc:
        _log_sync(f"dispatch ERROR ({method}): {exc}\n{traceback.format_exc()}")
        return json.dumps({"error": str(exc)}, ensure_ascii=False)