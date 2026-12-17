# ============================================================
# analysis/openings/planner.py — Opening Planner (v29.2)
# Единый расчёт Очки% (won + 0.5*draw), склейка транспозиций
# через board.epd(), по 1 худшему зевку на партию (топ-3).
# ============================================================
import os
import sys
import io
import json
import gzip
import queue
import threading
import sqlite3
import time
from collections import Counter, defaultdict

import chess
import chess.pgn
import chess.engine

import _common

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import PLAYER

DB_FILE = str(_common.BASE_DIR / "data" / "chess.db")
STOCKFISH_PATH = _common.CONFIG.get("stockfish_path", "")
STOCKFISH_CACHE = str(_common.BASE_DIR / "data" / "stockfish_positions_cache.json.gz")
CODEX_RULES_FILE = str(_common.BASE_DIR / "data" / "codex_rules.json")

CACHE_VERSION = "4.9"
NUM_ENGINES = 4
NUM_WORKERS = 2
MAX_RETRIES = 3
USE_STOCKFISH = True

FEN_CACHE = None
ENGINE_POOL = None


# ============================================================
# FEN CACHE
# ============================================================
class FenCache:
    def __init__(self, path=STOCKFISH_CACHE):
        self.path = path
        self.data = {}
        self.lock = threading.Lock()
        self.load()

    def load(self):
        if os.path.exists(self.path):
            try:
                with gzip.open(self.path, "rt", encoding="utf-8") as f:
                    raw = json.load(f)
                if raw.get("version") == CACHE_VERSION:
                    self.data = raw.get("positions", {})
                else:
                    print(f"⚠️ Кэш версии {raw.get('version')} != {CACHE_VERSION} — сброс")
                    self.data = {}
            except Exception:
                self.data = {}
        print(f"📂 FEN-кэш: {len(self.data)} позиций")

    def save(self):
        try:
            with self.lock:
                tmp = self.path + ".tmp"
                with gzip.open(tmp, "wt", encoding="utf-8") as f:
                    json.dump(
                        {"version": CACHE_VERSION, "positions": self.data},
                        f,
                        ensure_ascii=False,
                    )
                os.replace(tmp, self.path)
            print(f"💾 FEN-кэш сохранён: {len(self.data)} позиций")
        except Exception as e:
            print(f"⚠️ Ошибка сохранения: {e}")

    def get(self, fen):
        with self.lock:
            return self.data.get(fen)

    def put(self, fen, best_move):
        with self.lock:
            self.data[fen] = best_move


# ============================================================
# ENGINE POOL
# ============================================================
class EnginePool:
    def __init__(self, size=4):
        self.pool = queue.Queue()
        self.engines = []
        for _ in range(size):
            try:
                eng = chess.engine.SimpleEngine.popen_uci(STOCKFISH_PATH)
                self.pool.put(eng)
                self.engines.append(eng)
            except Exception as e:
                print(f"⚠️ Движок не запустился: {e}")

    def get(self):
        try:
            return self.pool.get(timeout=5)
        except queue.Empty:
            return None

    def put(self, engine):
        if engine is not None:
            self.pool.put(engine)

    def close(self):
        for eng in self.engines:
            try:
                eng.quit()
            except Exception:
                pass


# ============================================================
# STOCKFISH
# ============================================================
def analyze_fen(fen):
    if not ENGINE_POOL:
        return None
    cached = FEN_CACHE.get(fen)
    if cached is not None:
        return cached
    for _ in range(MAX_RETRIES):
        engine = ENGINE_POOL.get()
        if not engine:
            time.sleep(0.5)
            continue
        try:
            board = chess.Board(fen)
            info = engine.analyse(
                board,
                chess.engine.Limit(depth=12, time=30.0),
            )
            if info.get("pv"):
                best = board.san(info["pv"][0])
                FEN_CACHE.put(fen, best)
                return best
        except chess.engine.EngineTerminatedError:
            print("⚠️ Движок умер при анализе FEN")
            time.sleep(1.0)
        except Exception as e:
            print(f"⚠️ Ошибка анализа: {e}")
            time.sleep(0.5)
        finally:
            ENGINE_POOL.put(engine)
    return None


