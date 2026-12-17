# ============================================================
# analysis/psych_state/time_target.py (v28.3)
# FIX: Исключение коротких партий (< 31 хода) из расчёта
#      целевого времени эндшпиля (убраны нули 0.00 сек/ход в
#      коротких окнах); добавлен фильтр is_primary(tc).
# ============================================================
import json
import statistics

from analysis.common import report_context, WINDOWS, window_label, window_cutoff_ts
from core.time_control import parse_time_control_strict, is_primary, PRIMARY_BASE_SEC
from .common import _conn, _is_player_white

MIN_ENDGAME_MOVES = 3


def _analyze_game_times(evals_raw, clocks_raw, player_is_white, time_control="60"):
    """
    Возвращает dict: opening, middlegame, endgame (списки затрат времени на ход).
    Использует clocks (остаток времени) напрямую по полуходам игрока.
    """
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

    opening, middlegame, endgame = [], [], []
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
        if move_num <= 10:
            opening.append(time_spent)
        elif move_num <= 30:
            middlegame.append(time_spent)
        else:
            endgame.append(time_spent)

    if not (opening or middlegame or endgame):
        return None

    return {
        "opening": opening,
        "middlegame": middlegame,
        "endgame": endgame,
    }


def report_time_target():
    conn = _conn()
    cur = conn.cursor()

    with report_context("time_target") as w:
        w.w_separator(title="ЦЕЛЕВОЕ ВРЕМЯ НА ХОД")
        w.w("Логика: в лучших 10% партий (по ACPL) у тебя было X сек/ход.")
        w.w("Это и есть целевое время (эндшпиль — только по партиям 31+ ходов).")
        w.w("⚠️ Только 1+0 (bullet). База времени = 60 сек.")
        w.w()

        for days in WINDOWS:
            cutoff = window_cutoff_ts(days)
            cur.execute("""
                SELECT acpl, eval_history, clocks, white, time_control
                FROM games
                WHERE is_lag=0 AND is_cheater=0 AND end_time >= ?
                  AND acpl > 0 AND clocks IS NOT NULL AND clocks != '[]'
            """, (cutoff,))
            rows = cur.fetchall()

            w.w_separator(title=f"ОКНО: {window_label(days)}")
            if not rows:
                w.w("⚠️ Нет данных.")
                w.w()
                continue

            all_data = []
            for acpl, evals_raw, clocks_raw, white, tc in rows:
                if not is_primary(tc):
                    continue
                player_is_white = _is_player_white(white)
                times = _analyze_game_times(evals_raw, clocks_raw, player_is_white, tc)
                if not times:
                    continue
                all_data.append({
                    "acpl": acpl,
                    "opening": times["opening"],
                    "middlegame": times["middlegame"],
                    "endgame": times["endgame"],
                })

            if len(all_data) < 10:
                w.w(f"⚠️ Мало данных ({len(all_data)} партий, нужно 10+).")
                w.w()
                continue

            all_data.sort(key=lambda x: x["acpl"])
            n = len(all_data)
            p10_idx = max(1, int(n * 0.1))
            p40_idx = int(n * 0.4)
            p60_idx = max(p40_idx + 1, int(n * 0.6))
            p90_idx = min(n - 1, int(n * 0.9))

            def _avg_time(data_slice, phase, min_moves=1):
                times = []
                for d in data_slice:
                    if len(d[phase]) >= min_moves:
                        times.extend(d[phase])
                return statistics.mean(times) if times else None

            def _fmt_t(val):
                return f"{val:.2f}" if val is not None else "—"

            p10_slice = all_data[:p10_idx]
            p50_slice = all_data[p40_idx:p60_idx]
            p90_slice = all_data[p90_idx:]

            eg_games = [d for d in all_data if len(d["endgame"]) >= MIN_ENDGAME_MOVES]
            p10_eg_slice = eg_games[:max(1, int(len(eg_games) * 0.1))] if len(eg_games) >= 3 else []

            w.w(f"  {'Группа':<20} {'Дебют':<10} {'Миттельшпиль':<15} {'Эндшпиль':<10}")
            w.w("  " + "-" * 58)

            p10_op = _avg_time(p10_slice, "opening")
            p10_mid = _avg_time(p10_slice, "middlegame")
            p10_end = _avg_time(p10_eg_slice, "endgame", min_moves=MIN_ENDGAME_MOVES)
            w.w(f"  {'P10 (лучшие 10%)':<20} {_fmt_t(p10_op):<10} {_fmt_t(p10_mid):<15} {_fmt_t(p10_end):<10}")

            p50_op = _avg_time(p50_slice, "opening")
            p50_mid = _avg_time(p50_slice, "middlegame")
            p50_end = _avg_time(p50_slice, "endgame", min_moves=MIN_ENDGAME_MOVES)
            w.w(f"  {'P50 (середина)':<20} {_fmt_t(p50_op):<10} {_fmt_t(p50_mid):<15} {_fmt_t(p50_end):<10}")

            p90_op = _avg_time(p90_slice, "opening")
            p90_mid = _avg_time(p90_slice, "middlegame")
            p90_end = _avg_time(p90_slice, "endgame", min_moves=MIN_ENDGAME_MOVES)
            w.w(f"  {'P90 (худшие 10%)':<20} {_fmt_t(p90_op):<10} {_fmt_t(p90_mid):<15} {_fmt_t(p90_end):<10}")
            w.w()

            w.w("  🎯 ЦЕЛЕВОЕ ВРЕМЯ (из лучших 10% партий):")
            w.w(f"     Дебют:        {f'{p10_op:.2f} сек/ход' if p10_op is not None else 'н/д'}")
            w.w(f"     Миттельшпиль: {f'{p10_mid:.2f} сек/ход' if p10_mid is not None else 'н/д'}")
            w.w(
                f"     Эндшпиль:     "
                f"{f'{p10_end:.2f} сек/ход' if p10_end is not None else 'н/д (мало длинных партий)'}"
            )
            w.w()

            current_op = _avg_time(all_data, "opening")
            current_mid = _avg_time(all_data, "middlegame")
            current_end = _avg_time(all_data, "endgame", min_moves=MIN_ENDGAME_MOVES)

            w.w("  📊 СРАВНЕНИЕ (сейчас vs целевое):")
            if current_op is not None and p10_op is not None:
                w.w(f"     Дебют:        {current_op:.2f} → {p10_op:.2f} (Δ {p10_op - current_op:+.2f})")
            if current_mid is not None and p10_mid is not None:
                w.w(f"     Миттельшпиль: {current_mid:.2f} → {p10_mid:.2f} (Δ {p10_mid - current_mid:+.2f})")
            if current_end is not None and p10_end is not None:
                w.w(f"     Эндшпиль:     {current_end:.2f} → {p10_end:.2f} (Δ {p10_end - current_end:+.2f})")
            w.w()

            if p10_mid is not None and current_mid is not None and p10_mid > current_mid:
                w.w("  ⚠️ В миттельшпиле ты играешь БЫСТРЕЕ, чем в лучших партиях.")
                w.w(f"     Цель: замедлиться до {p10_mid:.2f} сек/ход (+{p10_mid - current_mid:.2f} сек).")
            else:
                w.w("  ✅ В миттельшпиле ты играешь медленнее или равно лучшим партиям.")
            w.w()

        # Рейтинговые бакеты (только 90 дней)
        w.w_separator(title="ПО РЕЙТИНГОВЫМ БАКЕТАМ (90 дней)")
        from analysis.common import rating_bucket, RATING_BUCKET_LABELS

        cutoff = window_cutoff_ts(90)
        cur.execute("""
            SELECT acpl, eval_history, clocks, white, opp_rating, time_control
            FROM games
            WHERE is_lag=0 AND is_cheater=0 AND end_time >= ?
              AND acpl > 0 AND clocks IS NOT NULL AND clocks != '[]' AND opp_rating > 0
        """, (cutoff,))
        rows = cur.fetchall()

        by_bucket = {label: {"times": [], "acpls": []} for label in RATING_BUCKET_LABELS}
        for acpl, evals_raw, clocks_raw, white, opp_rating, tc in rows:
            if not is_primary(tc):
                continue
            player_is_white = _is_player_white(white)
            times = _analyze_game_times(evals_raw, clocks_raw, player_is_white, tc)
            if not times:
                continue
            bucket = rating_bucket(opp_rating)
            if bucket in by_bucket:
                by_bucket[bucket]["times"].extend(times["middlegame"])
                by_bucket[bucket]["acpls"].append(acpl)

        w.w(f"  {'Бакет':<15} {'Игр':<6} {'ACPL':<8} {'Ср. время (мит)':<18} {'Вывод'}")
        w.w("  " + "-" * 70)
        for label in RATING_BUCKET_LABELS:
            d = by_bucket[label]
            if len(d["acpls"]) >= 5 and d["times"]:
                avg_acpl = statistics.mean(d["acpls"])
                avg_time = statistics.mean(d["times"])
                if avg_acpl < 70:
                    verdict = "✅ Хорошо (ACPL < 70)"
                elif avg_time < 1.0:
                    verdict = "⚠️ Слишком быстро"
                elif avg_time > 2.0:
                    verdict = "⚠️ Слишком медленно"
                else:
                    verdict = "➡️ Средне"
                w.w(f"  {label:<15} {len(d['acpls']):<6} {avg_acpl:<8.1f} {avg_time:<18.2f} {verdict}")
            else:
                w.w(f"  {label:<15} —      —        —                  нет данных")

    conn.close()