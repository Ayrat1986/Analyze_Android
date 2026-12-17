# ============================================================
# analysis/dashboards/psych_rating.py (v29.0)
# FIX: Перевод верхней карточки 06_psych_rating.txt на 4-факторный
#      CombR = 0.25·(GameR + SpeedR + AggrR + StateR) через
#      full_dynamics() (1-в-1 с 00_INDEX.txt) + 4-факторный фолбэк.
# ============================================================
import json
import sqlite3
import statistics
import _common
from analysis.common import window_cutoff_ts, read_report_file
from analysis.dashboard_helpers import full_dynamics
from core.метрики import (
    CONV_BASELINE,
    CASCADE_BASELINE,
    game_rating,
    speed_rating,
    aggression_rating,
    state_rating,
    combined_rating,
)
from core.time_control import is_primary, parse_time_control_strict, PRIMARY_BASE_SEC

REPORTS = [
    ("bullet_stats_report.txt", "📊 BULLET STATS"),
    ("progress_curve.txt", "📈 PROGRESS CURVE"),
    ("stability.txt", "🎖️ СТАБИЛЬНОСТЬ"),
    ("game_rating_vs_perf.txt", "🚀 GAME RATING vs PERF"),
    ("potential_tracker.txt", "🚀 АНАЛИЗ ПОТЕНЦИАЛА"),
    ("micro_sessions.txt", "⚡ МИКРО-СЕССИИ"),
]

DB_FILE = str(_common.BASE_DIR / "data" / "chess.db")


def get_blade_state(combr: float) -> str:
    if combr >= 2650:
        return "🗡️ Острый Клинок"
    if combr >= 2550:
        return "⚔️ Боевой Клинок"
    if combr >= 2450:
        return "🪵 Тупеющий Клинок"
    if combr >= 2300:
        return "🧱 Тупой Клинок"
    return "💀 Сломанный Клинок"


def _fmt_signed(val: int | float) -> str:
    v = int(round(val))
    return f"{v:+d}" if v != 0 else "0"


