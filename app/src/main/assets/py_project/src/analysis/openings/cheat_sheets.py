# ============================================================
# analysis/openings/cheat_sheets.py — Шпаргалки по дебютам (v29.2)
# Склейка транспозиций через board.epd(), глубина 4–5 ходов (n >= 3),
# индивидуальный фокус по паттернам ошибок и рейтингу соперников.
# ============================================================
import re
from collections import Counter, defaultdict
from datetime import datetime
import chess

from analysis.common import _conn, report_context
from .common import PLAYER, _parse_plies, _format_san_moves

PATTERN_LABELS = {
    "lost_piece": "частые зевки фигур",
    "allowed_opponent_mate": "зевки матовых атак соперника",
    "lost_queen": "потери ферзя",
    "fork_heavy": "пропуск двойных ударов/вилок",
}


def _collect_color_branches(game_rows, target_plies=10, min_games=3):
    """Группирует партии по позиции board.epd() на глубине target_plies полуходов."""
    pos_map = defaultdict(lambda: {"n": 0, "pts": 0.0, "acpl": 0.0, "seqs": Counter()})

    for won, draw, g_acpl, ol in game_rows:
        moves = _parse_plies(ol, max_moves=target_plies)
        if len(moves) < target_plies:
            continue
        board = chess.Board()
        for m in moves:
            board.push(m)
        epd = board.epd()
        san_seq = _format_san_moves(moves, numbered=True)

        d = pos_map[epd]
        d["n"] += 1
        d["pts"] += 1.0 if won else (0.5 if draw else 0.0)
        d["acpl"] += g_acpl or 0
        d["seqs"][san_seq] += 1

    branches = []
    for _, d in pos_map.items():
        if d["n"] >= min_games:
            canonical = d["seqs"].most_common(1)[0][0]
            branches.append({
                "line": canonical,
                "n": d["n"],
                "pts": d["pts"],
                "acpl": d["acpl"] / d["n"],
                "transp": len(d["seqs"]),
            })
    branches.sort(key=lambda x: (-x["n"], -x["pts"]))
    return branches[:3]


