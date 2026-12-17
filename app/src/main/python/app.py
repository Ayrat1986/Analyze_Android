# File: app/src/main/python/app.py
# Version: v30.2
# Date: 2026-12-16

import atexit
import datetime as dt
import hashlib
import json
import math
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path
from threading import Lock, Thread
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
MY_USERNAME = "ayrat_1986"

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


class DesktopAPI:
    def __init__(self) -> None:
        self._pipeline_lock = Lock()
        self._pipeline_running = False
        self._engine = PersistentStockfish(lambda: BASE_DIR)
        self._sparring = SparringManager(self._engine, lambda: DB_PATH)
        atexit.register(self._engine.close)

    def _connect(self) -> sqlite3.Connection:
        if not DB_PATH.exists():
            raise FileNotFoundError(f"База не найдена: {DB_PATH}")
        conn = sqlite3.connect(str(DB_PATH), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _table_cols(self, conn: sqlite3.Connection, table: str) -> list[str]:
        return [r[1] for r in conn.execute(f"PRAGMA table_info({table});").fetchall()]

    def _ensure_trainer_progress_table(self, conn: sqlite3.Connection) -> set[str]:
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
        }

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
        self, row: dict[str, Any], g_cols: dict[str, str | None], include_full: bool = False
    ) -> dict[str, Any]:
        opp = str(row.get(g_cols["opponent"]) or "").strip() if g_cols["opponent"] else ""
        opp_rating = row.get(g_cols["opp_rating"]) if g_cols["opp_rating"] else None
        my_rating = row.get(g_cols["my_rating"]) if g_cols["my_rating"] else None
        my_color = str(row.get(g_cols["my_color"]) or "").lower() if g_cols["my_color"] else ""

        w_name = str(row.get(g_cols["white"]) or "").strip() if g_cols["white"] else ""
        b_name = str(row.get(g_cols["black"]) or "").strip() if g_cols["black"] else ""
        if w_name or b_name:
            if w_name.lower() == MY_USERNAME:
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

    def _load_progress_map(self, conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
        self._ensure_trainer_progress_table(conn)
        rows = conn.execute(
            "SELECT fen, status, attempts FROM trainer_progress ORDER BY COALESCE(last_seen, created_at, 0) ASC, id ASC"
        ).fetchall()
        prog: dict[str, dict[str, Any]] = {}
        for r in rows:
            fen = str(r["fen"] or "").strip()
            if fen:
                item = {"status": r["status"], "attempts": r["attempts"] or 1}
                prog[fen] = item
                prog[self._fen_board_key(fen)] = item
        return prog

    # --- ЧТЕНИЕ ВИТРИН (СОВМЕСТИМО С export_ui И build_ui_data v30.1) ---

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

    # --- СОПЕРНИКИ ПО ОКНАМ ---

    def get_opponents_by_window(self, window_key: str = "90d") -> dict[str, Any]:
        thresholds = {"1d": (2, 45.0), "2d": (2, 45.0), "7d": (2, 40.0), "30d": (3, 35.0), "90d": (4, 35.0), "365d": (5, 30.0)}
        min_games, max_pct = thresholds.get(window_key, (3, 35.0))
        days = WINDOW_DAYS_MAP.get(window_key)
        cutoff = (int(time.time()) - days * 86400) if days is not None else None

        with closing(self._connect()) as conn:
            g_cols = self._resolve_game_cols(self._table_cols(conn, "games"))
            rows = [dict(r) for r in conn.execute("SELECT * FROM games").fetchall()]

        stats: dict[str, dict[str, Any]] = {}
        for r in rows:
            ng = self._normalize_game_row(r, g_cols)
            if cutoff is not None and (ng["ts"] is None or ng["ts"] < cutoff):
                continue
            opp = ng["opponent"]
            if not opp or opp == "Соперник" or ng["score_num"] is None:
                continue
            st = stats.setdefault(opp, {"opponent": opp, "games": 0, "wins": 0, "draws": 0, "losses": 0, "pts": 0.0, "acpls": []})
            st["games"] += 1
            st["pts"] += ng["score_num"]
            if ng["score_num"] == 1.0:
                st["wins"] += 1
            elif ng["score_num"] == 0.5:
                st["draws"] += 1
            else:
                st["losses"] += 1
            if ng["acpl_num"] is not None:
                st["acpls"].append(ng["acpl_num"])

        items = []
        for st in stats.values():
            if st["games"] >= min_games:
                pct = round(100.0 * st["pts"] / st["games"], 1)
                if pct <= max_pct:
                    avg_acpl = round(sum(st["acpls"]) / len(st["acpls"]), 1) if st["acpls"] else "—"
                    items.append({**{k: v for k, v in st.items() if k not in ("pts", "acpls")}, "score_pct": pct, "avg_acpl": avg_acpl})
        items.sort(key=lambda x: (x["score_pct"], -x["games"]))
        return {"min_games": min_games, "max_pct": max_pct, "items": items[:50]}

    def get_opponent_games(self, opponent: str, window_key: str = "365d") -> dict[str, Any]:
        days = WINDOW_DAYS_MAP.get(window_key)
        cutoff = (int(time.time()) - days * 86400) if days is not None else None
        target_opp = opponent.strip().lower()

        with closing(self._connect()) as conn:
            g_cols = self._resolve_game_cols(self._table_cols(conn, "games"))
            b_table_cols = self._table_cols(conn, "blunders")
            b_cols = self._resolve_blunder_cols(b_table_cols)
            rows = [dict(r) for r in conn.execute("SELECT * FROM games").fetchall()]
            matched = [
                ng for r in rows
                if (ng := self._normalize_game_row(r, g_cols))["opponent"].strip().lower() == target_opp
                and (cutoff is None or (ng["ts"] is not None and ng["ts"] >= cutoff))
            ]
            matched.sort(key=lambda g: g["ts"] or 0, reverse=True)
            if b_table_cols and b_cols["url"]:
                my_b = "AND is_my_blunder = 1" if "is_my_blunder" in b_table_cols else ""
                b_counts = {
                    r["u"]: r["c"]
                    for r in conn.execute(f"SELECT {b_cols['url']} AS u, COUNT(*) AS c FROM blunders WHERE 1=1 {my_b} GROUP BY {b_cols['url']}").fetchall()
                }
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

    # --- ТРЕНАЖЁР ЗАДАЧ (MultiPV=3 И НОВАЯ КОЛОДА) ---

    def get_positions_by_filter(
        self,
        eco: str | None = None,
        side: str | None = None,
        pattern: str | None = None,
        limit: int = 20,
        exclude_solved: bool = False,
        randomize: bool = False,
    ) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn:
            b_table_cols = self._table_cols(conn, "blunders")
            g_table_cols = self._table_cols(conn, "games")
            if not b_table_cols:
                return []

            prog_map = self._load_progress_map(conn)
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
            if (eco or (side and side != "all")) and b_cols["url"] and g_cols["url"]:
                join_sql = f"LEFT JOIN games g ON b.{b_cols['url']} = g.{g_cols['url']}"
                if eco and g_cols["eco"]:
                    where_parts.append(f"g.{g_cols['eco']} = ?")
                    params.append(eco)

            order_col = "RANDOM()" if randomize else (f"b.{b_cols['cp_loss']} DESC" if b_cols["cp_loss"] else "b.rowid DESC")
            where_sql = f"WHERE {' AND '.join(where_parts)}" if where_parts else ""
            rows = conn.execute(
                f"SELECT b.* FROM blunders b {join_sql} {where_sql} ORDER BY {order_col} LIMIT ?",
                (*params, int(limit) * 6),
            ).fetchall()

        result: list[dict[str, Any]] = []
        used_games: set[Any] = set()
        for r in rows:
            norm = self._normalize_blunder_row(dict(r), b_cols)
            if not norm["fen"] or not norm["played_uci"] or not norm["best_uci"] or norm["played_uci"] == norm["best_uci"]:
                continue
            if side and side != "all" and norm["side"] != side.lower()[0]:
                continue
            saved = prog_map.get(norm["fen"]) or prog_map.get(self._fen_board_key(norm["fen"]))
            status = saved["status"] if saved else "pending"
            if exclude_solved and status in ("solved", "understood", "archived"):
                continue
            if norm["game_url"] and norm["game_url"] in used_games:
                continue
            if norm["game_url"]:
                used_games.add(norm["game_url"])
            norm["slot_index"] = len(result) + 1
            norm["status"] = status
            norm["attempts"] = saved["attempts"] if saved else 0
            result.append(norm)
            if len(result) >= int(limit):
                break
        return result

    def get_trainer_deck(self, force_fresh: bool = False) -> list[dict[str, Any]]:
        if force_fresh:
            return self.get_positions_by_filter(limit=20, exclude_solved=True, randomize=True)
        with closing(self._connect()) as conn:
            prog_map = self._load_progress_map(conn)
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if "ui_trainer_deck" in tables:
                rows = conn.execute("SELECT * FROM ui_trainer_deck ORDER BY slot_index ASC").fetchall()
                if rows:
                    deck = []
                    for r in rows:
                        item = dict(r)
                        fen = str(item.get("fen") or "").strip()
                        item["played_uci"] = self._to_uci(fen, item.get("played_uci"))
                        item["best_uci"] = self._to_uci(fen, item.get("best_uci"))
                        saved = prog_map.get(fen) or prog_map.get(self._fen_board_key(fen))
                        item["status"] = saved["status"] if saved else "pending"
                        item["attempts"] = saved["attempts"] if saved else 0
                        deck.append(item)
                    if any(d["status"] == "pending" for d in deck):
                        return deck
        return self.get_positions_by_filter(limit=20, exclude_solved=True, randomize=False)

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
        now_ts = int(time.time())
        next_review = now_ts + (86400 if status in ("solved", "understood") else 14400)
        task_hash = hashlib.sha256(f"{self._fen_board_key(clean_fen)}:{mode}".encode()).hexdigest()[:24]

        with closing(self._connect()) as conn:
            self._ensure_trainer_progress_table(conn)
            with conn:
                existing = conn.execute(
                    "SELECT id FROM trainer_progress WHERE task_hash = ? OR fen = ? ORDER BY id DESC LIMIT 1",
                    (task_hash, clean_fen),
                ).fetchone()
                if existing:
                    conn.execute(
                        """
                        UPDATE trainer_progress
                        SET task_hash = ?, fen = ?, status = ?, mode = ?, user_uci = ?,
                            elapsed_ms = ?, attempts = COALESCE(attempts, 0) + 1, last_seen = ?, next_review = ?
                        WHERE id = ?
                        """,
                        (task_hash, clean_fen, status, mode, user_uci, elapsed_ms, now_ts, next_review, existing["id"]),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO trainer_progress
                            (task_hash, task_type, fen, status, mode, user_uci, elapsed_ms, attempts, last_seen, next_review, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
                        """,
                        (task_hash, task_type, clean_fen, status, mode, user_uci, elapsed_ms, now_ts, next_review, now_ts),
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
            is_ok = bool(expected_best_uci and user_uci == expected_best_uci)
            return {
                "ok": True,
                "is_correct": is_ok,
                "finished": True,
                "best_uci": expected_best_uci or "",
                "best_san": self._to_san(fen, expected_best_uci),
                "user_san": self._to_san(fen, user_uci),
                "pv_line": "",
                "eval_text": "—",
                "eval_bar_pct": 50,
            }

        best_uci = sf["best_uci"]
        best_san = sf["best_san"]
        user_san = self._to_san(fen, user_uci)
        best_stm_score = int(sf["stm_score"])
        is_correct = user_uci == best_uci or (expected_best_uci is not None and user_uci == expected_best_uci)
        alt_accepted = False

        # Проверяем равнозначные линии из MultiPV=3 (разница <= 45 с.п. или форсированный мат)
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
            "next_best_uci": (sf_opp.get("pv") or [None, None])[1] if len(sf_opp.get("pv") or []) >= 2 else None,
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
        with closing(self._connect()) as conn:
            g_cols = self._resolve_game_cols(self._table_cols(conn, "games"))
            rows = [dict(r) for r in conn.execute("SELECT * FROM games").fetchall()]
        games = [self._normalize_game_row(r, g_cols, include_full=False) for r in rows]
        if cutoff is not None:
            games = [g for g in games if g["ts"] is not None and g["ts"] >= cutoff]
        games.sort(key=lambda g: g["ts"] or 0, reverse=True)
        return games[: int(limit)]

    def get_game_review(self, game_url: str) -> dict[str, Any]:
        with closing(self._connect()) as conn:
            g_cols = self._resolve_game_cols(self._table_cols(conn, "games"))
            b_cols = self._resolve_blunder_cols(self._table_cols(conn, "blunders"))
            g_url_col = g_cols["url"] or "url"
            b_url_col = b_cols["url"] or "game_url"
            game = conn.execute(f"SELECT * FROM games WHERE {g_url_col} = ? LIMIT 1", (game_url,)).fetchone()
            blunders = conn.execute(f"SELECT * FROM blunders WHERE {b_url_col} = ? ORDER BY rowid ASC", (game_url,)).fetchall()
        return {
            "game": self._normalize_game_row(dict(game), g_cols, include_full=True) if game else {},
            "blunders": [self._normalize_blunder_row(dict(b), b_cols) for b in blunders],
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