def _fallback_4factor_30d(cur, cutoff_30: int) -> dict:
    """Резервный 4-факторный расчёт на случай недоступности full_dynamics()."""
    cur.execute("""
        SELECT ROUND(AVG(acpl), 1), COUNT(*)
        FROM games
        WHERE is_lag=0 AND is_cheater=0 AND end_time >= ? AND acpl > 0
    """, (cutoff_30,))
    acpl_30, n_30 = cur.fetchone()
    acpl_30 = acpl_30 or 0.0
    n_30 = n_30 or 0

    player = (_common.CONFIG.get("player", "") or "").lower()
    cur.execute("""
        SELECT clocks, white, time_control, eval_history
        FROM games
        WHERE is_lag=0 AND is_cheater=0 AND end_time >= ? AND acpl > 0
    """, (cutoff_30,))

    game_times = []
    aggr_scores = []
    for clocks_raw, white, tc, eval_raw in cur.fetchall():
        if is_primary(tc) and clocks_raw and clocks_raw != "[]":
            try:
                clocks = json.loads(clocks_raw)
                base_sec, inc_sec, _ = parse_time_control_strict(tc or "")
                if base_sec is None:
                    base_sec = PRIMARY_BASE_SEC
                inc = inc_sec or 0
                start_ply = 0 if (white or "").lower() == player else 1
                per_game = []
                for ply in range(start_ply, len(clocks), 2):
                    curr_c = clocks[ply]
                    if curr_c is None:
                        continue
                    prev_c = clocks[ply - 2] if ply >= 2 else base_sec
                    if prev_c is None:
                        continue
                    t = prev_c - curr_c + inc
                    if 0 <= t < 30:
                        per_game.append(t)
                if per_game:
                    game_times.append(statistics.mean(per_game))
            except Exception:
                pass

        if eval_raw and eval_raw != "[]":
            try:
                hist = json.loads(eval_raw)
                agg = 0
                prev_ev = None
                for _, ev in hist:
                    if prev_ev is not None and ev - prev_ev >= 50:
                        agg += 1
                    prev_ev = ev
                aggr_scores.append(agg)
            except Exception:
                pass

    avg_time = statistics.mean(game_times) if game_times else 0.0
    avg_aggr = statistics.mean(aggr_scores) if aggr_scores else 0.0

    # Реализация +3.0 (Conv% = 100 - Sliv%)
    cur.execute("""
        SELECT
            SUM(CASE WHEN max_eval_advantage >= 300 THEN 1 ELSE 0 END),
            SUM(CASE WHEN max_eval_advantage >= 300 AND won=0 AND draw=0 THEN 1 ELSE 0 END)
        FROM games
        WHERE is_lag=0 AND is_cheater=0 AND end_time >= ? AND max_eval_advantage IS NOT NULL
    """, (cutoff_30,))
    adv_cnt, sliv_cnt = cur.fetchone()
    if adv_cnt:
        conv_pct = 100.0 - (sliv_cnt or 0) / adv_cnt * 100.0
    else:
        conv_pct = CONV_BASELINE

    # Каскадный тильт (Casc%)
    cur.execute("""
        SELECT COUNT(*)
        FROM blunders b
        JOIN games g ON g.url = b.game_url
        WHERE g.is_lag=0 AND g.is_cheater=0 AND g.end_time >= ?
          AND b.is_my_blunder=1 AND b.is_berserk=0 AND b.is_instant=0
    """, (cutoff_30,))
    total_blunders = cur.fetchone()[0] or 0

    if total_blunders > 0:
        cur.execute("""
            SELECT COUNT(*) FROM (
                SELECT DISTINCT b2.game_url, b2.move_num
                FROM blunders b1
                JOIN games g ON g.url = b1.game_url
                JOIN blunders b2 ON b1.game_url = b2.game_url
                WHERE g.is_lag=0 AND g.is_cheater=0 AND g.end_time >= ?
                  AND b1.is_my_blunder=1 AND b2.is_my_blunder=1
                  AND b1.is_berserk=0 AND b1.is_instant=0
                  AND b2.is_berserk=0 AND b2.is_instant=0
                  AND b2.move_num > b1.move_num AND (b2.move_num - b1.move_num) <= 5
            )
        """, (cutoff_30,))
        cascades = cur.fetchone()[0] or 0
        cascade_pct = cascades / total_blunders * 100.0
    else:
        cascade_pct = CASCADE_BASELINE

    g_r = game_rating(acpl_30)
    s_r = speed_rating(avg_time)
    aggr_r = aggression_rating(avg_aggr)
    state_r = state_rating(conv_pct, cascade_pct)
    combr = combined_rating(g_r, s_r, aggr_r, state_r)

    return {
        "games": n_30,
        "home": 0,
        "acpl": acpl_30,
        "avg_time": avg_time,
        "gamr": round(g_r),
        "speedr": round(s_r),
        "aggr_r": round(aggr_r),
        "state_r": round(state_r),
        "combined_r": round(combr),
        "delta": 0,
        "delta_gs": round(g_r - s_r),
        "delta_as": round(aggr_r - state_r),
    }


