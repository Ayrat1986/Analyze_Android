# src/export_ui.py
import json
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1

WINDOW_LABELS = {
    "1d": "1 день",
    "7d": "7 дней",
    "30d": "30 дней",
    "90d": "90 дней",
    "365d": "Вся история",
}


def _connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn


def _ensure_column(conn: sqlite3.Connection, table: str, col_name: str, col_def: str) -> None:
    existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table});").fetchall()}
    if col_name not in existing:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def};")


def init_ui_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS ui_snapshots (
            snapshot_key TEXT PRIMARY KEY,
            json_payload TEXT NOT NULL,
            built_at TEXT NOT NULL,
            n_games INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS ui_trainer_deck (
            slot_index INTEGER PRIMARY KEY,
            fen TEXT UNIQUE NOT NULL,
            side TEXT NOT NULL,
            played_uci TEXT NOT NULL,
            best_uci TEXT NOT NULL,
            cp_loss INTEGER NOT NULL,
            pattern_tag TEXT,
            game_url TEXT,
            time_spent REAL
        );

        CREATE TABLE IF NOT EXISTS trainer_progress (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_hash TEXT UNIQUE NOT NULL,
            task_type TEXT NOT NULL,
            fen TEXT NOT NULL,
            status TEXT NOT NULL,
            attempts INTEGER DEFAULT 1,
            last_seen INTEGER,
            next_review INTEGER,
            created_at INTEGER NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_trainer_progress_fen ON trainer_progress(fen);
        """
    )
    # Безопасно расширяем существующую таблицу Streamlit-тренажёра без потери данных
    _ensure_column(conn, "trainer_progress", "mode", "TEXT DEFAULT 'B'")
    _ensure_column(conn, "trainer_progress", "user_uci", "TEXT")
    _ensure_column(conn, "trainer_progress", "elapsed_ms", "INTEGER")


def build_alerts(w_stats: dict[str, Any]) -> list[dict[str, str]]:
    alerts: list[dict[str, str]] = []
    n_games = int(w_stats.get("n_games", 0))
    if n_games < 10:
        alerts.append({
            "level": "info",
            "text": f"N={n_games} (<10) — выборка мала, для выводов смотри соседнее окно.",
        })

    kpi = w_stats.get("kpi", {})
    contours = w_stats.get("contours", {})
    time_blk = w_stats.get("time", {})
    mg_blk = w_stats.get("middlegame", {})

    delta = int(kpi.get("delta", 0))
    if abs(delta) > 60:
        alerts.append({
            "level": "danger",
            "text": f"Δ={delta:+d} — форма сильно оторвалась от рейтинга, высокий риск просадки.",
        })
    elif abs(delta) > 20:
        alerts.append({
            "level": "warn",
            "text": f"Δ={delta:+d} — форма ниже рейтинга, держи дисциплину темпа.",
        })

    timeout_pct = float(time_blk.get("timeout_pct", 0.0))
    timeout_cnt = int(time_blk.get("timeout_count", 0))
    if timeout_pct >= 30.0:
        alerts.append({
            "level": "danger",
            "text": f"Просрочки {timeout_pct:.1f}% ({timeout_cnt} из {n_games}) — главная утечка окна.",
        })

    sliv_pct = float(mg_blk.get("sliv_plus3_pct", 0.0))
    if sliv_pct >= 30.0:
        alerts.append({
            "level": "warn",
            "text": f"Слив перевеса +3.0: {sliv_pct:.1f}% — включай правило Бухгалтера.",
        })

    game_r = int(contours.get("game_r", 0))
    state_r = int(contours.get("state_r", 0))
    if state_r and (state_r < 2450 or (game_r - state_r) >= 90):
        alerts.append({
            "level": "warn",
            "text": f"StateR {state_r} отстаёт от GameR ({game_r}) на {game_r - state_r} п. — тильт/цейтнот.",
        })

    return alerts


def export_all(ui_data: dict[str, Any], db_path: str | Path) -> None:
    path = Path(db_path)
    if not path.exists():
        raise FileNotFoundError(f"База данных не найдена: {path}. Сначала выполни миграцию и импорт партий.")

    built_at = datetime.now().isoformat(timespec="seconds")
    windows = ui_data.get("windows", {})
    globals_blk = ui_data.get("globals", {})
    raw_deck = ui_data.get("deck", [])

    # Дедупликация по FEN до записи, чтобы slot_index шёл строго 1..N без пропусков
    dedup_deck: list[dict[str, Any]] = []
    seen_fen: set[str] = set()
    for item in raw_deck:
        fen = item["fen"]
        if fen not in seen_fen:
            seen_fen.add(fen)
            dedup_deck.append(item)
        if len(dedup_deck) == 20:
            break

    with closing(_connect(path)) as conn:
        with conn:
            init_ui_tables(conn)

            for win_key, w_stats in windows.items():
                n_games = int(w_stats.get("n_games", 0))
                base_title = WINDOW_LABELS.get(win_key, win_key)
                payload = {
                    "schema_version": SCHEMA_VERSION,
                    "built_at": built_at,
                    "window": win_key,
                    "window_label": f"{base_title} ({n_games} партий)",
                    "n_games": n_games,
                    "is_low_sample": n_games < 10,
                    "kpi": w_stats.get("kpi", {}),
                    "contours": w_stats.get("contours", {}),
                    "acpl_band": w_stats.get("acpl_band", {}),
                    "alerts": build_alerts(w_stats),
                    "middlegame": w_stats.get("middlegame", {}),
                    "psychology": w_stats.get("psychology", {}),
                    "time": w_stats.get("time", {}),
                }
                conn.execute(
                    """
                    INSERT INTO ui_snapshots (snapshot_key, json_payload, built_at, n_games)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(snapshot_key) DO UPDATE SET
                        json_payload = excluded.json_payload,
                        built_at = excluded.built_at,
                        n_games = excluded.n_games
                    """,
                    (f"window:{win_key}", json.dumps(payload, ensure_ascii=False), built_at, n_games),
                )

            for glob_key, g_data in globals_blk.items():
                payload = {
                    "schema_version": SCHEMA_VERSION,
                    "built_at": built_at,
                    "key": glob_key,
                    "data": g_data,
                }
                conn.execute(
                    """
                    INSERT INTO ui_snapshots (snapshot_key, json_payload, built_at, n_games)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(snapshot_key) DO UPDATE SET
                        json_payload = excluded.json_payload,
                        built_at = excluded.built_at,
                        n_games = excluded.n_games
                    """,
                    (f"global:{glob_key}", json.dumps(payload, ensure_ascii=False), built_at, 0),
                )

            if dedup_deck:
                conn.execute("DELETE FROM ui_trainer_deck;")
                conn.executemany(
                    """
                    INSERT INTO ui_trainer_deck
                        (slot_index, fen, side, played_uci, best_uci, cp_loss, pattern_tag, game_url, time_spent)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            idx,
                            item["fen"],
                            item["side"],
                            item["played_uci"],
                            item["best_uci"],
                            int(item.get("cp_loss", 0)),
                            item.get("pattern_tag"),
                            item.get("game_url"),
                            item.get("time_spent"),
                        )
                        for idx, item in enumerate(dedup_deck, start=1)
                    ],
                )

    print(
        f"✅ export_ui: {len(windows)} windows, {len(globals_blk)} globals, "
        f"{len(dedup_deck)} deck slots -> {path}"
    )