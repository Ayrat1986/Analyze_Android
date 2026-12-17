# ============================================================
# analysis/openings/anatomy.py — Анатомия дебютов (v29.1)
# ============================================================
import os
import sys
import sqlite3
from collections import defaultdict

import _common
from analysis.common import report_context

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import _uci_to_san

DB_FILE = str(_common.BASE_DIR / "data" / "chess.db")


def report_line_anatomy():
    conn = sqlite3.connect(DB_FILE)
    cur = conn.cursor()

    cur.execute("""
        SELECT opening, opening_line, won, draw, acpl, acpl_middlegame, opp_rating
        FROM games
        WHERE is_lag=0 AND is_cheater=0 AND opening_line IS NOT NULL AND opening_line != ''
    """)
    rows = cur.fetchall()

    with report_context("line_anatomy") as w:
        w.w_separator(title="АНАТОМИЯ ДЕБЮТОВ ПО ЛИНИЯМ (первые 6 ходов)")

        if not rows:
            w.w("⚠️ Нет данных opening_line.")
            conn.close()
            return

        lines = defaultdict(lambda: {
            "opening": "",
            "n": 0,
            "w": 0,
            "d": 0,
            "acpl_sum": 0,
            "acpl_mid_sum": 0,
            "opp_sum": 0,
            "prefix": "",
        })

        for opening, line, won, draw, acpl, acpl_mid, opp_rating in rows:
            parts = line.split()
            if len(parts) < 6:
                continue
            key = " ".join(parts[:12])
            d = lines[key]
            d["opening"] = (opening or "Unknown").strip()
            d["prefix"] = key
            d["n"] += 1
            if won:
                d["w"] += 1
            if draw:
                d["d"] += 1
            d["acpl_sum"] += acpl or 0
            d["acpl_mid_sum"] += acpl_mid or 0
            d["opp_sum"] += opp_rating or 0

        filtered = []
        for _, d in lines.items():
            if d["n"] >= 3:
                winrate = (d["w"] + 0.5 * d["d"]) / d["n"] * 100
                perf = (d["opp_sum"] / d["n"]) + (winrate / 100 - 0.5) * 800
                filtered.append({
                    "opening": d["opening"],
                    "prefix": d["prefix"],
                    "n": d["n"],
                    "winrate": winrate,
                    "acpl": d["acpl_sum"] / d["n"],
                    "acpl_mid": d["acpl_mid_sum"] / d["n"],
                    "perf": perf,
                })

        if not filtered:
            w.w("⚠️ Нет линий с n >= 3 после группировки.")
            conn.close()
            return

        best = sorted(
            [l for l in filtered if l["winrate"] >= 60 and l["n"] >= 5],
            key=lambda x: (-x["winrate"], -x["n"]),
        )[:10]
        worst = sorted(
            [l for l in filtered if l["winrate"] <= 40 and l["n"] >= 5],
            key=lambda x: (x["winrate"], -x["n"]),
        )[:10]

        w.w(f"Всего веток (n >= 3): {len(filtered)} | Показаны ветки с n >= 5")
        w.w()

        for title, bucket in [
            ("📈 ЛИНИИ-КОЗЫРИ (очки >= 60%, n >= 5):", best),
            ("📉 ЛИНИИ-УБИЙЦЫ (очки <= 40%, n >= 5):", worst),
        ]:
            w.w(title)
            if not bucket:
                w.w("  ⚠️ Нет подходящих линий.")
                w.w()
                continue
            for l in bucket:
                san_fmt = _uci_to_san(l["prefix"], max_moves=12, numbered=True)
                op_short = l["opening"][:32].strip()
                w.w(
                    f"  {san_fmt:<42} | {l['n']:>2}п, {l['winrate']:>4.0f}%, "
                    f"ACPL {l['acpl']:.0f}/{l['acpl_mid']:.0f}, Perf {l['perf']:.0f} ({op_short})"
                )
            w.w()

    conn.close()