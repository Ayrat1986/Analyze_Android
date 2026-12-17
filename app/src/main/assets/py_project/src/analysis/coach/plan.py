# ============================================================
# analysis/coach/plan.py — v29.1
# FIX: Нижнее предупреждение согласовано с behavior_tracker.py
#      и codex_advice.py (стоп после 2 поражений подряд вместо
#      жёсткого лимита 14 партий при стабильной выносливости).
# ============================================================
import os
import sqlite3
from datetime import datetime, timezone, timedelta

import _common

DB_FILE = str(_common.BASE_DIR / "data" / "chess.db")
REPORTS_DIR = str(_common.REPORTS_DIR)


def _conn():
    return sqlite3.connect(DB_FILE)


def _reliability(n, unit="партий"):
    if n < 10:
        return f"наблюдение, N={n} {unit} — недостаточно"
    if n < 30:
        return f"предварительный сигнал, N={n} {unit}"
    return f"рабочий сигнал, N={n} {unit}"


def report_coach_plan_weekly():
    conn = _conn()
    cur = conn.cursor()
    path = os.path.join(REPORTS_DIR, "coach_plan_weekly.txt")

    now = datetime.now(timezone.utc)
    ts_7d = int((now - timedelta(days=7)).timestamp())
    ts_90d = int((now - timedelta(days=90)).timestamp())

    # ACPL деб / мит (90д, все чистые партии)
    cur.execute("""
        SELECT ROUND(AVG(CASE WHEN acpl_opening > 0 THEN acpl_opening END), 1),
               ROUND(AVG(CASE WHEN acpl_middlegame > 0 THEN acpl_middlegame END), 1),
               COUNT(*)
        FROM games WHERE is_lag=0 AND is_cheater=0 AND acpl > 0
          AND end_time >= ?
    """, (ts_90d,))
    op, mid, n_90 = cur.fetchone()
    op, mid, n_90 = op or 0, mid or 0, n_90 or 0

    # ACPL энд (90д, без флагов, только партии с эндшпилем)
    cur.execute("""
        SELECT ROUND(AVG(acpl_endgame), 1), COUNT(*)
        FROM games WHERE is_lag=0 AND is_cheater=0
          AND acpl_endgame > 0 AND timeout_at_move IS NULL
          AND end_time >= ?
    """, (ts_90d,))
    end_90, n_end_90 = cur.fetchone()
    end_90, n_end_90 = end_90 or 0, n_end_90 or 0

    # ACPL энд 7д, все партии с эндшпилем (включая флаги)
    cur.execute("""
        SELECT ROUND(AVG(acpl_endgame), 1), COUNT(*)
        FROM games WHERE is_lag=0 AND is_cheater=0
          AND acpl_endgame > 0
          AND end_time >= ?
    """, (ts_7d,))
    end_7, n_end_7 = cur.fetchone()
    end_7, n_end_7 = end_7 or 0, n_end_7 or 0

    # Momentum (без or 0)
    cur.execute("""
        SELECT ROUND(AVG(momentum_after_blunder), 1)
        FROM games WHERE is_lag=0 AND is_cheater=0 AND momentum_after_blunder IS NOT NULL
    """)
    mom = cur.fetchone()[0]

    # Зевки за 7 дней
    cur.execute("""
        SELECT COUNT(DISTINCT g.url), COUNT(DISTINCT CASE WHEN b.is_my_blunder=1 THEN g.url END)
        FROM games g LEFT JOIN blunders b ON b.game_url = g.url
        WHERE g.is_lag=0 AND g.is_cheater=0 AND g.end_time >= ?
    """, (ts_7d,))
    total_7, blunder_7 = cur.fetchone()
    total_7, blunder_7 = total_7 or 0, blunder_7 or 0
    blunder_rate = (blunder_7 / total_7 * 100) if total_7 else 0

    # Слив +3.0 за последние 50 игр (знаменатель — партии с перевесом >= +3.0)
    cur.execute("""
        SELECT
            COUNT(*),
            SUM(CASE WHEN max_eval_advantage >= 300 THEN 1 ELSE 0 END),
            SUM(CASE WHEN max_eval_advantage >= 300 AND won=0 AND draw=0 THEN 1 ELSE 0 END)
        FROM (
            SELECT max_eval_advantage, won, draw
            FROM games
            WHERE is_lag=0 AND is_cheater=0 AND max_eval_advantage IS NOT NULL
            ORDER BY end_time DESC
            LIMIT 50
        )
    """)
    total_50, adv_50, sliv_50 = cur.fetchone()
    total_50, adv_50, sliv_50 = total_50 or 0, adv_50 or 0, sliv_50 or 0
    sliv_rate = (sliv_50 / adv_50 * 100) if adv_50 else 0
    sliv_rate_all = (sliv_50 / total_50 * 100) if total_50 else 0

    # Слив +3.0 за 90 дней (синхронно с 00_INDEX.txt)
    cur.execute("""
        SELECT
            SUM(CASE WHEN max_eval_advantage >= 300 THEN 1 ELSE 0 END),
            SUM(CASE WHEN max_eval_advantage >= 300 AND won=0 AND draw=0 THEN 1 ELSE 0 END)
        FROM games
        WHERE is_lag=0 AND is_cheater=0 AND end_time >= ? AND max_eval_advantage IS NOT NULL
    """, (ts_90d,))
    adv_90, sliv_90 = cur.fetchone()
    adv_90, sliv_90 = adv_90 or 0, sliv_90 or 0
    sliv_rate_90 = (sliv_90 / adv_90 * 100) if adv_90 else 0

    # Таймауты (90д) с разделением по позиции
    cur.execute("""
        SELECT
            SUM(CASE WHEN won = 0 AND draw = 0 THEN 1 ELSE 0 END) AS t_loss,
            SUM(CASE WHEN won = 1 THEN 1 ELSE 0 END) AS t_win,
            SUM(CASE WHEN won = 0 AND draw = 0 AND max_eval_advantage >= 300 THEN 1 ELSE 0 END) AS t_loss_winning,
            SUM(CASE WHEN won = 1 AND min_eval_advantage <= -300 THEN 1 ELSE 0 END) AS t_win_losing
        FROM games
        WHERE is_lag=0 AND is_cheater=0 AND end_time >= ?
          AND (reason LIKE '%просроч%' OR timeout_at_move IS NOT NULL)
    """, (ts_90d,))
    t_loss, t_win, t_loss_win, t_win_lose = cur.fetchone()
    t_loss, t_win = t_loss or 0, t_win or 0
    t_loss_win, t_win_lose = t_loss_win or 0, t_win_lose or 0

    with open(path, "w", encoding="utf-8") as f:
        def w(line=""):
            f.write(line + "\n")
            print(line)

        w(" ИСХОДНЫЕ (темповые метрики с контекстом):")
        w(f"  ACPL профиль (90д): деб {op:.0f} / мит {mid:.0f} ({_reliability(n_90)}) | "
          f"энд без флагов {end_90:.0f} ({_reliability(n_end_90, 'эндшпилей')})")
        w(f"  ACPL энд (7д, все эндшпили): {end_7:.0f}"
          f"  | {_reliability(n_end_7, 'эндшпилей')} — другое окно, не сравнивать с 90д напрямую")
        w()

        mom_str = f"{mom:.1f} CP" if mom is not None else "нет данных (N=0) — не назначается"
        w(f"  Моментум после зевка: {mom_str}")

        w(f"  Партии с ≥1 критическим зевком (7д):")
        w(f"    {blunder_7}/{total_7} = {blunder_rate:.1f}%  | {_reliability(total_7)}")
        w()
        w(f"  Слив преимущества +3.0:")
        w(f"    за 90 дней:             {sliv_90}/{adv_90} = {sliv_rate_90:.1f}%  | {_reliability(adv_90, 'партий с +3.0')}")
        w(f"    последние 50 (+3.0):    {sliv_50}/{adv_50} = {sliv_rate:.1f}%  | {_reliability(adv_50, 'партий с +3.0')}")
        w(f"    от всех 50 партий:      {sliv_50}/{total_50} = {sliv_rate_all:.1f}%")
        w()
        w(f"  Просрочки (90д):")
        w(f"    Проигрыши по времени: {t_loss} (из них из выигранной позиции: {t_loss_win})")
        w(f"    Победы по времени:    {t_win} (из них из проигранной позиции: {t_win_lose})")
        w()

        w(" ПЛАН НА НЕДЕЛЮ:")
        w("  Д1 — Тактика (2ч): 50 задач на вилки + 20 связок.")

        if op > 60:
            w(f"  Д2 — Дебюты (1ч): ACPL деб {op:.0f} > 60 → 2-3 шаблона.")
        else:
            w(f"  Д2 — Дебюты: ACPL деб {op:.0f} в норме.")

        if mid > 70:
            w(f"  Д3 — Миттельшпиль (2ч): ACPL мит {mid:.0f} > 70 → правило 0.2 сек.")
        else:
            w(f"  Д3 — Миттельшпиль: в норме.")

        if mom is not None and mom > 70:
            w(f"  Д4 — Психология (1ч): моментум {mom:.0f} > 70 → правило 3 секунд.")
        else:
            w(f"  Д4 — Отходчивость в норме.")

        if sliv_rate_90 > 30 or sliv_rate > 30:
            w(f"  Д5 — Слив +3.0 (2ч): {sliv_rate_90:.1f}% за 90д ({sliv_rate:.1f}% за 50 игр) > 30% → 10 позиций на упрощение.")
        else:
            w(f"  Д5 — Слив +3.0 в норме.")

        if end_90 > 80:
            w(f"  Д6 — Эндшпиль (1ч): ACPL энд {end_90:.0f} > 80 → ладейные и пешечные окончания (реализация +1 пешки).")
        else:
            w(f"  Д6 — Эндшпиль в норме.")

        w("  Д7 — Отдых / анализ одной партии.")
        w()
        w(" ⚠️ Правило: после 2 поражений подряд — пауза 5 мин (выносливость стабильна до 30+ партий).")

    conn.close()
    print(f"\n✅ {path}")