def build_psych_rating(w):
    conn = sqlite3.connect(DB_FILE)
    cur = conn.cursor()

    w.w_separator(title="🧠 РЕЙТИНГ И ПРОГРЕСС")
    w.w("Файл: 06_psych_rating.txt")
    w.w("Источник: 10_psych_rating.py")
    w.w()

    w.w_separator(title="РЕЙТИНГОВЫЕ МЕТРИКИ И СОСТОЯНИЕ")

    cutoff_30 = window_cutoff_ts(30)
    cur.execute("""
        SELECT ROUND(AVG(CASE WHEN acpl_middlegame > 0 THEN acpl_middlegame END), 1),
               ROUND(AVG(momentum_after_blunder), 1)
        FROM games
        WHERE is_lag=0 AND is_cheater=0 AND end_time >= ? AND acpl > 0
    """, (cutoff_30,))
    acpl_mid_30, mom = cur.fetchone()
    acpl_mid_30 = acpl_mid_30 or 0.0

    # Берём 4-факторную динамику из общего хелпера (идентично 00_INDEX.txt)
    try:
        dynamics = full_dynamics() or []
    except Exception:
        dynamics = []

    by_win = {d.get("window"): d for d in dynamics if d.get("games", 0) > 0}
    d30 = by_win.get("30 дней") or _fallback_4factor_30d(cur, cutoff_30)

    g_r = d30.get("gamr", 0)
    s_r = d30.get("speedr", 0)
    aggr_r = d30.get("aggr_r", 0)
    state_r = d30.get("state_r", 0)
    combr = d30.get("combined_r", 0)
    home = d30.get("home", 0)
    delta_home = d30.get("delta", combr - home if home else 0)
    delta_gs = d30.get("delta_gs", g_r - s_r)
    delta_as = d30.get("delta_as", aggr_r - state_r)
    acpl_30 = d30.get("acpl", 0.0)
    avg_time = d30.get("avg_time", 0.0)
    n_30 = d30.get("games", 0)

    blade = get_blade_state(combr)

    w.w(f" 🗡️ ТЕКУЩЕЕ СОСТОЯНИЕ (30 дней, N={n_30}): {blade}")
    w.w(f"    CombR: {combr:.0f} = 0.25·(GameR {g_r:.0f} + SpeedR {s_r:.0f} + AggrR {aggr_r:.0f} + StateR {state_r:.0f})")
    if home:
        w.w(f"    Дом: {home:.0f} | Δ (CombR − Дом): {_fmt_signed(delta_home)}")
    w.w()

    w.w(" 📊 4 КОНТУРА И БАЗОВЫЕ МЕТРИКИ (30 дней):")
    w.w(f"    1) Точность / Мышление (GameR):   {g_r:.0f}  (ACPL {acpl_30:.1f} CP, мит: {acpl_mid_30:.1f})")
    w.w(f"    2) Скорость / Интуиция (SpeedR):  {s_r:.0f}  (AvgT {avg_time:.2f} сек/ход, ΔGS {_fmt_signed(delta_gs)})")
    w.w(f"    3) Агрессия / Ощущения (AggrR):   {aggr_r:.0f}")
    w.w(f"    4) Тильт / Чувства (StateR):      {state_r:.0f}  (ΔAS {_fmt_signed(delta_as)})")

    if mom is not None:
        w.w(f"    Моментум после зевка:             {mom:.1f} CP")
    else:
        w.w("    Моментум после зевка:             нет данных (N=0)")

    # Краткий срез клинка по соседним окнам (7д / 90д)
    extra_windows = []
    for win_label in ("7 дней", "90 дней"):
        dw = by_win.get(win_label)
        if dw and dw.get("combined_r"):
            wc = dw["combined_r"]
            extra_windows.append(f"{win_label}: CombR {wc:.0f} ({get_blade_state(wc)})")
    if extra_windows:
        w.w(f"    Срез окон: {' | '.join(extra_windows)}")
    w.w()

    w.w(" 💡 РАСШИФРОВКА КЛИНКОВ:")
    w.w("    Острый (≥2650): Все процессы на пике.")
    w.w("    Боевой (2550-2649): Рабочий оптимум. Твоя цель.")
    w.w("    Тупеющий (2450-2549): Появление спешки или залипания.")
    w.w("    Тупой (2300-2449): Мысль 'надо играть' вместо 'хочу бить'.")
    w.w("    Сломанный (<2300): Истощение. Рейтинг-партии запрещены.")
    w.w()

    conn.close()

    # Вывод остальных отчётов
    for filename, title in REPORTS:
        w.w_separator(title=f"{title} (из {filename})")
        lines = read_report_file(filename)
        if lines is None:
            w.w(f"⚠️ Файл {filename} не найден")
        elif not lines or (len(lines) == 1 and not lines[0].strip()):
            w.w(f"⚠️ Файл {filename} пуст")
        else:
            for line in lines:
                w.w(line)
        w.w()