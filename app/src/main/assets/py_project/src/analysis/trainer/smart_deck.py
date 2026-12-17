# ============================================================
# analysis/trainer/smart_deck.py (v28.2)
# FIX: Кэппинг loss_cp <= 1000, исключение move_uci==best_move_uci,
#      ротация свежих/актуальных задач вместо застревания на 20000 CP
# ============================================================
import os
import csv
import random
from datetime import datetime, timedelta, timezone
from analysis.common import _conn, REPORTS_DIR, PLAYER

try:
    import chess
    HAVE_CHESS = True
except ImportError:
    HAVE_CHESS = False


def _uci_best_to_san(fen: str, best_uci: str) -> str:
    if not HAVE_CHESS or not fen or not best_uci:
        return best_uci or ""
    try:
        board = chess.Board(fen)
        move = chess.Move.from_uci(best_uci.strip())
        if move in board.legal_moves:
            return board.san(move)
    except Exception:
        pass
    return best_uci


def generate_smart_deck():
    conn = _conn()
    cur = conn.cursor()

    training_dir = os.path.join(REPORTS_DIR, "training")
    os.makedirs(training_dir, exist_ok=True)

    base_filter = """
        g.is_lag=0 AND g.is_cheater=0
        AND b.is_my_blunder=1 AND b.is_berserk=0 AND b.is_instant=0
        AND b.fen_before IS NOT NULL AND b.fen_before != ''
        AND (b.move_uci IS NULL OR b.best_move_uci IS NULL OR b.move_uci != b.best_move_uci)
    """

    # 1. Свежие (7 дней)
    ts_7d = int((datetime.now(timezone.utc) - timedelta(days=7)).timestamp())
    cur.execute(f"""
        SELECT g.url, g.white, g.black, b.move_num, MIN(b.loss_cp, 1000) AS loss_capped,
               b.fen_before, b.best_move_uci, b.pattern_tag, b.ply
        FROM blunders b JOIN games g ON g.url = b.game_url
        WHERE {base_filter}
          AND b.loss_cp >= 150
          AND g.end_time >= ?
        ORDER BY g.end_time DESC, loss_capped DESC
        LIMIT 25
    """, (ts_7d,))
    fresh_pool = cur.fetchall()
    fresh = random.sample(fresh_pool, min(10, len(fresh_pool)))

    # 2. Анти-Агрессор (против сильных > 2450)
    cur.execute(f"""
        SELECT g.url, g.white, g.black, b.move_num, MIN(b.loss_cp, 1000) AS loss_capped,
               b.fen_before, b.best_move_uci, b.pattern_tag, b.ply
        FROM blunders b JOIN games g ON g.url = b.game_url
        WHERE {base_filter}
          AND b.loss_cp >= 200
          AND g.opp_rating > 2450
        ORDER BY g.end_time DESC, loss_capped DESC
        LIMIT 30
    """)
    anti_agg_pool = cur.fetchall()
    anti_agg = random.sample(anti_agg_pool, min(10, len(anti_agg_pool)))

    # 3. Час X (16-25 ход)
    cur.execute(f"""
        SELECT g.url, g.white, g.black, b.move_num, MIN(b.loss_cp, 1000) AS loss_capped,
               b.fen_before, b.best_move_uci, b.pattern_tag, b.ply
        FROM blunders b JOIN games g ON g.url = b.game_url
        WHERE {base_filter}
          AND b.loss_cp >= 200
          AND b.move_num BETWEEN 16 AND 25
        ORDER BY g.end_time DESC, loss_capped DESC
        LIMIT 30
    """)
    hour_x_pool = cur.fetchall()
    hour_x = random.sample(hour_x_pool, min(10, len(hour_x_pool)))

    # Объединяем и удаляем дубликаты по FEN
    all_blunders = fresh + anti_agg + hour_x
    seen_fens = set()
    unique_blunders = []
    for row in all_blunders:
        url, white, black, move_num, loss_cp, fen, best_uci, pattern, ply = row
        if fen in seen_fens:
            continue
        seen_fens.add(fen)
        best_san = _uci_best_to_san(fen, best_uci)
        unique_blunders.append(
            (url, white, black, move_num, int(loss_cp), fen, best_san, pattern, ply)
        )

    csv_path = os.path.join(training_dir, "smart_deck.csv")
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["url", "white", "black", "move_num", "loss_cp", "fen", "best_move", "pattern", "ply"])
        for b in unique_blunders:
            w.writerow(b)

    conn.close()
    print(f"✅ Умная колода: {len(unique_blunders)} позиций ({csv_path})")
    return csv_path