# ============================================================
# CODEX
# ============================================================
def load_codex_rules():
    if not os.path.exists(CODEX_RULES_FILE):
        return []
    try:
        with open(CODEX_RULES_FILE, "r", encoding="utf-8") as f:
            return json.load(f).get("rules", [])
    except Exception:
        return []


# ============================================================
# BAD POSITIONS (по 1 худшему зевку на партию, топ-3)
# ============================================================
def get_bad_positions(conn, eco3, limit=3):
    positions = []
    seen_urls = set()
    cur = conn.cursor()
    cur.execute("""
        SELECT b.move_num, b.move_uci, b.loss_cp,
               b.fen_before, b.best_move_uci,
               g.white, g.black, g.pgn,
               datetime(g.end_time, 'unixepoch', '+3 hours') as dt,
               g.url
        FROM blunders b
        JOIN games g ON g.url = b.game_url
        WHERE substr(g.eco, 1, 3) = ?
          AND b.is_my_blunder = 1
          AND b.is_berserk = 0 AND b.is_instant = 0
          AND g.is_lag=0 AND g.is_cheater=0
          AND (b.move_uci IS NULL OR b.best_move_uci IS NULL OR b.move_uci != b.best_move_uci)
        ORDER BY MIN(b.loss_cp, 1000) DESC, g.end_time DESC
        LIMIT ?
    """, (eco3, limit * 8))

    for move_num, move_uci, loss_cp, fen_db, best_uci_db, white, black, pgn, dt, url in cur.fetchall():
        if len(positions) >= limit:
            break
        if url in seen_urls:
            continue
        try:
            fen_before = fen_db
            best_uci = best_uci_db

            if not fen_before and pgn:
                game = chess.pgn.read_game(io.StringIO(pgn))
                if not game:
                    continue
                player_is_white = (white or "").lower() == PLAYER.lower()
                target_ply = (move_num - 1) * 2 + (0 if player_is_white else 1)
                board = game.board()
                for ply_idx, node in enumerate(game.mainline()):
                    if ply_idx == target_ply:
                        fen_before = board.fen()
                        break
                    board.push(node.move)

            if not fen_before:
                continue

            b_obj = chess.Board(fen_before)
            played_san = None
            if move_uci:
                try:
                    played_san = b_obj.san(chess.Move.from_uci(move_uci))
                    if played_san.endswith("#"):
                        continue
                except Exception:
                    pass

            best_move_san = None
            if best_uci:
                try:
                    best_move_san = b_obj.san(chess.Move.from_uci(best_uci))
                except Exception:
                    best_move_san = best_uci

            if not best_move_san and ENGINE_POOL:
                best_move_san = analyze_fen(fen_before)

            positions.append({
                "fen": fen_before,
                "move_num": move_num,
                "loss_cp": min(int(loss_cp or 0), 1000),
                "played_move": played_san,
                "best_move": best_move_san,
                "url": url,
                "white": white,
                "black": black,
                "date": dt,
            })
            seen_urls.add(url)
        except Exception:
            continue
    return positions


