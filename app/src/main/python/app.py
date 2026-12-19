# File: app/src/main/python/app.py
# Version: v30.5
# Date: 2026-12-19

import atexit
import datetime as dt
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path
from threading import Lock
from typing import Any

from sparring_engine import PersistentStockfish, SparringManager

try:
    import webview
except ImportError:
    webview = None

try:
    import chess
except ImportError:
    chess = None


def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def get_bundle_dir() -> Path:
    meipass = getattr(sys, "_MEIPASS", None)
    return Path(meipass) if meipass else get_base_dir()


BASE_DIR = get_base_dir()
BUNDLE_DIR = get_bundle_dir()
DB_PATH = BASE_DIR / "data" / "chess.db"
CONFIG_PATH = BASE_DIR / "data" / "config.json"
UI_PATH = BUNDLE_DIR / "ui" / "index.html"
DEFAULT_USERNAME = "ayrat_1986"
_SQLITE_IN_CHUNK = 900

WINDOW_DAYS_MAP: dict[str, int | None] = {
    "1d": 1,
    "2d": 2,
    "7d": 7,
    "30d": 30,
    "90d": 90,
    "365d": 365,
}


def _format_reason_label(raw_reason: str) -> str:
    low = raw_reason.strip().lower()
    if not low:
        return ""
    if "timevsinsufficient" in low or "insufficient" in low:
        return "⏱½ Нехватка материала"
    if "timeout" in low or "просроч" in low or "time" in low:
        return "⏱ Флаг"
    if "checkmate" in low or "мат" in low:
        return "# Мат"
    if "resign" in low or "сдач" in low:
        return "🏳 Сдача"
    if "stalemate" in low or "пат" in low:
        return "½ Пат"
    if "repetition" in low or "повтор" in low:
        return "½ Повтор"
    if "agreed" in low or "draw" in low or "нич" in low:
        return "½ Ничья"
    if "abandon" in low:
        return "🚪 Обрыв"
    return raw_reason


def _normalize_mode(mode: str | None) -> str:
    val = str(mode or "B").strip().upper()
    return "A" if val.startswith("A") else "B"


