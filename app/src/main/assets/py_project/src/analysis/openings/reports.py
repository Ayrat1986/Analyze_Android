# ============================================================
# analysis/openings/reports.py — Сводка репертуара (v29.0)
# Учёт ничьих (0.5) в проценте очков + вывод среднего ACPL
# ============================================================
import os
import sys
import sqlite3
from collections import defaultdict

import _common
from analysis.common import report_context

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import PLAYER, _uci_to_san

DB_FILE = str(_common.BASE_DIR / "data" / "chess.db")


def _conn():
    return sqlite3.connect(DB_FILE)


def report_repertoire():
    conn = _conn()
    cur = conn.cursor()
    cur.execute("""
        SELECT white, won, draw, acpl, eco, opening_line FROM games
        WHERE is_lag=0 AND is_cheater=0 AND opening_line != ''
    """)
    rows = cur.fetchall()

    by_color = {
        "white": defaultdict(lambda: {"n": 0, "pts": 0.0, "acpl": 0.0}),
        "black": defaultdict(lambda: {"n": 0, "pts": 0.0, "acpl": 0.0}),
    }
    lines = {
        "white": defaultdict(lambda: {"n": 0, "pts": 0.0, "acpl": 0.0}),
        "black": defaultdict(lambda: {"n": 0, "pts": 0.0, "acpl": 0.0}),
    }

    for white, won, draw, acpl, eco, ol in rows:
        piw = (white or "").strip().lower() == PLAYER.strip().lower()
        color = "white" if piw else "black"
        pts = 1.0 if won else (0.5 if draw else 0.0)
        g_acpl = acpl or 0

        eco3 = (eco or "?")[:3]
        by_color[color][eco3]["n"] += 1
        by_color[color][eco3]["pts"] += pts
        by_color[color][eco3]["acpl"] += g_acpl

        # Группируем по первым 4 полным ходам (8 полуходов)
        parts = ol.split()[:8]
        if len(parts) >= 4:
            key = " ".join(parts)
            lines[color][key]["n"] += 1
            lines[color][key]["pts"] += pts
            lines[color][key]["acpl"] += g_acpl

    with report_context("opening_repertoire") as w:
        w.w_separator(title="OPENING REPERTOIRE")
        w.w(f"Всего партий с разметкой линий: {len(rows)}")
        w.w()
        for color in ["white", "black"]:
            label = "ЗА БЕЛЫХ" if color == "white" else "ЗА ЧЁРНЫХ"
            w.w(f"♟️ {label}:")
            w.w(f"  {'ECO':<6} {'Партий':>6} {'Очки%':>7} {'ACPL':>6}")
            for eco3, d in sorted(by_color[color].items(), key=lambda x: -x[1]["n"])[:12]:
                if d["n"] >= 3:
                    score_pct = d["pts"] / d["n"] * 100
                    avg_acpl = d["acpl"] / d["n"]
                    w.w(f"  {eco3:<6} {d['n']:>6} {score_pct:>6.1f}% {avg_acpl:>6.0f}")
            w.w()
            w.w("  🔝 ТОП-7 ЛИНИЙ:")
            for ln, d in sorted(lines[color].items(), key=lambda x: -x[1]["n"])[:7]:
                if d["n"] >= 3:
                    san_ln = _uci_to_san(ln, max_moves=8, numbered=True)
                    score_pct = d["pts"] / d["n"] * 100
                    avg_acpl = d["acpl"] / d["n"]
                    w.w(f"    {san_ln:<38} | {d['n']:>4}п, {score_pct:>5.1f}%, ACPL {avg_acpl:.0f}")
            w.w()
    conn.close()