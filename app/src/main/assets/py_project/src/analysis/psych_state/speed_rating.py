# ============================================================
# analysis/psych_state/speed_rating.py (v28.5)
# FIX: Нормализация коэффициентов speed_b / speed_k из ядра
#      (core/метрики.py), исключение подмены шкалы из кэша.
# ============================================================
import json
import statistics
from analysis.common import report_context, WINDOWS, window_label, window_cutoff_ts
from core.time_control import parse_time_control_strict, is_primary, PRIMARY_BASE_SEC
from core.метрики import (
    STOCKFISH_BASE,
    GAMER_PENALTY_K,
    SPEED_PENALTY_K,
    game_rating,
    speed_rating,
    _load_coefs,
)
from .common import _conn, _is_player_white


def _normalized_coefs(coefs: dict = None) -> dict:
    """Возвращает словарь коэффициентов с актуальной шкалой STOCKFISH_BASE / SPEED_PENALTY_K."""
    base = dict(coefs if coefs is not None else (_load_coefs() or {}))
    base["speed_b"] = float(STOCKFISH_BASE)
    base["speed_k"] = -abs(float(SPEED_PENALTY_K))
    return base


def _compute_avg_time(clocks_raw, evals_raw, player_is_white, time_control="60"):
    """Среднее время на ход (общее + по фазам)."""
    try:
        clocks = json.loads(clocks_raw) if isinstance(clocks_raw, str) else (clocks_raw or [])
    except Exception:
        return None
    if not clocks:
        return None

    base_sec, inc_sec, _ = parse_time_control_strict(time_control or "")
    if base_sec is None:
        base_sec = PRIMARY_BASE_SEC
    inc = inc_sec or 0

    times, times_op, times_mid, times_end = [], [], [], []
    start_ply = 0 if player_is_white else 1

    for ply in range(start_ply, len(clocks), 2):
        curr_clock = clocks[ply]
        if curr_clock is None:
            continue
        prev_clock = clocks[ply - 2] if ply >= 2 else base_sec
        if prev_clock is None:
            continue

        time_spent = prev_clock - curr_clock + inc
        if time_spent < 0 or time_spent >= 30:
            continue

        move_num = (ply // 2) + 1
        times.append(time_spent)
        if move_num <= 10:
            times_op.append(time_spent)
        elif move_num <= 30:
            times_mid.append(time_spent)
        else:
            times_end.append(time_spent)

    if not times:
        return None
    return {
        "avg": statistics.mean(times),
        "opening": statistics.mean(times_op) if times_op else 0,
        "middlegame": statistics.mean(times_mid) if times_mid else 0,
        "endgame": statistics.mean(times_end) if times_end else 0,
    }


def _calibrate(conn, days, primary_only: bool = True, coefs: dict = None):
    """Bucket by avg_time → avg my_rating, avg acpl, GameR, SpeedR."""
    coefs = _normalized_coefs(coefs)

    cur = conn.cursor()
    cutoff = window_cutoff_ts(days)
    cur.execute("""
        SELECT clocks, eval_history, white, my_rating, acpl, time_control
        FROM games
        WHERE is_lag=0 AND is_cheater=0 AND end_time >= ?
          AND my_rating > 0 AND acpl > 0
          AND clocks IS NOT NULL AND clocks != '[]'
    """, (cutoff,))

    buckets = {
        "< 0.7":   {"times": [], "ratings": [], "acpls": []},
        "0.7-0.9": {"times": [], "ratings": [], "acpls": []},
        "0.9-1.1": {"times": [], "ratings": [], "acpls": []},
        "1.1-1.3": {"times": [], "ratings": [], "acpls": []},
        "1.3-1.6": {"times": [], "ratings": [], "acpls": []},
        "1.6-2.0": {"times": [], "ratings": [], "acpls": []},
        "> 2.0":   {"times": [], "ratings": [], "acpls": []},
    }

    for clocks_raw, evals_raw, white, my_rating, acpl, tc in cur.fetchall():
        if primary_only and not is_primary(tc):
            continue
        player_is_white = _is_player_white(white)
        t = _compute_avg_time(clocks_raw, evals_raw, player_is_white, tc)
        if not t:
            continue
        avg = t["avg"]
        if avg < 0.7:
            k = "< 0.7"
        elif avg < 0.9:
            k = "0.7-0.9"
        elif avg < 1.1:
            k = "0.9-1.1"
        elif avg < 1.3:
            k = "1.1-1.3"
        elif avg < 1.6:
            k = "1.3-1.6"
        elif avg < 2.0:
            k = "1.6-2.0"
        else:
            k = "> 2.0"

        buckets[k]["times"].append(avg)
        buckets[k]["ratings"].append(my_rating)
        buckets[k]["acpls"].append(acpl)

    result = []
    for label, d in buckets.items():
        if d["ratings"]:
            avg_t = statistics.mean(d["times"])
            avg_r = statistics.mean(d["ratings"])
            avg_a = statistics.mean(d["acpls"])
            gr = game_rating(avg_a)
            sr = speed_rating(avg_t, coefs)
            result.append({
                "label": label,
                "avg_time": avg_t,
                "avg_rating": avg_r,
                "avg_acpl": avg_a,
                "game_r": gr,
                "speed_r": sr,
                "balance_gs": 0.5 * (gr + sr),
                "count": len(d["ratings"]),
            })
    return result


def _linear_fit(calib):
    """Линейная регрессия: rating = b + k × avg_time (совместимость с combined_rating.py)."""
    if len(calib) < 3:
        return None, None
    xs = [r["avg_time"] for r in calib]
    ys = [r["avg_rating"] for r in calib]
    n = len(xs)
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    num = sum((xs[i] - mean_x) * (ys[i] - mean_y) for i in range(n))
    den = sum((xs[i] - mean_x) ** 2 for i in range(n))
    if den <= 0:
        return None, None
    k = num / den
    b = mean_y - k * mean_x
    return k, b


def _find_sweet_spot(calib):
    """Находит реальный рабочий оптимум темпа по корзинам с достаточной выборкой."""
    if not calib:
        return None
    reliable = [r for r in calib if r["count"] >= 15 and r["label"] != "< 0.7"]
    pool = reliable if reliable else calib
    best_real = max(pool, key=lambda r: r["avg_rating"])
    best_gs = max(pool, key=lambda r: r["balance_gs"])
    return best_real, best_gs


def report_speed_rating():
    conn = _conn()
    coefs = _normalized_coefs()
    k_speed = abs(float(coefs["speed_k"]))

    with report_context("speed_rating") as w:
        w.w_separator(title="SPEED RATING (скорость хода → рейтинг)")
        w.w(f"Единая шкала ядра (core/метрики.py, потолок {STOCKFISH_BASE:.0f}):")
        w.w(f"  GameR  = {STOCKFISH_BASE:.0f} - {GAMER_PENALTY_K:.1f} × ACPL")
        w.w(f"  SpeedR = {STOCKFISH_BASE:.0f} - {k_speed:.0f} × avg_time")
        w.w("⚠️ Сверхбыстрый темп (< 0.7 с) повышает SpeedR, но обрушивает точность (GameR).")
        w.w("   Реальный оптимум — зона максимума Ср. рейтинга и баланса Ср.(G,S).")
        w.w()

        for days in WINDOWS:
            w.w_separator(title=f"ОКНО: {window_label(days)}")
            calib = _calibrate(conn, days, primary_only=True, coefs=coefs)
            if not calib:
                w.w("⚠️ Нет данных.")
                w.w()
                continue

            w.w(
                f"  {'Время/ход':<10} {'Игр':<6} {'Ср.рейт':<9} "
                f"{'ACPL':<7} {'GameR':<7} {'SpeedR':<8} {'Ср.(G,S)':<8}"
            )
            w.w("  " + "-" * 62)
            for row in calib:
                w.w(
                    f"  {row['label']:<10} {row['count']:<6} "
                    f"{row['avg_rating']:<9.0f} {row['avg_acpl']:<7.1f} "
                    f"{row['game_r']:<7.0f} {row['speed_r']:<8.0f} {row['balance_gs']:<8.0f}"
                )
            w.w()

            sweet = _find_sweet_spot(calib)
            if sweet:
                best_real, best_gs = sweet
                w.w(
                    f"  🎯 Рабочий оптимум по факту: {best_real['label']} сек/ход "
                    f"(ср. темп {best_real['avg_time']:.2f} с → Ср. рейтинг {best_real['avg_rating']:.0f}, "
                    f"ACPL {best_real['avg_acpl']:.1f}, игр: {best_real['count']})"
                )
                if best_gs["label"] != best_real["label"]:
                    w.w(
                        f"  ⚖️ Максимум баланса GameR+SpeedR: {best_gs['label']} сек/ход "
                        f"(Ср.(G,S) = {best_gs['balance_gs']:.0f}, ACPL {best_gs['avg_acpl']:.1f})"
                    )
            w.w()

        w.w_separator(title="КАК ИСПОЛЬЗОВАТЬ")
        w.w("1. Держи базовый темп в зоне 'Рабочего оптимума по факту' (обычно 0.9–1.3 сек/ход).")
        w.w("2. Не разгоняйся быстрее 0.7 сек/ход без форсированных ходов — там ACPL резко растёт.")
        w.w("3. При перевесе >= +3.0 не замедляйся выше 1.3 сек/ход — иначе сгорит запас часов.")
        w.w("4. Цель: SpeedR ≈ GameR в диапазоне 2550–2650+.")

    conn.close()