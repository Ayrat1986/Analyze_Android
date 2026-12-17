# ============================================================
# analysis/openings/advice.py — Диагнозы и резюме (v29.2)
# Без обрыва ходов по символам, единая шкала Очки%
# ============================================================
from .common import _uci_to_san


def get_main_issue(r) -> str:
    """Короткий диагноз в 1 фразу для верхней сводной таблицы."""
    total = r.get("total", 0)
    sliv = r.get("sliv") or (0, 0)
    sliv_pct = (sliv[1] / sliv[0] * 100) if sliv[0] else 0
    to_pct = r.get("timeout_pct", 0)

    if sliv[0] >= 5 and sliv_pct >= 45:
        return f"Слив перевеса +3.0 ({sliv_pct:.0f}%)"

    if total >= 10 and to_pct >= 45:
        return f"Цейтнот и просрочки ({to_pct:.0f}%)"

    if r.get("acpl_end", 0) >= 60 and r["acpl_end"] > r.get("acpl_mid", 0) + 8:
        return f"Провал в эндшпиле (ACPL {r['acpl_end']:.0f})"

    if r.get("by_color") and len(r["by_color"]) == 2:
        colors = {c[0]: c for c in r["by_color"]}
        if "Белые" in colors and "Чёрные" in colors:
            w_cnt, b_cnt = colors["Белые"][1], colors["Чёрные"][1]
            if w_cnt >= 5 and b_cnt >= 5:
                w_wr = colors["Белые"][2] / w_cnt * 100
                b_wr = colors["Чёрные"][2] / b_cnt * 100
                if abs(w_wr - b_wr) >= 15:
                    if w_wr > b_wr:
                        return f"Слабо чёрными ({b_wr:.0f}% против {w_wr:.0f}%)"
                    return f"Слабо белыми ({w_wr:.0f}% против {b_wr:.0f}%)"

    for rng, cnt, pts_r, _ in r.get("by_rating", []):
        if rng in ("2600-2700", "2700+") and cnt >= 5:
            wr = (pts_r or 0) / cnt * 100
            if wr < 35:
                return f"Против {rng}: {wr:.0f}% очков ({pts_r or 0:.1f}/{cnt})"

    if r.get("killer_line"):
        line, cnt = r["killer_line"]
        if cnt >= 4:
            san = _uci_to_san(line, max_moves=6, numbered=True)
            return f"Линия-убийца: {san} ({cnt} зевк.)"

    if r.get("acpl_mid", 0) > r.get("acpl_op", 0) + 20:
        return f"Переход в миттельшпиль (ACPL {r['acpl_mid']:.0f})"

    if r.get("winrate", 0) < 45:
        return f"Низкий % очков ({r['winrate']:.1f}%)"

    if r.get("vulnerability_window"):
        worst_win, worst_cnt = max(r["vulnerability_window"], key=lambda x: x[1])
        return f"Зевки в окне {worst_win} ({worst_cnt})"

    return "Стабильный дебют"


def generate_advice(r):
    """Краткий список сигналов по метрикам."""
    advice = []
    if r.get("total", 0) >= 10 and r["acpl_mid"] > r["acpl_op"] + 15:
        advice.append("Проблема — переход в миттельшпиль.")
    if r.get("winrate", 0) < 45:
        advice.append("Очки ниже 45%.")
    if r.get("timeout_pct", 0) > 35:
        advice.append(f"Много просрочек ({r['timeout_pct']:.0f}%).")
    return advice


def build_summary(results):
    """Компактное резюме в конце файла (N >= 20)."""
    lines = ["\n" + "=" * 78, " 📋 ИТОГОВАЯ ВЫЖИМКА (выборка N ≥ 20)", "=" * 78]

    reliable = [r for r in results if r.get("total", 0) >= 20]
    if len(reliable) < 3:
        reliable = [r for r in results if r.get("total", 0) >= 10] or results

    best = sorted(reliable, key=lambda x: -x["winrate"])[:3]
    worst = sorted(reliable, key=lambda x: x["winrate"])[:3]

    sliv_sorted = [r for r in reliable if r.get("sliv") and r["sliv"][0] >= 5]
    sliv_sorted.sort(key=lambda x: -(x["sliv"][1] or 0) / x["sliv"][0])

    lines.append("✅ Лучшие (Очки%): " + " | ".join(
        f"{r['eco']} {r['winrate']:.1f}% ({r['total']}п)" for r in best
    ))
    lines.append("❌ Худшие (Очки%): " + " | ".join(
        f"{r['eco']} {r['winrate']:.1f}% ({r['total']}п)" for r in worst
    ))
    if sliv_sorted:
        lines.append("💸 Слив +3.0:     " + " | ".join(
            f"{r['eco']} {(r['sliv'][1] or 0)/r['sliv'][0]*100:.0f}% ({r['sliv'][1]}/{r['sliv'][0]})"
            for r in sliv_sorted[:3]
        ))
    lines.append("=" * 78)
    return "\n".join(lines)