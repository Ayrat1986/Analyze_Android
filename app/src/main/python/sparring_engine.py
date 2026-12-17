# File: app/src/main/python/sparring_engine.py
# Version: v30.2
# Date: 2026-12-16

import math
import random
import re
import shutil
import sqlite3
import subprocess
import time
from contextlib import closing
from pathlib import Path
from threading import Lock
from typing import Any, Callable

try:
    import chess
except ImportError:
    chess = None

ENDGAME_LIBRARY: list[dict[str, str]] = [
    {
        "id": "lucena",
        "title": "Позиция Лусены (мост ладьёй)",
        "fen": "1K1k4/1P6/8/8/8/8/r7/5R2 w - - 0 1",
    },
    {
        "id": "philidor",
        "title": "Защита Филидора (ладейный эндшпиль)",
        "fen": "4k3/8/4K3/4P3/8/8/r7/5R2 b - - 0 1",
    },
    {
        "id": "kq_vs_k",
        "title": "Мат ферзём и королём (на премувах)",
        "fen": "8/8/8/4k3/8/8/8/3QK3 w - - 0 1",
    },
    {
        "id": "kr_vs_k",
        "title": "Мат ладьёй и королём (отрезание)",
        "fen": "8/8/8/3k4/8/8/8/R3K3 w - - 0 1",
    },
    {
        "id": "pawn_break",
        "title": "Пешечный прорыв 3 на 3",
        "fen": "8/5ppp/8/5PPP/8/8/2k5/2K5 w - - 0 1",
    },
    {
        "id": "rook_4v3",
        "title": "Ладейный эндшпиль 4 на 3 на одном фланге",
        "fen": "5rk1/5ppp/8/8/8/8/5PPP/4R1K1 w - - 0 1",
    },
]

_ACTIVE_SAN_RE = re.compile(r"[x+#]")