def report_opening_cheat_sheets():
    conn = _conn()
    cur = conn.cursor()

    base_targets = ["D00", "D02", "D10"]
    cur.execute("""
        SELECT substr(eco, 1, 3) AS eco3,
               COUNT(*) AS n,
               SUM(CASE WHEN won=1 THEN 1.0 WHEN draw=1 THEN 0.5 ELSE 0.0 END) / COUNT(*) * 100 AS wr
        FROM games
        WHERE is_lag=0 AND is_cheater=0 AND eco IS NOT NULL AND eco != ''
        GROUP BY eco3
        HAVING n >= 20
        ORDER BY wr ASC
        LIMIT 4
    """)
    for eco3, _, _ in cur.fetchall():
        if eco3 and eco3 not in base_targets:
            base_targets.append(eco3)

    with report_context("opening_cheat_sheets") as w:
        w.w_separator(title=f"🧠 ШПАРГАЛКИ ПО ПРОБЛЕМНЫМ ДЕБЮТАМ ({', '.join(base_targets)})")
        w.w(f"Сформировано: {datetime.now().strftime('%Y-%m-%d %H:%M')} | Цель: первые 4–5 ходов на автомате (выборка ≥ 3п)")
        w.w("")

        for eco in base_targets:
            cur.execute("""
                SELECT opening, COUNT(*) AS cnt
                FROM games
                WHERE is_lag=0 AND is_cheater=0 AND substr(eco, 1, 3) = ? AND opening IS NOT NULL
                GROUP BY opening ORDER BY cnt DESC LIMIT 1
            """, (eco,))
            op_row = cur.fetchone()
            raw_name = op_row[0] if op_row and op_row[0] else eco
            # Убираем дублирующий префикс кода ECO в названии (например "D00 Queens Pawn..." -> "Queens Pawn...")
            op_name = re.sub(rf"^{re.escape(eco)}\s*[-—:]?\s*", "", raw_name).strip() or eco

            cur.execute("""
                SELECT COUNT(*), SUM(won), SUM(draw), AVG(acpl), AVG(my_rating), AVG(opp_rating),
                       SUM(CASE WHEN reason='просрочка' THEN 1 ELSE 0 END)
                FROM games
                WHERE is_lag=0 AND is_cheater=0 AND substr(eco, 1, 3) = ?
            """, (eco,))
            n, wins, draws, acpl, my_r, opp_r, timeouts = cur.fetchone()

            if not n or n < 5:
                continue

            wins = wins or 0
            draws = draws or 0
            timeouts = timeouts or 0
            score = (wins + 0.5 * draws) / n * 100
            timeout_pct = timeouts / n * 100

            w.w(
                f"=== {eco} — {op_name} | {n}п | Очки: {score:.1f}% | "
                f"ACPL: {acpl or 0:.0f} | Флаги: {timeout_pct:.0f}% (рейт {my_r or 0:.0f} vs {opp_r or 0:.0f}) ==="
            )

            # Пиковые ходы зевков
            cur.execute("""
                SELECT b.move_num, COUNT(*), AVG(MIN(b.loss_cp, 1000))
                FROM blunders b JOIN games g ON g.url = b.game_url
                WHERE substr(g.eco, 1, 3) = ?
                  AND g.is_lag=0 AND g.is_cheater=0
                  AND b.is_my_blunder = 1 AND b.is_berserk = 0 AND b.is_instant = 0
                GROUP BY b.move_num
                ORDER BY COUNT(*) DESC
                LIMIT 4
            """, (eco,))
            blunders = cur.fetchall()
            if blunders:
                b_str = " | ".join(
                    f"ход {mn} ({cnt}x, -{loss:.0f} CP)" for mn, cnt, loss in blunders
                )
                w.w(f"• Пик зевков: {b_str}")

            # Цельные ветки на 4–5 ходов со склейкой транспозиций (min_games=3)
            cur.execute("""
                SELECT white, won, draw, acpl, opening_line
                FROM games
                WHERE is_lag=0 AND is_cheater=0
                  AND substr(eco, 1, 3) = ? AND opening_line IS NOT NULL AND opening_line != ''
            """, (eco,))
            by_color_rows = {"white": [], "black": []}
            for white, won, draw, g_acpl, ol in cur.fetchall():
                c_key = "white" if (white or "").strip().lower() == PLAYER.strip().lower() else "black"
                by_color_rows[c_key].append((won, draw, g_acpl, ol))

            for c_key, label in [("white", "Б"), ("black", "Ч")]:
                rows_c = by_color_rows[c_key]
                if len(rows_c) < 5:
                    continue
                # Сначала пробуем глубину 5 полных ходов (10 полуходов), при нехватке данных — 4 хода (8 полуходов)
                branches = _collect_color_branches(rows_c, target_plies=10, min_games=3)
                if len(branches) < 2:
                    branches = _collect_color_branches(rows_c, target_plies=8, min_games=3)
                if branches:
                    w.w(f"• Основные ветки [{label}] ({len(rows_c)}п):")
                    for b in branches:
                        wr_l = b["pts"] / b["n"] * 100
                        tr_tag = f" [+{b['transp'] - 1} тр.]" if b["transp"] > 1 else ""
                        w.w(
                            f"  - {b['line']:<36} | {b['n']:>2}п, {wr_l:>4.0f}%, ACPL {b['acpl']:.0f}{tr_tag}"
                        )

            # Главный паттерн ошибок для индивидуального фокуса
            cur.execute("""
                SELECT b.pattern_tag, COUNT(*),
                       100.0 * SUM(CASE WHEN g.won=1 THEN 1.0 WHEN g.draw=1 THEN 0.5 ELSE 0.0 END) / COUNT(*)
                FROM blunders b JOIN games g ON g.url = b.game_url
                WHERE substr(g.eco, 1, 3) = ? AND g.is_lag=0 AND g.is_cheater=0
                  AND b.is_my_blunder = 1 AND b.pattern_tag IN ('lost_piece', 'allowed_opponent_mate', 'lost_queen', 'fork_heavy')
                GROUP BY b.pattern_tag
                ORDER BY COUNT(*) DESC
                LIMIT 1
            """, (eco,))
            top_pat = cur.fetchone()

            # Самый провальный диапазон рейтинга (N >= 5)
            cur.execute("""
                SELECT
                    CASE
                        WHEN opp_rating < 2500 THEN '<2500'
                        WHEN opp_rating < 2600 THEN '2500-2600'
                        WHEN opp_rating < 2700 THEN '2600-2700'
                        ELSE '2700+'
                    END as rng,
                    COUNT(*) as cnt,
                    100.0 * SUM(CASE WHEN won=1 THEN 1.0 WHEN draw=1 THEN 0.5 ELSE 0.0 END) / COUNT(*) as wr
                FROM games
                WHERE substr(eco, 1, 3) = ? AND is_lag=0 AND is_cheater=0
                GROUP BY rng
                HAVING cnt >= 5
                ORDER BY wr ASC
                LIMIT 1
            """, (eco,))
            worst_rng = cur.fetchone()

            tips = []
            if blunders:
                tips.append(f"проверка тактики на {blunders[0][0]}-м ходу")
            if timeout_pct > 28:
                tips.append(f"первые 5 ходов по шаблону (<0.6 с/ход, флаги {timeout_pct:.0f}%)")
            if top_pat and top_pat[2] < 50:
                label_pat = PATTERN_LABELS.get(top_pat[0], top_pat[0])
                tips.append(f"{label_pat} ({top_pat[1]}x, очки {top_pat[2]:.0f}%)")
            if worst_rng and worst_rng[2] < 40:
                tips.append(f"провал против {worst_rng[0]} ({worst_rng[2]:.0f}% очков)")
            if tips:
                w.w(f"• Фокус: {'; '.join(tips)}.")
            w.w("")

    conn.close()