class DesktopAPI:
    def __init__(self) -> None:
        self._pipeline_lock = Lock()
        self._pipeline_running = False
        self._db_init_lock = Lock()
        self._wal_db_id: tuple[str, int] | None = None
        self._tp_db_id: tuple[str, int] | None = None
        self._engine = PersistentStockfish(lambda: BASE_DIR)
        self._sparring = SparringManager(self._engine, lambda: DB_PATH)
        atexit.register(self._engine.close)

    def _get_my_username(self) -> str:
        env_name = os.environ.get("CHESS_ANALYTICS_USERNAME", "").strip()
        if env_name:
            return env_name
        try:
            if CONFIG_PATH.is_file():
                data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    for key in ("username", "player_username", "lichess_username", "chess_username"):
                        val = str(data.get(key) or "").strip()
                        if val:
                            return val
        except Exception:
            pass
        return DEFAULT_USERNAME

    def get_app_config(self) -> dict[str, Any]:
        return {"username": self._get_my_username()}

    def _db_identity(self) -> tuple[str, int]:
        st = DB_PATH.stat()
        return (str(DB_PATH), int(getattr(st, "st_ino", 0)))

    def _connect(self, init_wal: bool = False) -> sqlite3.Connection:
        if not DB_PATH.exists():
            raise FileNotFoundError(f"База не найдена: {DB_PATH}")
        conn = sqlite3.connect(str(DB_PATH), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=15000;")
        db_id = self._db_identity()
        if init_wal or self._wal_db_id != db_id:
            with self._db_init_lock:
                if init_wal or self._wal_db_id != db_id:
                    conn.execute("PRAGMA journal_mode=WAL;")
                    self._wal_db_id = db_id
        return conn

    def _table_cols(self, conn: sqlite3.Connection, table: str) -> list[str]:
        return [r[1] for r in conn.execute(f"PRAGMA table_info({table});").fetchall()]

    def _table_exists(self, conn: sqlite3.Connection, table: str) -> bool:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1",
            (table,),
        ).fetchone()
        return bool(row)

    def _ensure_trainer_progress_table(self, conn: sqlite3.Connection) -> set[str]:
        db_id = self._db_identity()
        if self._tp_db_id == db_id and self._table_exists(conn, "trainer_progress"):
            return set(self._table_cols(conn, "trainer_progress"))

        with self._db_init_lock:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS trainer_progress (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_hash TEXT,
                    task_type TEXT DEFAULT 'blunder_deck',
                    fen TEXT NOT NULL,
                    status TEXT NOT NULL,
                    mode TEXT DEFAULT 'B',
                    user_uci TEXT,
                    elapsed_ms INTEGER,
                    attempts INTEGER DEFAULT 1,
                    last_seen INTEGER,
                    next_review INTEGER,
                    created_at INTEGER
                )
                """
            )
            existing = {r[1] for r in conn.execute("PRAGMA table_info(trainer_progress);").fetchall()}
            needed_cols = {
                "task_hash": "TEXT",
                "task_type": "TEXT DEFAULT 'blunder_deck'",
                "fen": "TEXT",
                "status": "TEXT",
                "mode": "TEXT DEFAULT 'B'",
                "user_uci": "TEXT",
                "elapsed_ms": "INTEGER",
                "attempts": "INTEGER DEFAULT 1",
                "last_seen": "INTEGER",
                "next_review": "INTEGER",
                "created_at": "INTEGER",
            }
            for col, col_def in needed_cols.items():
                if col not in existing:
                    conn.execute(f"ALTER TABLE trainer_progress ADD COLUMN {col} {col_def}")
                    existing.add(col)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tp_fen ON trainer_progress(fen)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tp_hash ON trainer_progress(task_hash)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tp_fen_mode ON trainer_progress(fen, mode)")
            self._tp_db_id = db_id
            return existing

    def _find_col(
        self,
        cols: list[str],
        exact_candidates: list[str],
        substr_candidates: list[str] | None = None,
    ) -> str | None:
        lower_map = {c.lower(): c for c in cols}
        for cand in exact_candidates:
            if cand.lower() in lower_map:
                return lower_map[cand.lower()]
        if substr_candidates:
            for sub in substr_candidates:
                for c in cols:
                    if sub.lower() in c.lower():
                        return c
        return None

    def _resolve_blunder_cols(self, cols: list[str]) -> dict[str, str | None]:
        return {
            "fen": self._find_col(cols, ["fen_before", "fen", "before_fen", "pos_fen"], ["fen"]),
            "played": self._find_col(
                cols,
                ["move_uci", "played_uci", "played_move", "user_move", "actual_move", "played", "move"],
                ["play", "user_move", "actual"],
            ),
            "best": self._find_col(
                cols,
                ["best_move_uci", "best_uci", "best_move", "engine_move", "best"],
                ["best", "engine"],
            ),
            "cp_loss": self._find_col(cols, ["loss_cp", "cp_loss", "eval_loss", "loss"], ["loss", "diff"]),
            "ply": self._find_col(cols, ["move_num", "ply", "half_move", "move_number"], ["ply", "move_num"]),
            "tag": self._find_col(cols, ["pattern_tag", "tag", "pattern", "category"], ["pattern", "tag"]),
            "url": self._find_col(cols, ["game_url", "url", "game_id"], ["url", "game_id"]),
            "clock": self._find_col(cols, ["clock", "clock_after", "time_left"], ["clock", "time_left"]),
        }

    def _resolve_game_cols(self, cols: list[str]) -> dict[str, str | None]:
        return {
            "url": self._find_col(cols, ["url", "game_url", "link", "id"], ["url"]),
            "opponent": self._find_col(
                cols, ["opp_username", "opponent", "opp_name", "opponent_name"], ["opp_name", "opponent"]
            ),
            "white": self._find_col(cols, ["white", "white_username"]),
            "black": self._find_col(cols, ["black", "black_username"]),
            "my_rating": self._find_col(cols, ["my_rating", "rating"]),
            "opp_rating": self._find_col(cols, ["opp_rating", "opponent_rating"], ["opp_rating"]),
            "white_rating": self._find_col(cols, ["white_rating", "white_elo"]),
            "black_rating": self._find_col(cols, ["black_rating", "black_elo"]),
            "my_color": self._find_col(cols, ["my_color", "side", "color"], ["color", "side"]),
            "won": self._find_col(cols, ["won"]),
            "draw": self._find_col(cols, ["draw"]),
            "my_score": self._find_col(cols, ["my_score", "score", "points", "result"], ["score", "result"]),
            "acpl": self._find_col(cols, ["acpl", "my_acpl", "avg_cpl"], ["acpl", "cpl"]),
            "eco": self._find_col(cols, ["eco", "opening_eco"], ["eco"]),
            "opening": self._find_col(cols, ["opening", "opening_name"], ["opening"]),
            "opening_line": self._find_col(cols, ["opening_line"]),
            "termination": self._find_col(cols, ["reason", "termination", "end_reason", "flag_result"], ["terminat", "reason"]),
            "ts": self._find_col(cols, ["end_time", "played_at", "timestamp", "created_at"], ["time", "date"]),
            "pgn": self._find_col(cols, ["pgn"]),
            "clocks": self._find_col(cols, ["clocks"]),
            "eval_history": self._find_col(cols, ["eval_history"]),
            "is_cheater": self._find_col(cols, ["is_cheater"]),
        }

    def _games_select_clause(self, g_cols: dict[str, str | None], include_full: bool = False) -> str:
        exclude_light = {"pgn", "clocks", "eval_history"}
        chosen: list[str] = []
        seen: set[str] = set()
        for key, col in g_cols.items():
            if not col or col in seen:
                continue
            if not include_full and key in exclude_light:
                continue
            seen.add(col)
            chosen.append(col)
        return ", ".join(chosen) if chosen else "*"

    def _detect_numeric_ts_scale(self, conn: sqlite3.Connection, ts_col: str | None) -> int | None:
        """Возвращает 1 (секунды), 1000 (миллисекунды) или None (если текст/смешанный формат)."""
        if not ts_col:
            return None
        row = conn.execute(
            f"SELECT typeof({ts_col}) AS t, MAX({ts_col}) AS mx FROM games WHERE {ts_col} IS NOT NULL"
        ).fetchone()
        if not row or row["t"] not in ("integer", "real") or row["mx"] is None:
            return None
        non_num = conn.execute(
            f"SELECT 1 FROM games WHERE {ts_col} IS NOT NULL AND typeof({ts_col}) NOT IN ('integer', 'real') LIMIT 1"
        ).fetchone()
        if non_num:
            return None
        return 1000 if float(row["mx"]) > 10_000_000_000 else 1

    def _parse_ts(self, raw_ts: Any) -> int | None:
        if raw_ts is None:
            return None
        if isinstance(raw_ts, (int, float)):
            val = int(raw_ts)
            return val // 1000 if val > 10_000_000_000 else val
        s = str(raw_ts).strip()
        if s.isdigit():
            val = int(s)
            return val // 1000 if val > 10_000_000_000 else val
        try:
            return int(dt.datetime.fromisoformat(s.replace("Z", "+00:00").replace(".", "-")).timestamp())
        except Exception:
            return None

    def _format_ts(self, ts: int | None) -> str:
        if not ts:
            return "—"
        try:
            return dt.datetime.fromtimestamp(ts).strftime("%d.%m %H:%M")
        except Exception:
            return "—"

    def _fen_board_key(self, fen: str) -> str:
        parts = str(fen or "").strip().split()
        return " ".join(parts[:4]) if len(parts) >= 4 else str(fen or "").strip()

    def _to_uci(self, fen: str, move_str: str | None) -> str:
        if not move_str:
            return ""
        mv = str(move_str).strip()
        if re.fullmatch(r"[a-h][1-8][a-h][1-8][qrbnQRBN]?", mv):
            return mv.lower()
        if chess is not None and fen:
            try:
                return chess.Board(fen).parse_san(mv).uci()
            except Exception:
                pass
        return mv

    def _to_san(self, fen: str, uci_str: str | None) -> str:
        if not uci_str:
            return ""
        if chess is not None and fen:
            try:
                board = chess.Board(fen)
                mv = chess.Move.from_uci(uci_str)
                if mv in board.legal_moves:
                    return board.san(mv)
            except Exception:
                pass
        return uci_str

    def _format_pv(self, fen: str, pv_ucis: list[str], max_plies: int = 8) -> str:
        if not pv_ucis:
            return ""
        moves = pv_ucis[:max_plies]
        if chess is None:
            return " ".join(moves)
        try:
            board = chess.Board(fen)
            parts: list[str] = []
            for idx, uci in enumerate(moves):
                mv = chess.Move.from_uci(uci)
                if mv not in board.legal_moves:
                    break
                san = board.san(mv)
                if board.turn == chess.WHITE:
                    parts.append(f"{board.fullmove_number}. {san}")
                elif idx == 0:
                    parts.append(f"{board.fullmove_number}... {san}")
                else:
                    parts.append(san)
                board.push(mv)
            return " ".join(parts)
        except Exception:
            return " ".join(moves)

    def _normalize_blunder_row(self, row: dict[str, Any], b_cols: dict[str, str | None]) -> dict[str, Any]:
        fen = str(row.get(b_cols["fen"]) or "").strip() if b_cols["fen"] else ""
        raw_played = str(row.get(b_cols["played"]) or "").strip() if b_cols["played"] else ""
        raw_best = str(row.get(b_cols["best"]) or "").strip() if b_cols["best"] else ""
        played_uci = self._to_uci(fen, raw_played)
        best_uci = self._to_uci(fen, raw_best)
        cp_val = row.get(b_cols["cp_loss"]) if b_cols["cp_loss"] else 150
        parts = fen.split()
        side = parts[1] if len(parts) >= 2 else "w"
        return {
            "fen": fen,
            "fen_key": self._fen_board_key(fen),
            "side": side,
            "played_uci": played_uci,
            "best_uci": best_uci,
            "played_label": self._to_san(fen, played_uci) or raw_played or "?",
            "best_label": self._to_san(fen, best_uci) or raw_best or "?",
            "cp_loss": int(float(cp_val)) if cp_val is not None else 150,
            "ply": row.get(b_cols["ply"]) if b_cols["ply"] else row.get("move_num", "?"),
            "pattern_tag": str(row.get(b_cols["tag"]) or "blunder") if b_cols["tag"] else "blunder",
            "game_url": row.get(b_cols["url"]) if b_cols["url"] else "",
        }

    def _normalize_game_row(
        self,
        row: dict[str, Any],
        g_cols: dict[str, str | None],
        include_full: bool = False,
        my_username_low: str | None = None,
    ) -> dict[str, Any]:
        me = my_username_low if my_username_low is not None else self._get_my_username().strip().lower()
        opp = str(row.get(g_cols["opponent"]) or "").strip() if g_cols["opponent"] else ""
        opp_rating = row.get(g_cols["opp_rating"]) if g_cols["opp_rating"] else None
        my_rating = row.get(g_cols["my_rating"]) if g_cols["my_rating"] else None
        my_color = str(row.get(g_cols["my_color"]) or "").lower() if g_cols["my_color"] else ""

        w_name = str(row.get(g_cols["white"]) or "").strip() if g_cols["white"] else ""
        b_name = str(row.get(g_cols["black"]) or "").strip() if g_cols["black"] else ""
        if w_name or b_name:
            if w_name.lower() == me:
                opp = opp or b_name
                my_color = my_color or "white"
                if opp_rating is None and g_cols["black_rating"]:
                    opp_rating = row.get(g_cols["black_rating"])
            else:
                opp = opp or w_name
                my_color = my_color or "black"
                if opp_rating is None and g_cols["white_rating"]:
                    opp_rating = row.get(g_cols["white_rating"])

        score_str, score_num = "—", None
        if g_cols["won"] and row.get(g_cols["won"]) is not None:
            won_v = int(row.get(g_cols["won"]) or 0)
            draw_v = int(row.get(g_cols["draw"]) or 0) if g_cols["draw"] else 0
            if won_v == 1:
                score_str, score_num = "1", 1.0
            elif draw_v == 1:
                score_str, score_num = "½", 0.5
            else:
                score_str, score_num = "0", 0.0
        elif g_cols["my_score"] and row.get(g_cols["my_score"]) is not None:
            s_low = str(row.get(g_cols["my_score"])).strip().lower()
            if s_low in ("1", "1.0", "win", "won"):
                score_str, score_num = "1", 1.0
            elif s_low in ("0.5", "½", "draw", "1/2-1/2"):
                score_str, score_num = "½", 0.5
            elif s_low in ("0", "0.0", "loss", "lost"):
                score_str, score_num = "0", 0.0

        raw_acpl = row.get(g_cols["acpl"]) if g_cols["acpl"] else None
        acpl_num = round(float(raw_acpl), 1) if raw_acpl is not None else None
        ts_num = self._parse_ts(row.get(g_cols["ts"])) if g_cols["ts"] else None
        raw_term = str(row.get(g_cols["termination"]) or "") if g_cols["termination"] else ""

        res: dict[str, Any] = {
            "url": row.get(g_cols["url"]) if g_cols["url"] else "",
            "white": w_name,
            "black": b_name,
            "opponent": opp or "Соперник",
            "my_rating": my_rating or "—",
            "opp_rating": opp_rating or "—",
            "my_color": "white" if my_color.startswith("w") else ("black" if my_color.startswith("b") else "white"),
            "my_score": score_str,
            "score_num": score_num,
            "acpl": acpl_num if acpl_num is not None else "—",
            "acpl_num": acpl_num,
            "eco": str(row.get(g_cols["eco"]) or "") if g_cols["eco"] else "",
            "opening": str(row.get(g_cols["opening"]) or "") if g_cols["opening"] else "",
            "opening_line": str(row.get(g_cols["opening_line"]) or "") if g_cols["opening_line"] else "",
            "termination": raw_term,
            "reason_label": _format_reason_label(raw_term),
            "ts": ts_num,
            "date_str": self._format_ts(ts_num),
        }
        if include_full:
            res["pgn"] = str(row.get(g_cols["pgn"]) or "") if g_cols["pgn"] else ""
            res["clocks"] = row.get(g_cols["clocks"]) if g_cols["clocks"] else "[]"
            res["eval_history"] = row.get(g_cols["eval_history"]) if g_cols["eval_history"] else "[]"
        return res

    def _load_progress_maps(self, conn: sqlite3.Connection) -> dict[str, dict[str, dict[str, Any]]]:
        """Читает прогресс раздельно по режимам A и B без DDL на горячем пути чтения."""
        prog: dict[str, dict[str, dict[str, Any]]] = {"A": {}, "B": {}}
        if not self._table_exists(conn, "trainer_progress"):
            return prog
        cols = set(self._table_cols(conn, "trainer_progress"))
        if not {"fen", "status"}.issubset(cols):
            return prog
        mode_expr = "COALESCE(mode, 'B')" if "mode" in cols else "'B'"
        attempts_expr = "COALESCE(attempts, 1)" if "attempts" in cols else "1"
        order_expr = (
            "COALESCE(last_seen, created_at, 0) ASC, id ASC"
            if {"last_seen", "created_at", "id"}.issubset(cols)
            else "rowid ASC"
        )
        rows = conn.execute(
            f"SELECT fen, {mode_expr} AS mode, status, {attempts_expr} AS attempts "
            f"FROM trainer_progress ORDER BY {order_expr}"
        ).fetchall()
        for r in rows:
            fen = str(r["fen"] or "").strip()
            if not fen:
                continue
            m = _normalize_mode(r["mode"])
            item = {"status": r["status"], "attempts": r["attempts"] or 1}
            prog[m][fen] = item
            prog[m][self._fen_board_key(fen)] = item
        return prog

    def _apply_task_progress(
        self,
        item: dict[str, Any],
        prog_maps: dict[str, dict[str, dict[str, Any]]],
        active_mode: str,
    ) -> dict[str, Any]:
        fen = str(item.get("fen") or "").strip()
        f_key = self._fen_board_key(fen)
        saved_a = prog_maps["A"].get(fen) or prog_maps["A"].get(f_key)
        saved_b = prog_maps["B"].get(fen) or prog_maps["B"].get(f_key)
        item["fen_key"] = f_key
        item["status_a"] = saved_a["status"] if saved_a else "pending"
        item["attempts_a"] = saved_a["attempts"] if saved_a else 0
        item["status_b"] = saved_b["status"] if saved_b else "pending"
        item["attempts_b"] = saved_b["attempts"] if saved_b else 0
        saved_cur = saved_a if active_mode == "A" else saved_b
        item["status"] = saved_cur["status"] if saved_cur else "pending"
        item["attempts"] = saved_cur["attempts"] if saved_cur else 0
        return item

    # --- ЧТЕНИЕ ВИТРИН (СОВМЕСТИМО С export_ui И build_ui_data v30.5) ---

    def _read_snapshot_row(self, conn: sqlite3.Connection, key_primary: str, key_alt: str) -> dict[str, Any]:
        cols = set(self._table_cols(conn, "ui_snapshots"))
        if not cols:
            return {}
        if "snapshot_key" in cols and "json_payload" in cols:
            row = conn.execute(
                "SELECT json_payload FROM ui_snapshots WHERE snapshot_key IN (?, ?) LIMIT 1",
                (key_primary, key_alt),
            ).fetchone()
            if row and row[0]:
                return json.loads(row[0])
        if "window_key" in cols and "payload_json" in cols:
            row = conn.execute(
                "SELECT payload_json FROM ui_snapshots WHERE window_key IN (?, ?) LIMIT 1",
                (key_alt, key_primary),
            ).fetchone()
            if row and row[0]:
                return json.loads(row[0])
        return {}

    def get_snapshot(self, window_key: str = "1d") -> dict[str, Any]:
        with closing(self._connect()) as conn:
            return self._read_snapshot_row(conn, f"window:{window_key}", window_key)

    def get_all_windows(self) -> dict[str, Any]:
        result: dict[str, Any] = {}
        with closing(self._connect()) as conn:
            for w_key in WINDOW_DAYS_MAP:
                snap = self._read_snapshot_row(conn, f"window:{w_key}", w_key)
                if snap:
                    result[w_key] = snap
        return result

    def get_global(self, key: str) -> Any:
        with closing(self._connect()) as conn:
            cols = set(self._table_cols(conn, "ui_snapshots"))
            if "snapshot_key" in cols and "json_payload" in cols:
                row = conn.execute(
                    "SELECT json_payload FROM ui_snapshots WHERE snapshot_key = ? LIMIT 1",
                    (f"global:{key}",),
                ).fetchone()
                if row and row[0]:
                    return json.loads(row[0])
            gl = self._read_snapshot_row(conn, "global:all", "globals")
            return gl.get(key, {}) if isinstance(gl, dict) else {}

    # --- СОПЕРНИКИ ПО ОКНАМ (ПРОЕКЦИЯ КОЛОНОК, SQL-ФИЛЬТР ДАТ И ЧИТЕРОВ) ---

    def get_opponents_by_window(self, window_key: str = "90d") -> dict[str, Any]:
        thresholds = {"1d": (2, 45.0), "2d": (2, 45.0), "7d": (2, 40.0), "30d": (3, 35.0), "90d": (4, 35.0), "365d": (5, 30.0)}
        min_games, max_pct = thresholds.get(window_key, (3, 35.0))
        days = WINDOW_DAYS_MAP.get(window_key)
        cutoff = (int(time.time()) - days * 86400) if days is not None else None
        me_low = self._get_my_username().strip().lower()

        with closing(self._connect()) as conn:
            g_cols = self._resolve_game_cols(self._table_cols(conn, "games"))
            select_sql = self._games_select_clause(g_cols, include_full=False)
            where_parts: list[str] = []
            params: list[Any] = []
            if g_cols["is_cheater"]:
                where_parts.append(f"COALESCE({g_cols['is_cheater']}, 0) = 0")
            if cutoff is not None and g_cols["ts"]:
                scale = self._detect_numeric_ts_scale(conn, g_cols["ts"])
                if scale is not None:
                    where_parts.append(f"{g_cols['ts']} >= ?")
                    params.append(cutoff * scale)
            where_sql = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""
            rows = conn.execute(f"SELECT {select_sql} FROM games {where_sql}", params).fetchall()

        stats: dict[str, dict[str, Any]] = {}
        for r in rows:
            ng = self._normalize_game_row(dict(r), g_cols, include_full=False, my_username_low=me_low)
            if cutoff is not None and (ng["ts"] is None or ng["ts"] < cutoff):
                continue
            opp = ng["opponent"]
            if not opp or opp == "Соперник" or ng["score_num"] is None:
                continue
            st = stats.setdefault(
                opp,
                {"opponent": opp, "games": 0, "wins": 0, "draws": 0, "losses": 0, "pts": 0.0, "acpls": []},
            )
            st["games"] += 1
            st["pts"] += ng["score_num"]
            if ng["score_num"] == 1.0:
                st["wins"] += 1
            elif ng["score_num"] == 0.5:
                st["draws"] += 1
            else:
                st["losses"] += 1
            if ng["acpl_num"] is not None and ng["acpl_num"] > 0:
                st["acpls"].append(ng["acpl_num"])

        items = []
        for st in stats.values():
            if st["games"] >= min_games:
                pct = round(100.0 * st["pts"] / st["games"], 1)
                if pct <= max_pct:
                    avg_acpl = round(sum(st["acpls"]) / len(st["acpls"]), 1) if st["acpls"] else "—"
                    items.append({
                        **{k: v for k, v in st.items() if k not in ("pts", "acpls")},
                        "score_pct": pct,
                        "avg_acpl": avg_acpl,
                    })
        items.sort(key=lambda x: (x["score_pct"], -x["games"]))
        return {"min_games": min_games, "max_pct": max_pct, "items": items[:50]}

    def get_opponent_games(self, opponent: str, window_key: str = "365d") -> dict[str, Any]:
        days = WINDOW_DAYS_MAP.get(window_key)
        cutoff = (int(time.time()) - days * 86400) if days is not None else None
        target_opp = opponent.strip().lower()
        me_low = self._get_my_username().strip().lower()

        with closing(self._connect()) as conn:
            g_cols = self._resolve_game_cols(self._table_cols(conn, "games"))
            b_table_cols = self._table_cols(conn, "blunders")
            b_cols = self._resolve_blunder_cols(b_table_cols)
            select_sql = self._games_select_clause(g_cols, include_full=False)

            where_parts: list[str] = []
            params: list[Any] = []
            if g_cols["is_cheater"]:
                where_parts.append(f"COALESCE({g_cols['is_cheater']}, 0) = 0")
            if cutoff is not None and g_cols["ts"]:
                scale = self._detect_numeric_ts_scale(conn, g_cols["ts"])
                if scale is not None:
                    where_parts.append(f"{g_cols['ts']} >= ?")
                    params.append(cutoff * scale)

            opp_clauses: list[str] = []
            opp_params: list[Any] = []
            if g_cols["opponent"]:
                opp_clauses.append(f"LOWER(COALESCE({g_cols['opponent']}, '')) = ?")
                opp_params.append(target_opp)
            if g_cols["white"]:
                opp_clauses.append(f"LOWER(COALESCE({g_cols['white']}, '')) = ?")
                opp_params.append(target_opp)
            if g_cols["black"]:
                opp_clauses.append(f"LOWER(COALESCE({g_cols['black']}, '')) = ?")
                opp_params.append(target_opp)
            if opp_clauses:
                where_parts.append(f"({' OR '.join(opp_clauses)})")
                params.extend(opp_params)

            where_sql = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""
            rows = conn.execute(f"SELECT {select_sql} FROM games {where_sql}", params).fetchall()

            matched = [
                ng for r in rows
                if (ng := self._normalize_game_row(dict(r), g_cols, include_full=False, my_username_low=me_low))["opponent"].strip().lower() == target_opp
                and (cutoff is None or (ng["ts"] is not None and ng["ts"] >= cutoff))
            ]
            matched.sort(key=lambda g: g["ts"] or 0, reverse=True)

            if b_table_cols and b_cols["url"] and matched:
                my_b = "AND is_my_blunder = 1" if "is_my_blunder" in b_table_cols else ""
                urls = list(dict.fromkeys(g["url"] for g in matched if g["url"]))
                b_counts: dict[Any, int] = {}
                for i in range(0, len(urls), _SQLITE_IN_CHUNK):
                    chunk = urls[i : i + _SQLITE_IN_CHUNK]
                    placeholders = ",".join("?" for _ in chunk)
                    for br in conn.execute(
                        f"SELECT {b_cols['url']} AS u, COUNT(*) AS c FROM blunders "
                        f"WHERE {b_cols['url']} IN ({placeholders}) {my_b} GROUP BY {b_cols['url']}",
                        chunk,
                    ).fetchall():
                        b_counts[br["u"]] = int(br["c"] or 0)
                for g in matched:
                    g["blunders_count"] = b_counts.get(g["url"], 0)

        wins = sum(1 for g in matched if g["score_num"] == 1.0)
        draws = sum(1 for g in matched if g["score_num"] == 0.5)
        losses = sum(1 for g in matched if g["score_num"] == 0.0)
        total = len(matched)
        return {
            "opponent": opponent,
            "total": total,
            "wins": wins,
            "draws": draws,
            "losses": losses,
            "score_pct": round(100.0 * (wins + 0.5 * draws) / total, 1) if total else 0.0,
            "games": matched,
        }

    # --- ТРЕНАЖЁР ЗАДАЧ (РАЗДЕЛЬНЫЙ ПРОГРЕСС A/B, БЕЗ ПРЕЖДЕВРЕМЕННОГО LIMIT) ---

    def get_positions_by_filter(
        self,
        eco: str | None = None,
        side: str | None = None,
        pattern: str | None = None,
        limit: int = 20,
        exclude_solved: bool = False,
        randomize: bool = False,
        mode: str = "B",
    ) -> list[dict[str, Any]]:
        active_mode = _normalize_mode(mode)
        target_limit = max(1, int(limit))
        excluded_statuses = ("understood", "archived") if active_mode == "A" else ("solved", "archived")

        with closing(self._connect()) as conn:
            b_table_cols = self._table_cols(conn, "blunders")
            g_table_cols = self._table_cols(conn, "games")
            if not b_table_cols:
                return []

            prog_maps = self._load_progress_maps(conn)
            b_cols = self._resolve_blunder_cols(b_table_cols)
            g_cols = self._resolve_game_cols(g_table_cols)

            where_parts: list[str] = []
            params: list[Any] = []
            if "is_my_blunder" in b_table_cols:
                where_parts.append("b.is_my_blunder = 1")
            if b_cols["fen"]:
                where_parts.append(f"b.{b_cols['fen']} IS NOT NULL AND b.{b_cols['fen']} != ''")
            if pattern and b_cols["tag"]:
                where_parts.append(f"b.{b_cols['tag']} = ?")
                params.append(pattern)

            join_sql = ""
            need_games_join = bool(b_cols["url"] and g_cols["url"] and (eco or g_cols["is_cheater"]))
            if need_games_join:
                join_sql = f"LEFT JOIN games g ON b.{b_cols['url']} = g.{g_cols['url']}"
                if g_cols["is_cheater"]:
                    where_parts.append(f"COALESCE(g.{g_cols['is_cheater']}, 0) = 0")
                if eco and g_cols["eco"]:
                    where_parts.append(f"g.{g_cols['eco']} = ?")
                    params.append(eco)

            order_col = (
                "RANDOM()"
                if randomize
                else (f"b.{b_cols['cp_loss']} DESC" if b_cols["cp_loss"] else "b.rowid DESC")
            )
            where_sql = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""
            # Итерируем курсор до набора нужного числа валидных нерешённых позиций
            cur = conn.execute(
                f"SELECT b.* FROM blunders b {join_sql} {where_sql} ORDER BY {order_col}",
                params,
            )

            result: list[dict[str, Any]] = []
            used_games: set[Any] = set()
            used_fens: set[str] = set()
            side_char = side.lower()[0] if (side and side != "all") else None

            for r in cur:
                norm = self._normalize_blunder_row(dict(r), b_cols)
                if not norm["fen"] or not norm["played_uci"] or not norm["best_uci"] or norm["played_uci"] == norm["best_uci"]:
                    continue
                if side_char and norm["side"] != side_char:
                    continue
                self._apply_task_progress(norm, prog_maps, active_mode)
                if exclude_solved and norm["status"] in excluded_statuses:
                    continue
                if norm["fen_key"] in used_fens:
                    continue
                if norm["game_url"] and norm["game_url"] in used_games:
                    continue
                used_fens.add(norm["fen_key"])
                if norm["game_url"]:
                    used_games.add(norm["game_url"])
                norm["slot_index"] = len(result) + 1
                result.append(norm)
                if len(result) >= target_limit:
                    break
        return result

    def get_trainer_deck(self, force_fresh: bool = False, mode: str = "B") -> list[dict[str, Any]]:
        active_mode = _normalize_mode(mode)
        excluded_statuses = ("understood", "archived") if active_mode == "A" else ("solved", "archived")
        if force_fresh:
            return self.get_positions_by_filter(limit=20, exclude_solved=True, randomize=True, mode=active_mode)
        with closing(self._connect()) as conn:
            prog_maps = self._load_progress_maps(conn)
            if self._table_exists(conn, "ui_trainer_deck"):
                rows = conn.execute("SELECT * FROM ui_trainer_deck ORDER BY slot_index ASC").fetchall()
                if rows:
                    deck = []
                    for r in rows:
                        item = dict(r)
                        fen = str(item.get("fen") or "").strip()
                        item["played_uci"] = self._to_uci(fen, item.get("played_uci"))
                        item["best_uci"] = self._to_uci(fen, item.get("best_uci"))
                        self._apply_task_progress(item, prog_maps, active_mode)
                        deck.append(item)
                    if any(d["status"] not in excluded_statuses for d in deck):
                        return deck
        return self.get_positions_by_filter(limit=20, exclude_solved=True, randomize=False, mode=active_mode)

    def save_trainer_result(
        self,
        fen: str,
        best_uci: str,
        mode: str,
        status: str,
        user_uci: str | None = None,
        elapsed_ms: int | None = None,
        task_type: str = "blunder_deck",
    ) -> bool:
        clean_fen = str(fen or "").strip()
        if not clean_fen:
            return False
        clean_mode = _normalize_mode(mode)
        now_ts = int(time.time())
        next_review = now_ts + (86400 if status in ("solved", "understood") else 14400)
        task_hash = hashlib.sha256(f"{self._fen_board_key(clean_fen)}:{clean_mode}".encode()).hexdigest()[:24]

        with closing(self._connect(init_wal=True)) as conn:
            self._ensure_trainer_progress_table(conn)
            with conn:
                existing = conn.execute(
                    "SELECT id FROM trainer_progress "
                    "WHERE task_hash = ? OR (fen = ? AND COALESCE(mode, 'B') = ?) "
                    "ORDER BY id DESC LIMIT 1",
                    (task_hash, clean_fen, clean_mode),
                ).fetchone()
                if existing:
                    conn.execute(
                        """
                        UPDATE trainer_progress
                        SET task_hash = ?, fen = ?, status = ?, mode = ?, user_uci = ?,
                            elapsed_ms = ?, attempts = COALESCE(attempts, 0) + 1, last_seen = ?, next_review = ?
                        WHERE id = ?
                        """,
                        (task_hash, clean_fen, status, clean_mode, user_uci, elapsed_ms, now_ts, next_review, existing["id"]),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO trainer_progress
                            (task_hash, task_type, fen, status, mode, user_uci, elapsed_ms, attempts, last_seen, next_review, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
                        """,
                        (task_hash, task_type, clean_fen, status, clean_mode, user_uci, elapsed_ms, now_ts, next_review, now_ts),
                    )
        return True

    # --- ДВИЖОК STOCKFISH (MultiPV=3 ДЛЯ РАЗБОРА И ТРЕНАЖЁРА) ---

    def _run_stockfish_multipv(self, fen: str, depth: int = 16, multipv: int = 3) -> dict[str, Any]:
        sf = self._engine.evaluate_multipv(fen, depth=depth, multipv=multipv, elo=None)
        if not sf.get("ok"):
            return sf

        parts = fen.split()
        is_white_turn = len(parts) < 2 or parts[1] == "w"
        sign = 1 if is_white_turn else -1

        formatted_lines: list[dict[str, Any]] = []
        for idx, ln in enumerate(sf.get("lines") or []):
            pv_mvs = ln.get("pv") or []
            if not pv_mvs:
                continue
            m_val = ln.get("stm_mate")
            cp_val = ln.get("stm_cp")
            if m_val is not None:
                w_m = int(m_val) * sign
                score_txt = f"M{abs(int(m_val))}" if w_m > 0 else f"-M{abs(int(m_val))}"
                stm_num = (10000 - abs(int(m_val)) * 15) if int(m_val) > 0 else (-10000 + abs(int(m_val)) * 15)
            else:
                w_cp = int(cp_val or 0) * sign
                score_txt = f"{w_cp / 100.0:+.2f}"
                stm_num = int(cp_val or 0)
            formatted_lines.append({
                "rank": idx + 1,
                "first_uci": pv_mvs[0],
                "first_san": self._to_san(fen, pv_mvs[0]),
                "score_text": score_txt,
                "stm_score": stm_num,
                "pv": pv_mvs[:10],
                "pv_line": self._format_pv(fen, pv_mvs, max_plies=8),
            })

        top = formatted_lines[0] if formatted_lines else {
            "first_uci": sf["best_uci"],
            "first_san": self._to_san(fen, sf["best_uci"]),
            "score_text": "0.00",
            "stm_score": 0,
            "pv": [sf["best_uci"]],
            "pv_line": self._to_san(fen, sf["best_uci"]),
        }
        white_cp = int(top["stm_score"]) * sign
        eval_bar_pct = round(
            50.0 + 50.0 * (2.0 / (1.0 + math.exp(-0.004 * max(-2500, min(2500, white_cp)))) - 1.0),
            1,
        )
        return {
            "ok": True,
            "best_uci": top["first_uci"],
            "best_san": top["first_san"],
            "stm_score": top["stm_score"],
            "eval_cp": white_cp,
            "eval_text": top["score_text"],
            "eval_bar_pct": eval_bar_pct,
            "pv": top["pv"],
            "pv_line": top["pv_line"],
            "lines": formatted_lines,
        }

    def analyze_position(self, fen: str, depth: int = 16) -> dict[str, Any]:
        return self._run_stockfish_multipv(fen, depth=depth, multipv=3)

    def evaluate_trainer_step(
        self,
        fen: str,
        user_uci: str,
        expected_best_uci: str | None = None,
        step_num: int = 1,
        min_user_moves: int = 3,
    ) -> dict[str, Any]:
        sf = self._run_stockfish_multipv(fen, depth=15, multipv=3)
        if not sf.get("ok"):
            # Честный возврат ошибки движка, чтобы UI не засчитал сбой как ошибку игрока
            return {
                "ok": False,
                "error": sf.get("error") or "Stockfish не смог оценить позицию",
                "user_san": self._to_san(fen, user_uci),
            }

        best_uci = sf["best_uci"]
        best_san = sf["best_san"]
        user_san = self._to_san(fen, user_uci)
        best_stm_score = int(sf["stm_score"])
        is_correct = user_uci == best_uci or (expected_best_uci is not None and user_uci == expected_best_uci)
        alt_accepted = False

        # Принимаем равнозначные линии из MultiPV=3 (разница <= 45 с.п. или форсированный мат)
        if not is_correct:
            for ln in sf.get("lines") or []:
                if ln["first_uci"] == user_uci:
                    cand_score = int(ln["stm_score"])
                    if (best_stm_score - cand_score) <= 45 or (best_stm_score >= 9000 and cand_score >= 9000):
                        is_correct = True
                        alt_accepted = True
                        break

        if not is_correct and chess is not None:
            try:
                b_test = chess.Board(fen)
                mv_test = chess.Move.from_uci(user_uci)
                if mv_test in b_test.legal_moves:
                    b_test.push(mv_test)
                    if b_test.is_checkmate():
                        is_correct = True
            except Exception:
                pass

        if not is_correct:
            return {
                "ok": True,
                "is_correct": False,
                "finished": False,
                "best_uci": best_uci,
                "best_san": best_san,
                "user_san": user_san,
                "pv_line": sf.get("pv_line", ""),
                "eval_text": sf.get("eval_text", "—"),
                "eval_bar_pct": sf.get("eval_bar_pct", 50),
            }

        if chess is None:
            return {
                "ok": True,
                "is_correct": True,
                "alt_accepted": alt_accepted,
                "finished": True,
                "best_uci": best_uci,
                "best_san": best_san,
                "user_san": user_san,
                "pv_line": sf.get("pv_line", ""),
                "eval_text": sf.get("eval_text", "—"),
                "eval_bar_pct": sf.get("eval_bar_pct", 50),
            }

        board = chess.Board(fen)
        board.push(chess.Move.from_uci(user_uci))
        if board.is_game_over():
            return {
                "ok": True,
                "is_correct": True,
                "alt_accepted": alt_accepted,
                "finished": True,
                "finish_reason": "Мат! Комбинация доведена до конца." if board.is_checkmate() else "Партия завершена.",
                "fen_after_user": board.fen(),
                "best_uci": best_uci,
                "best_san": best_san,
                "user_san": user_san,
                "pv_line": sf.get("pv_line", ""),
                "eval_text": sf.get("eval_text", "—"),
                "eval_bar_pct": sf.get("eval_bar_pct", 50),
            }

        sf_opp = self._run_stockfish_multipv(board.fen(), depth=14, multipv=1)
        opp_uci = sf_opp.get("best_uci") if sf_opp.get("ok") else None
        if not opp_uci:
            return {
                "ok": True,
                "is_correct": True,
                "alt_accepted": alt_accepted,
                "finished": True,
                "finish_reason": "Ход верный! Серия завершена (нет ответа движка).",
                "fen_after_user": board.fen(),
                "best_uci": best_uci,
                "best_san": best_san,
                "user_san": user_san,
                "pv_line": sf.get("pv_line", ""),
                "eval_text": sf.get("eval_text", "—"),
                "eval_bar_pct": sf.get("eval_bar_pct", 50),
            }

        mv_opp = chess.Move.from_uci(opp_uci)
        opp_san = board.san(mv_opp)
        opp_is_capture = board.is_capture(mv_opp)
        board.push(mv_opp)
        fen_after_opp = board.fen()

        tactical_dust_settled = (not board.is_check()) and (not opp_is_capture)
        finished = board.is_game_over() or (step_num >= int(min_user_moves) and tactical_dust_settled) or step_num >= 5
        return {
            "ok": True,
            "is_correct": True,
            "alt_accepted": alt_accepted,
            "finished": finished,
            "finish_reason": f"Серия из {step_num} точных ходов завершена!" if finished else "",
            "fen_after_opp": fen_after_opp,
            "opp_uci": opp_uci,
            "opp_san": opp_san,
            "next_best_uci": (sf_opp.get("pv") or [None, None])[1] if len(sf_opp.get("pv") or []) >= 2 else "",
            "best_uci": best_uci,
            "best_san": best_san,
            "user_san": user_san,
            "pv_line": sf.get("pv_line", ""),
            "eval_text": sf.get("eval_text", "—"),
            "eval_bar_pct": sf.get("eval_bar_pct", 50),
        }

    # --- РАЗБОР ПАРТИЙ И СПАРРИНГ ---

    def get_recent_games(self, window_key: str = "90d", limit: int = 80) -> list[dict[str, Any]]:
        days = WINDOW_DAYS_MAP.get(window_key)
        cutoff = (int(time.time()) - days * 86400) if days is not None else None
        target_limit = max(1, int(limit))
        me_low = self._get_my_username().strip().lower()

        with closing(self._connect()) as conn:
            g_cols = self._resolve_game_cols(self._table_cols(conn, "games"))
            select_sql = self._games_select_clause(g_cols, include_full=False)
            where_parts: list[str] = []
            params: list[Any] = []
            if g_cols["is_cheater"]:
                where_parts.append(f"COALESCE({g_cols['is_cheater']}, 0) = 0")
            scale = self._detect_numeric_ts_scale(conn, g_cols["ts"]) if g_cols["ts"] else None
            if cutoff is not None and g_cols["ts"] and scale is not None:
                where_parts.append(f"{g_cols['ts']} >= ?")
                params.append(cutoff * scale)
            where_sql = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""
            if g_cols["ts"] and scale is not None:
                order_sql = f"ORDER BY {g_cols['ts']} DESC LIMIT ?"
                params.append(target_limit)
            else:
                order_sql = ""
            rows = conn.execute(f"SELECT {select_sql} FROM games {where_sql} {order_sql}", params).fetchall()

        games = [self._normalize_game_row(dict(r), g_cols, include_full=False, my_username_low=me_low) for r in rows]
        if cutoff is not None:
            games = [g for g in games if g["ts"] is not None and g["ts"] >= cutoff]
        games.sort(key=lambda g: g["ts"] or 0, reverse=True)
        return games[:target_limit]

    def get_game_review(self, game_url: str) -> dict[str, Any]:
        me_low = self._get_my_username().strip().lower()
        with closing(self._connect()) as conn:
            g_cols = self._resolve_game_cols(self._table_cols(conn, "games"))
            b_table_cols = self._table_cols(conn, "blunders")
            b_cols = self._resolve_blunder_cols(b_table_cols)
            g_url_col = g_cols["url"] or "url"
            g_select_sql = self._games_select_clause(g_cols, include_full=True)
            game = conn.execute(
                f"SELECT {g_select_sql} FROM games WHERE {g_url_col} = ? LIMIT 1",
                (game_url,),
            ).fetchone()

            my_blunders: list[dict[str, Any]] = []
            opp_blunders: list[dict[str, Any]] = []
            if b_table_cols and b_cols["url"]:
                order_sql = f"ORDER BY {b_cols['ply']} ASC, rowid ASC" if b_cols["ply"] else "ORDER BY rowid ASC"
                b_rows = conn.execute(
                    f"SELECT * FROM blunders WHERE {b_cols['url']} = ? {order_sql}",
                    (game_url,),
                ).fetchall()
                has_owner_col = "is_my_blunder" in b_table_cols
                for b in b_rows:
                    b_dict = dict(b)
                    norm = self._normalize_blunder_row(b_dict, b_cols)
                    if not has_owner_col or int(b_dict.get("is_my_blunder") or 0) == 1:
                        my_blunders.append(norm)
                    else:
                        opp_blunders.append(norm)

        return {
            "game": self._normalize_game_row(dict(game), g_cols, include_full=True, my_username_low=me_low) if game else {},
            "blunders": my_blunders,
            "opp_blunders": opp_blunders,
        }

    def start_sparring(self, scenario: str = "standard", user_color: str = "random") -> dict[str, Any]:
        return self._sparring.get_start_setup(scenario=scenario, user_color=user_color)

    def sparring_engine_move(self, fen: str, elo: int = 2550, mode: str = "standard") -> dict[str, Any]:
        return self._sparring.choose_engine_move(fen=fen, elo=elo, mode=mode)

    def finish_sparring(
        self,
        moves_data: list[dict[str, Any]],
        start_fen: str,
        user_color: str,
        time_control: str,
        elo: int,
        mode: str,
        result: str,
        reason: str = "",
    ) -> dict[str, Any]:
        return self._sparring.finish_and_analyze(
            moves_data=moves_data,
            start_fen=start_fen,
            user_color=user_color,
            time_control=time_control,
            elo=elo,
            mode=mode,
            result=result,
            reason=reason,
        )

    def get_sparring_history(self, limit: int = 20) -> list[dict[str, Any]]:
        return self._sparring.get_history(limit=limit)

    def set_compact_mode(self, enabled: bool) -> None:
        if not webview or not webview.windows:
            return
        win = webview.windows[0]
        win.on_top = bool(enabled)
        win.resize(420, 680) if enabled else win.resize(1320, 860)

    def run_pipeline_async(self) -> dict[str, Any]:
        return {"started": False, "error": "Используйте sync_github_now на Android"}


def _start_desktop() -> None:
    if webview is None:
        raise RuntimeError("pywebview не установлен")
    api = DesktopAPI()
    webview.create_window(
        f"Chess Analytics — {api._get_my_username()}",
        str(UI_PATH),
        js_api=api,
        width=1320,
        height=860,
        min_size=(400, 640),
    )
    webview.start(debug=False)


if __name__ == "__main__":
    _start_desktop()