class PersistentStockfish:
    """Постоянный UCI-процесс Stockfish с поддержкой MultiPV=3 и UCI_Elo."""

    def __init__(self, base_dir_getter: Callable[[], Path]) -> None:
        self._get_base_dir = base_dir_getter
        self._lock = Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._exe_path: Path | None = None
        self._last_elo: int | None = -1

    def _find_exe(self) -> Path | None:
        base_dir = self._get_base_dir()
        candidates = [
            base_dir / "data" / "engine" / "stockfish.exe",
            base_dir / "engine" / "stockfish.exe",
            base_dir / "stockfish.exe",
        ]
        for p in candidates:
            if p.exists():
                return p
        for folder in [
            base_dir / "data" / "engine",
            base_dir / "engine",
            base_dir / "data",
            base_dir,
        ]:
            if folder.exists():
                matches = sorted(folder.glob("stockfish*.exe"))
                if matches:
                    return matches[0]
        which_sf = shutil.which("stockfish")
        return Path(which_sf) if which_sf else None

    def _read_until(self, prefix: str, timeout: float = 12.0) -> list[str]:
        if not self._proc or not self._proc.stdout:
            return []
        lines: list[str] = []
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            line = self._proc.stdout.readline()
            if not line:
                break
            s = line.strip()
            lines.append(s)
            if s.startswith(prefix):
                break
        return lines

    def _send(self, cmd: str) -> None:
        if self._proc and self._proc.stdin:
            self._proc.stdin.write(cmd + "\n")
            self._proc.stdin.flush()

    def _ensure_started(self) -> bool:
        if self._proc is not None and self._proc.poll() is None:
            return True
        self.close()
        exe = self._find_exe()
        if not exe:
            return False
        self._exe_path = exe
        self._last_elo = -1
        self._proc = subprocess.Popen(
            [str(exe)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self._send("uci")
        self._read_until("uciok", timeout=8.0)
        self._send("setoption name Threads value 2")
        self._send("setoption name Hash value 64")
        self._send("isready")
        ready = self._read_until("readyok", timeout=8.0)
        return any(r.startswith("readyok") for r in ready)

    def _apply_strength(self, elo: int | None) -> None:
        if elo == self._last_elo:
            return
        if elo is None or elo >= 3100:
            self._send("setoption name UCI_LimitStrength value false")
        else:
            clamped = max(1320, min(3190, int(elo)))
            self._send("setoption name UCI_LimitStrength value true")
            self._send(f"setoption name UCI_Elo value {clamped}")
        self._last_elo = elo

    def evaluate_multipv(
        self,
        fen: str,
        depth: int = 15,
        multipv: int = 3,
        elo: int | None = None,
        movetime_ms: int | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if not self._ensure_started():
                return {"ok": False, "error": "Движок Stockfish не найден."}
            try:
                self._apply_strength(elo)
                mpv = max(1, min(5, int(multipv)))
                self._send(f"setoption name MultiPV value {mpv}")
                self._send("isready")
                self._read_until("readyok", timeout=5.0)

                self._send(f"position fen {fen}")
                if movetime_ms is not None:
                    self._send(f"go movetime {int(movetime_ms)}")
                else:
                    self._send(f"go depth {int(depth)}")

                lines = self._read_until("bestmove ", timeout=18.0)
                best_move: str | None = None
                pv_map: dict[int, dict[str, Any]] = {}

                for s in lines:
                    if s.startswith("info ") and " pv " in s:
                        tokens = s.split()
                        is_bound = "upperbound" in tokens or "lowerbound" in tokens
                        pv_num = int(tokens[tokens.index("multipv") + 1]) if "multipv" in tokens else 1
                        if is_bound and pv_num in pv_map:
                            continue
                        stm_cp: int | None = None
                        stm_mate: int | None = None
                        if "cp" in tokens:
                            stm_cp = int(tokens[tokens.index("cp") + 1])
                        elif "mate" in tokens:
                            stm_mate = int(tokens[tokens.index("mate") + 1])
                        pv_idx = tokens.index("pv")
                        pv_moves = tokens[pv_idx + 1 :]
                        if pv_moves:
                            pv_map[pv_num] = {
                                "multipv": pv_num,
                                "stm_cp": stm_cp,
                                "stm_mate": stm_mate,
                                "pv": pv_moves,
                            }
                    elif s.startswith("bestmove "):
                        best_move = s.split()[1]

                if not best_move or best_move == "(none)":
                    return {"ok": False, "error": "В позиции нет легальных ходов."}

                sorted_lines = [pv_map[k] for k in sorted(pv_map.keys())]
                top = sorted_lines[0] if sorted_lines else {
                    "multipv": 1,
                    "stm_cp": 0,
                    "stm_mate": None,
                    "pv": [best_move],
                }
                return {
                    "ok": True,
                    "best_uci": best_move,
                    "stm_cp": top["stm_cp"],
                    "stm_mate": top["stm_mate"],
                    "pv": top["pv"],
                    "lines": sorted_lines,
                }
            except Exception as exc:
                self.close()
                return {"ok": False, "error": str(exc)}

    def evaluate(self, fen: str, depth: int = 16) -> dict[str, Any]:
        return self.evaluate_multipv(fen, depth=depth, multipv=1, elo=None)

    def close(self) -> None:
        if self._proc is not None:
            try:
                self._send("quit")
                self._proc.terminate()
            except Exception:
                pass
            self._proc = None


class SparringManager:
    """Управление спаррингом со Stockfish и расчёт 4 контуров (v30.1)."""

    def __init__(
        self,
        engine: PersistentStockfish,
        db_path_getter: Callable[[], Path],
    ) -> None:
        self._engine = engine
        self._get_db_path = db_path_getter

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._get_db_path()), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def ensure_table(self, conn: sqlite3.Connection) -> None:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sparring_games (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                played_at INTEGER NOT NULL,
                time_control TEXT NOT NULL,
                stockfish_elo INTEGER NOT NULL,
                mode TEXT NOT NULL,
                user_color TEXT NOT NULL,
                result TEXT NOT NULL,
                reason TEXT,
                pgn TEXT,
                moves_count INTEGER DEFAULT 0,
                acpl REAL DEFAULT 0,
                avg_time REAL DEFAULT 0,
                hunter_index REAL DEFAULT 0,
                game_r INTEGER DEFAULT 2500,
                speed_r INTEGER DEFAULT 2500,
                aggr_r INTEGER DEFAULT 2500,
                state_r INTEGER DEFAULT 2500,
                comb_r INTEGER DEFAULT 2500
            )
            """
        )

    def get_start_setup(
        self,
        scenario: str = "standard",
        user_color: str = "random",
    ) -> dict[str, Any]:
        color = random.choice(["white", "black"]) if user_color == "random" else user_color
        start_fen = chess.STARTING_FEN if chess else "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
        title = "Стандартная партия"

        if scenario == "endgame":
            item = random.choice(ENDGAME_LIBRARY)
            start_fen = item["fen"]
            title = item["title"]
            parts = start_fen.split()
            color = "white" if len(parts) < 2 or parts[1] == "w" else "black"
        elif scenario == "advantage":
            try:
                with closing(self._connect()) as conn:
                    rows = conn.execute(
                        """
                        SELECT fen_before, pattern_tag FROM blunders
                        WHERE is_my_blunder = 1 AND fen_before IS NOT NULL
                        ORDER BY RANDOM() LIMIT 30
                        """
                    ).fetchall()
                    for r in rows:
                        fen_cand = str(r["fen_before"]).strip()
                        parts = fen_cand.split()
                        if len(parts) >= 2:
                            start_fen = fen_cand
                            color = "white" if parts[1] == "w" else "black"
                            title = f"Дожимание позиции ({r['pattern_tag'] or 'миттельшпиль'})"
                            break
            except Exception:
                pass

        return {
            "ok": True,
            "fen": start_fen,
            "user_color": color,
            "title": title,
            "endgames": ENDGAME_LIBRARY,
        }

    def choose_engine_move(
        self,
        fen: str,
        elo: int = 2550,
        mode: str = "standard",
    ) -> dict[str, Any]:
        if mode == "predator":
            res = self._engine.evaluate_multipv(
                fen, depth=10, multipv=3, elo=max(2400, min(2850, elo)), movetime_ms=130
            )
            if not res.get("ok"):
                return res
            lines = res.get("lines") or []
            chosen = res["best_uci"]
            if chess is not None and len(lines) > 1:
                board = chess.Board(fen)
                base_cp = int(lines[0]["stm_cp"] or 0)
                for ln in lines:
                    cp = int(ln["stm_cp"] or 0)
                    mv_uci = ln["pv"][0]
                    if abs(base_cp - cp) <= 75:
                        mv = chess.Move.from_uci(mv_uci)
                        if mv in board.legal_moves and (board.is_capture(mv) or board.gives_check(mv)):
                            chosen = mv_uci
                            break
            return {"ok": True, "best_uci": chosen}

        depth = 8 if elo < 2000 else (10 if elo < 2400 else (12 if elo < 2700 else 14))
        movetime = 180 if elo < 2400 else 320
        res = self._engine.evaluate_multipv(
            fen, depth=depth, multipv=1, elo=elo, movetime_ms=movetime
        )
        if not res.get("ok"):
            return res
        return {"ok": True, "best_uci": res["best_uci"]}

    def finish_and_analyze(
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
        if chess is None:
            return {"ok": False, "error": "Библиотека python-chess не установлена"}

        board = chess.Board(start_fen)
        is_user_white = user_color == "white"
        san_tokens: list[str] = []

        normal_losses: list[float] = []
        user_times: list[float] = []
        active_moves = 0
        total_user_moves = 0
        blunder_move_indices: list[int] = []
        max_advantage_cp = 0

        for idx, item in enumerate(moves_data):
            uci = str(item.get("uci") or "").strip()
            t_spent = max(0.05, float(item.get("time_spent") or 1.0))
            clock_left = float(item.get("clock_left") if item.get("clock_left") is not None else 60.0)
            if not uci:
                continue
            mv = chess.Move.from_uci(uci)
            if mv not in board.legal_moves:
                break

            user_turn = (board.turn == chess.WHITE) == is_user_white
            san = board.san(mv)
            san_tokens.append(san)

            if user_turn:
                total_user_moves += 1
                user_times.append(t_spent)
                if _ACTIVE_SAN_RE.search(san):
                    active_moves += 1

                fen_before = board.fen()
                sf_before = self._engine.evaluate_multipv(fen_before, depth=11, multipv=1, elo=None)
                board.push(mv)
                if sf_before.get("ok"):
                    best_cp = self._stm_to_cp(sf_before)
                    max_advantage_cp = max(max_advantage_cp, best_cp)
                    if uci == sf_before["best_uci"] or board.is_checkmate():
                        loss = 0.0
                    else:
                        sf_after = self._engine.evaluate_multipv(board.fen(), depth=11, multipv=1, elo=None)
                        after_cp = -self._stm_to_cp(sf_after) if sf_after.get("ok") else best_cp
                        loss = float(max(0, min(1000, best_cp - after_cp)))

                    # Исключаем берсерк (< 10 сек) из ACPL согласно PROJECT_RULES §32
                    if clock_left >= 10.0:
                        normal_losses.append(loss)
                    if loss >= 150.0:
                        blunder_move_indices.append(total_user_moves)
            else:
                board.push(mv)

        acpl = round(sum(normal_losses) / len(normal_losses), 1) if normal_losses else 35.0
        avg_t = round(sum(user_times) / len(user_times), 2) if user_times else 1.2
        active_pct = (100.0 * active_moves / total_user_moves) if total_user_moves else 28.0
        hunter_idx = round(active_pct * 0.265, 2)

        sliv_pct = 100.0 if (max_advantage_cp >= 300 and result == "0") else 0.0
        has_cascade = any(
            blunder_move_indices[i + 1] - blunder_move_indices[i] <= 5
            for i in range(len(blunder_move_indices) - 1)
        )
        casc_pct = 100.0 if has_cascade else 0.0

        game_r = round(3200.0 - 11.5 * acpl)
        speed_r = round(3200.0 - 575.0 * avg_t)
        aggr_r = round(3200.0 - 255.0 * max(0.0, 10.0 - hunter_idx))
        state_r = round(3200.0 - (14.7 * sliv_pct + 2.25 * casc_pct))
        comb_r = round(0.25 * (game_r + speed_r + aggr_r + state_r))

        pgn_text = " ".join(san_tokens)
        now_ts = int(time.time())
        with closing(self._connect()) as conn:
            self.ensure_table(conn)
            conn.execute(
                """
                INSERT INTO sparring_games (
                    played_at, time_control, stockfish_elo, mode, user_color,
                    result, reason, pgn, moves_count, acpl, avg_time, hunter_index,
                    game_r, speed_r, aggr_r, state_r, comb_r
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now_ts, time_control, int(elo), mode, user_color,
                    result, reason, pgn_text, total_user_moves, acpl, avg_t, hunter_idx,
                    game_r, speed_r, aggr_r, state_r, comb_r,
                ),
            )
            conn.commit()

        return {
            "ok": True,
            "result": result,
            "reason": reason,
            "moves_count": total_user_moves,
            "acpl": acpl,
            "avg_time": avg_t,
            "hunter_index": hunter_idx,
            "game_r": game_r,
            "speed_r": speed_r,
            "aggr_r": aggr_r,
            "state_r": state_r,
            "comb_r": comb_r,
            "d_gs": game_r - speed_r,
            "d_as": aggr_r - state_r,
        }

    def get_history(self, limit: int = 20) -> list[dict[str, Any]]:
        with closing(self._connect()) as conn:
            self.ensure_table(conn)
            rows = conn.execute(
                "SELECT * FROM sparring_games ORDER BY played_at DESC, id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
            return [dict(r) for r in rows]

    @staticmethod
    def _stm_to_cp(sf_res: dict[str, Any]) -> int:
        if sf_res.get("stm_mate") is not None:
            m = int(sf_res["stm_mate"])
            return (10000 - abs(m) * 15) if m > 0 else (-10000 + abs(m) * 15)
        return int(sf_res.get("stm_cp") or 0)