# ============================================================
# OPENING TREE (со склейкой транспозиций через board.epd())
# ============================================================
def build_opening_tree(conn, eco3, player, max_moves=10):
    pos_trees = {
        "white": defaultdict(lambda: {"n": 0, "w": 0.0, "fen": "", "lines": Counter()}),
        "black": defaultdict(lambda: {"n": 0, "w": 0.0, "fen": "", "lines": Counter()}),
    }
    cur = conn.cursor()
    cur.execute("""
        SELECT pgn, won, draw, white FROM games
        WHERE substr(eco, 1, 3) = ? AND pgn IS NOT NULL AND pgn != ''
          AND is_lag=0 AND is_cheater=0
    """, (eco3,))

    for pgn, won, draw, white in cur.fetchall():
        try:
            game = chess.pgn.read_game(io.StringIO(pgn))
            if not game:
                continue
            is_white = (white or "").lower() == player.lower()
            c_key = "white" if is_white else "black"
            pts = 1.0 if won else (0.5 if draw else 0.0)

            board = game.board()
            line = []
            for i, node in enumerate(game.mainline(), 1):
                if i > max_moves:
                    break
                san = board.san(node.move)
                if i % 2 == 1:
                    line.append(f"{(i + 1) // 2}.{san}")
                else:
                    line.append(san)
                move_seq = " ".join(line)
                board.push(node.move)

                epd_key = board.epd()
                node_stat = pos_trees[c_key][epd_key]
                node_stat["n"] += 1
                node_stat["w"] += pts
                node_stat["fen"] = board.fen()
                node_stat["lines"][move_seq] += 1
        except Exception:
            continue

    result_trees = {"white": {}, "black": {}}
    for c_key in ("white", "black"):
        for _, st in pos_trees[c_key].items():
            canonical_line = st["lines"].most_common(1)[0][0]
            result_trees[c_key][canonical_line] = {
                "n": st["n"],
                "w": st["w"],
                "fen": st["fen"],
                "transpositions": len(st["lines"]),
            }
    return result_trees["white"], result_trees["black"]


