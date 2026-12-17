import json
import shutil
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

import app as desktop_app

_API_INSTANCE: desktop_app.DesktopAPI | None = None
_BASE_PATH: Path | None = None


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
            except Exception:
                pass
    return {"repo": repo, "branch": branch, "token": token}


def _backup_local_table(conn: sqlite3.Connection, table: str) -> tuple[list[str], list[tuple[Any, ...]]]:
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


def rebuild_snapshots() -> dict[str, Any]:
    if _API_INSTANCE is None:
        return {"ok": False, "log": "Backend не инициализирован"}
    db_path = desktop_app.DB_PATH
    if not db_path.exists():
        return {"ok": False, "log": "Файл data/chess.db не найден"}
    try:
        build_ui_data = _get_build_ui_data()
        build_ui_data.build_and_export(db_path)
        return {"ok": True, "log": "Витрины ui_snapshots и колода пересчитаны"}
    except Exception as exc:
        return {"ok": False, "log": f"Ошибка пересчёта витрин: {exc}"}


def _sync_db_from_github() -> tuple[bool, str]:
    assert _API_INSTANCE is not None and _BASE_PATH is not None
    cfg = _load_github_config()
    cache_bust = int(time.time())
    url = (
        f"https://raw.githubusercontent.com/{cfg['repo']}/{cfg['branch']}/data/chess.db"
        f"?t={cache_bust}"
    )

    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "ChessAnalytics-Android",
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
        },
    )
    if cfg["token"]:
        req.add_header("Authorization", f"token {cfg['token']}")

    db_path = desktop_app.DB_PATH
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_db = db_path.with_suffix(".db.new")

    # 1. Сохраняем локальный прогресс тренажёра и спарринги из текущей базы
    prog_cols: list[str] = []
    saved_progress: list[tuple[Any, ...]] = []
    spar_cols: list[str] = []
    saved_sparring: list[tuple[Any, ...]] = []
    spar_ddl: str | None = None

    if db_path.exists():
        try:
            with sqlite3.connect(str(db_path)) as old_conn:
                _API_INSTANCE._ensure_trainer_progress_table(old_conn)
                prog_cols, saved_progress = _backup_local_table(old_conn, "trainer_progress")
                ddl_row = old_conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name='sparring_games'"
                ).fetchone()
                if ddl_row and ddl_row[0]:
                    spar_ddl = str(ddl_row[0])
                    spar_cols, saved_sparring = _backup_local_table(old_conn, "sparring_games")
        except Exception:
            pass

    # 2. Скачиваем свежую базу с GitHub во временный файл
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            if resp.status != 200:
                return False, f"GitHub вернул статус {resp.status}"
            with open(tmp_db, "wb") as f:
                shutil.copyfileobj(resp, f)
    except Exception as exc:
        if tmp_db.exists():
            tmp_db.unlink()
        return False, f"Ошибка загрузки с GitHub: {exc}"

    # 3. Проверяем целостность скачанной базы SQLite
    try:
        with sqlite3.connect(str(tmp_db)) as check_conn:
            games_cnt = check_conn.execute("SELECT COUNT(*) FROM games").fetchone()[0]
    except Exception as exc:
        tmp_db.unlink(missing_ok=True)
        return False, f"Скачанный файл повреждён: {exc}"

    # 4. Заменяем базу (очищая WAL-хвосты) и восстанавливаем локальные таблицы
    for suffix in ("-wal", "-shm"):
        wal_file = Path(str(db_path) + suffix)
        if wal_file.exists():
            wal_file.unlink()
    tmp_db.replace(db_path)

    with sqlite3.connect(str(db_path)) as new_conn:
        _API_INSTANCE._ensure_trainer_progress_table(new_conn)
        _restore_local_table(new_conn, "trainer_progress", prog_cols, saved_progress)
        if spar_ddl:
            new_conn.execute(spar_ddl)
            _restore_local_table(new_conn, "sparring_games", spar_cols, saved_sparring)
        new_conn.commit()

    # 5. Локально пересчитываем ui_snapshots и колоду задач v30.1
    try:
        build_ui_data = _get_build_ui_data()
        build_ui_data.build_and_export(db_path)
    except Exception as exc:
        return True, f"База обновлена ({games_cnt} партий), но ошибка витрин: {exc}"

    return True, f"База ({games_cnt} партий) и витрины обновлены с GitHub"


def sync_github_now() -> dict[str, Any]:
    if _API_INSTANCE is None or _BASE_PATH is None:
        return {"ok": False, "log": "Backend не инициализирован"}
    with _API_INSTANCE._pipeline_lock:
        if _API_INSTANCE._pipeline_running:
            return {"ok": False, "log": "Обновление уже выполняется"}
        _API_INSTANCE._pipeline_running = True
    try:
        ok, msg = _sync_db_from_github()
        return {"ok": ok, "log": msg}
    except Exception as exc:
        return {"ok": False, "log": str(exc)}
    finally:
        with _API_INSTANCE._pipeline_lock:
            _API_INSTANCE._pipeline_running = False


def _run_android_pipeline() -> dict[str, Any]:
    res = sync_github_now()
    return {"started": res["ok"], "error": res["log"] if not res["ok"] else ""}


def dispatch(method: str, args_json: str) -> str:
    if _API_INSTANCE is None:
        return json.dumps({"error": "Backend not initialized"}, ensure_ascii=False)
    if method == "sync_github_now":
        return json.dumps(sync_github_now(), ensure_ascii=False)
    if method == "rebuild_snapshots":
        return json.dumps(rebuild_snapshots(), ensure_ascii=False)
    args = json.loads(args_json) if args_json else []
    fn = getattr(_API_INSTANCE, method, None)
    if not callable(fn):
        return json.dumps({"error": f"Unknown method: {method}"}, ensure_ascii=False)
    res = fn(*args)
    return json.dumps(res, ensure_ascii=False)