# ============================================================
# ANALYZE ONE OPENING
# ============================================================
def analyze_opening(eco3, codex_rules=None, style_map=None):
    conn = sqlite3.connect(DB_FILE)
    cur = conn.cursor()
    r = {"eco": eco3}

    try:
        # 1. Базовая статистика (единый расчёт Очки% с учётом ничьих 0.5)
        cur.execute("""
            SELECT COUNT(*), SUM(won), SUM(draw),
                AVG(acpl_opening), AVG(acpl_middlegame), AVG(acpl_endgame), AVG(game_length),
                SUM(CASE WHEN reason='просрочка' THEN 1 ELSE 0 END),
                SUM(CASE WHEN max_eval_advantage >= 300 THEN 1 ELSE 0 END),
                SUM(CASE WHEN max_eval_advantage >= 300 AND won=0 AND draw=0 THEN 1 ELSE 0 END)
            FROM games
            WHERE substr(eco, 1, 3) = ? AND is_lag=0 AND is_cheater=0
        """, (eco3,))
        row = cur.fetchone()
        if not row or not row[0] or row[0] < 5:
            return None

        (total, wins, draws, acpl_op, acpl_mid, acpl_end, avg_len,
         timeouts, sliv_total, sliv_lost) = row

        pts = (wins or 0) + 0.5 * (draws or 0)
        r.update({
            "total": total,
            "wins": wins or 0,
            "draws": draws or 0,
            "winrate": pts / total * 100,
            "acpl_op": acpl_op or 0,
            "acpl_mid": acpl_mid or 0,
            "acpl_end": acpl_end or 0,
            "avg_len": avg_len or 0,
            "timeouts": timeouts or 0,
            "timeout_pct": (timeouts or 0) / total * 100,
            "sliv": (sliv_total or 0, sliv_lost or 0),
        })

        # 2. Eval после дебюта
        cur.execute("""
            SELECT ROUND(AVG(
                CASE WHEN white = ? THEN eval_after_opening ELSE -eval_after_opening END
            ), 1)
            FROM games
            WHERE substr(eco, 1, 3) = ? AND is_lag=0 AND is_cheater=0
        """, (PLAYER, eco3))
        r["eval_after_opening"] = cur.fetchone()[0] or 0

        # 3. Паттерны ошибок (с учётом ничьих в Очки%)
        cur.execute("""
            SELECT b.pattern_tag, COUNT(*),
                   ROUND(100.0 * SUM(CASE WHEN g.won=1 THEN 1.0 WHEN g.draw=1 THEN 0.5 ELSE 0.0 END) / COUNT(*), 1)
            FROM blunders b
            JOIN games g ON g.url = b.game_url
            WHERE substr(g.eco, 1, 3) = ? AND b.is_my_blunder = 1
              AND g.is_lag=0 AND g.is_cheater=0
            GROUP BY b.pattern_tag ORDER BY COUNT(*) DESC
        """, (eco3,))
        r["patterns"] = cur.fetchall()

        # 4. Окно уязвимости
        cur.execute("""
            SELECT
                CASE
                    WHEN b.move_num <= 10 THEN '1-10'
                    WHEN b.move_num <= 15 THEN '11-15'
                    WHEN b.move_num <= 20 THEN '16-20'
                    WHEN b.move_num <= 30 THEN '21-30'
                    ELSE '31+'
                END as window,
                COUNT(*)
            FROM blunders b
            JOIN games g ON g.url = b.game_url
            WHERE substr(g.eco, 1, 3) = ? AND b.is_my_blunder = 1
              AND b.is_berserk = 0 AND b.is_instant = 0
              AND g.is_lag=0 AND g.is_cheater=0
            GROUP BY window
        """, (eco3,))
        r["vulnerability_window"] = cur.fetchall()

        # 5. Линия-убийца
        cur.execute("""
            SELECT g.opening_line, COUNT(*)
            FROM blunders b
            JOIN games g ON g.url = b.game_url
            WHERE substr(g.eco, 1, 3) = ? AND b.is_my_blunder = 1
              AND g.is_lag=0 AND g.is_cheater=0 AND g.opening_line != ''
            GROUP BY g.opening_line ORDER BY COUNT(*) DESC LIMIT 1
        """, (eco3,))
        r["killer_line"] = cur.fetchone()

        # 6. Линия по сливу +3.0
        cur.execute("""
            SELECT opening_line, COUNT(*),
                   SUM(CASE WHEN won=0 AND draw=0 THEN 1 ELSE 0 END)
            FROM games
            WHERE substr(eco, 1, 3) = ? AND max_eval_advantage >= 300
                AND is_lag=0 AND is_cheater=0 AND opening_line != ''
            GROUP BY opening_line HAVING COUNT(*) >= 2
            ORDER BY (CAST(SUM(CASE WHEN won=0 AND draw=0 THEN 1 ELSE 0 END) AS REAL) / COUNT(*)) DESC
            LIMIT 1
        """, (eco3,))
        r["sliv_lines"] = cur.fetchall()

        # 7. По цвету (Очки% с учётом ничьих)
        cur.execute("""
            SELECT
                CASE WHEN white = ? THEN 'Белые' ELSE 'Чёрные' END,
                COUNT(*),
                SUM(CASE WHEN won=1 THEN 1.0 WHEN draw=1 THEN 0.5 ELSE 0.0 END),
                ROUND(AVG(acpl_middlegame))
            FROM games
            WHERE substr(eco, 1, 3) = ? AND is_lag=0 AND is_cheater=0
            GROUP BY 1
        """, (PLAYER, eco3))
        r["by_color"] = cur.fetchall()

        # 8. По рейтингу соперников (Очки% с учётом ничьих)
        cur.execute("""
            SELECT
                CASE
                    WHEN opp_rating < 2400 THEN '<2400'
                    WHEN opp_rating < 2500 THEN '2400-2500'
                    WHEN opp_rating < 2600 THEN '2500-2600'
                    WHEN opp_rating < 2700 THEN '2600-2700'
                    ELSE '2700+'
                END as rng,
                COUNT(*),
                SUM(CASE WHEN won=1 THEN 1.0 WHEN draw=1 THEN 0.5 ELSE 0.0 END),
                ROUND(AVG(acpl_middlegame))
            FROM games
            WHERE substr(eco, 1, 3) = ? AND is_lag=0 AND is_cheater=0
            GROUP BY rng
            ORDER BY CASE rng WHEN '<2400' THEN 1 WHEN '2400-2500' THEN 2
                              WHEN '2500-2600' THEN 3 WHEN '2600-2700' THEN 4 ELSE 5 END
        """, (eco3,))
        r["by_rating"] = cur.fetchall()

        # 9. Деревья вариантов (со склейкой транспозиций)
        r["tree_white"], r["tree_black"] = build_opening_tree(conn, eco3, PLAYER)

        # 10. Топ-3 проблемные позиции (по 1 на партию)
        r["bad_positions"] = get_bad_positions(conn, eco3, limit=3)

        return r
    except Exception as e:
        print(f"❌ Ошибка при анализе {eco3}: {e}")
        return None
    finally:
        conn.close()