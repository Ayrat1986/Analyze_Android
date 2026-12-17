# ============================================================
# analysis/dashboard_index_ext.py — v29.0
# Расширенные сводки для 00_INDEX.txt:
#   • session_trend_extended   — тренд сессии с AvgOpp и Perf
#   • opening_moves_summary    — дебюты по цвету и первым 4 ходам (SAN)
#   • lag_and_timeout_summary  — лаги (мин/макс потерянных сек) и флаги при +3.0
#   • dynamic_today_actions    — динамические рекомендации (синхронизировано с ВЕРДИКТ)
# ============================================================
import json
import re
import statistics
from collections import Counter, defaultdict

from _chess_utils import parse_time_spent
from analysis.common import PLAYER, window_cutoff_ts, window_label
from analysis.dashboard_db import get_conn as _get_conn
from analysis.dashboard_dynamics import last_session_vs_windows
from core.метрики import game_rating, perf_rating

_UCI_TOKEN_RE = re.compile(r"^[a-h][1-8][a-h][1-8][qrbnQRBN]?$")


def _format_plies_to_san(plies: list[str], max_full_moves: int = 4) -> str:
    """Форматирует список полуходов в вид '1.e4 d5 2.exd5 Qxd5 3.Nc3 Qa5 4.d4'."""
    if not plies:
        return "—"

    trimmed = plies[: max_full_moves * 2]

    if any(_UCI_TOKEN_RE.match(t) for t in trimmed):
        try:
            import chess

            board = chess.Board()
            san_plies = []
            for tok in trimmed:
                move = chess.Move.from_uci(tok.lower())
                if move not in board.legal_moves:
                    break
                san_plies.append(board.san(move))
                board.push(move)
            if san_plies:
                trimmed = san_plies
        except Exception:
            pass

    parts = []
    for i in range(0, len(trimmed), 2):
        move_no = i // 2 + 1
        white_m = trimmed[i]
        black_m = trimmed[i + 1] if i + 1 < len(trimmed) else ""
        parts.append(f"{move_no}.{white_m} {black_m}".strip())
    return " ".join(parts)


def _extract_first_moves(opening_line: str, pgn: str, max_full_moves: int = 4) -> str:
    """Извлекает первые N полных ходов в SAN (1.e4 d5 2.exd5 Qxd5 3.Nc3 Qa5 4.d4)."""
    raw = ""
    if pgn:
        lines = [ln.strip() for ln in pgn.splitlines() if ln.strip() and not ln.strip().startswith("[")]
        raw = " ".join(lines)
    if not raw:
        raw = (opening_line or "").strip()
    if not raw:
        return "—"

    cleaned = re.sub(r"\{[^}]*\}", " ", raw)
    cleaned = re.sub(r"\([^)]*\)", " ", cleaned)
    tokens = cleaned.split()

    plies = []
    for tok in tokens:
        if tok in ("1-0", "0-1", "1/2-1/2", "*"):
            break
        if re.match(r"^\d+\.(\.\.)?$", tok):
            continue
        tok = re.sub(r"^\d+\.(\.\.)?", "", tok)
        if not tok:
            continue
        plies.append(tok)
        if len(plies) >= max_full_moves * 2:
            break

    return _format_plies_to_san(plies, max_full_moves=max_full_moves)


def session_trend_extended() -> list[dict]:
    """
    Возвращает тренд последней сессии и окон (2/7/30/90/365)
    с добавлением AvgOpp и Perf.
    """
    base_rows = last_session_vs_windows()
    conn = _get_conn()
    try:
        cur = conn.cursor()
        out = []
        days_map = {
            "2 дня": 2,
            "7 дней": 7,
            "30 дней": 30,
            "90 дней": 90,
            "365 дней": 365,
        }

        for row in base_rows:
            label = row["label"]
            n_games = row.get("games", 0)
            if n_games == 0:
                out.append({**row, "avg_opp": 0, "perf": 0})
                continue

            if label == "Последняя сессия":
                cur.execute(
                    """
                    SELECT opp_rating, won, draw
                    FROM games
                    WHERE is_lag = 0 AND is_cheater = 0
                    ORDER BY end_time DESC
                    LIMIT ?
                    """,
                    (n_games,),
                )
            else:
                days = days_map.get(label)
                if days is not None:
                    cutoff = window_cutoff_ts(days)
                    cur.execute(
                        """
                        SELECT opp_rating, won, draw
                        FROM games
                        WHERE is_lag = 0 AND is_cheater = 0 AND end_time >= ?
                        """,
                        (cutoff,),
                    )
                else:
                    cur.execute(
                        """
                        SELECT opp_rating, won, draw
                        FROM games
                        WHERE is_lag = 0 AND is_cheater = 0
                        ORDER BY end_time DESC
                        LIMIT ?
                        """,
                        (n_games,),
                    )

            recs = cur.fetchall()
            if recs:
                opps = [r[0] for r in recs if r[0]]
                wins = sum(1 for r in recs if r[1] == 1)
                draws = sum(1 for r in recs if r[2] == 1)
                total = len(recs)
                avg_opp = round(sum(opps) / len(opps)) if opps else 0
                perf = round(perf_rating(avg_opp, wins, draws, total)) if avg_opp else 0
            else:
                avg_opp, perf = 0, 0

            out.append({**row, "avg_opp": avg_opp, "perf": perf})
        return out
    finally:
        conn.close()


def opening_moves_summary(days: int = 365, limit: int = 15, min_games: int = 10) -> list[dict]:
    """
    Топ дебютов с разбивкой по цвету ([Б]/[Ч]) и отображением
    первых 4 полных ходов в SAN.
    """
    cutoff = window_cutoff_ts(days)
    player_low = (PLAYER or "").strip().lower()
    conn = _get_conn()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT eco, white, opening_line, pgn, won, draw, acpl, clocks
            FROM games
            WHERE is_lag = 0 AND is_cheater = 0 AND end_time >= ?
              AND eco IS NOT NULL AND eco != ''
            """,
            (cutoff,),
        )
        groups = defaultdict(lambda: {
            "games": 0,
            "wins": 0,
            "draws": 0,
            "acpls": [],
            "times": [],
            "lines": Counter(),
        })

        for eco, white, opening_line, pgn, won, draw, acpl, clocks_raw in cur.fetchall():
            is_white = (white or "").strip().lower() == player_low
            color = "Б" if is_white else "Ч"
            moves_str = _extract_first_moves(opening_line, pgn, max_full_moves=4)
            key = (eco, color)
            g = groups[key]
            g["games"] += 1
            if won == 1:
                g["wins"] += 1
            elif draw == 1:
                g["draws"] += 1
            if acpl and acpl > 0:
                g["acpls"].append(float(acpl))
            if moves_str != "—":
                g["lines"][moves_str] += 1
            if clocks_raw:
                try:
                    clocks = json.loads(clocks_raw)
                    t_list = parse_time_spent(clocks, is_white)
                    if t_list:
                        g["times"].append(sum(t_list) / len(t_list))
                except Exception:
                    pass

        ranked = sorted(groups.items(), key=lambda x: -x[1]["games"])
        result = []
        for (eco, color), g in ranked:
            if g["games"] < min_games:
                continue
            win_pct = round((g["wins"] + 0.5 * g["draws"]) / g["games"] * 100, 1)
            avg_acpl = round(sum(g["acpls"]) / len(g["acpls"]), 1) if g["acpls"] else 0.0
            avg_t = round(sum(g["times"]) / len(g["times"]), 2) if g["times"] else 0.0
            top_line = g["lines"].most_common(1)[0][0] if g["lines"] else "—"
            result.append({
                "eco": eco,
                "color": color,
                "moves": top_line,
                "games": g["games"],
                "win_rate": win_pct,
                "acpl": avg_acpl,
                "gamr": round(game_rating(avg_acpl)) if avg_acpl > 0 else 0,
                "avg_time": avg_t,
            })
            if len(result) >= limit:
                break
        return result
    finally:
        conn.close()


def lag_and_timeout_summary(windows: tuple[int, ...] = (1, 7, 90)) -> list[dict]:
    """
    Сводка по лагам (кол-во игр, Win% без лагов/с лагами, мин/макс потерянных секунд)
    и просрочкам (всего vs при перевесе +3.0 = 300 CP) для выбранных окон.
    """
    player_low = (PLAYER or "").strip().lower()
    conn = _get_conn()
    try:
        cur = conn.cursor()
        out = []
        for days in windows:
            cutoff = window_cutoff_ts(days)
            cur.execute(
                """
                SELECT white, won, draw, is_lag, reason, max_eval_advantage, clocks
                FROM games
                WHERE is_cheater = 0 AND end_time >= ?
                """,
                (cutoff,),
            )
            rows = cur.fetchall()
            total = len(rows)
            if total == 0:
                out.append({
                    "window": window_label(days),
                    "total": 0,
                    "lag_games": 0,
                    "lag_pct": 0.0,
                    "win_no_lag": 0.0,
                    "win_with_lag": 0.0,
                    "min_lost_sec": 0.0,
                    "max_lost_sec": 0.0,
                    "timeouts_total": 0,
                    "timeouts_winning": 0,
                })
                continue

            clean_games = 0
            clean_score = 0.0
            lag_games = 0
            lag_score = 0.0
            lost_per_game = []
            timeouts_total = 0
            timeouts_winning = 0

            for white, won, draw, is_lag, reason, max_adv, clocks_raw in rows:
                is_white = (white or "").strip().lower() == player_low
                score = 1.0 if won == 1 else (0.5 if draw == 1 else 0.0)

                game_lost = 0.0
                has_clock_anomaly = False
                if clocks_raw:
                    try:
                        clocks = json.loads(clocks_raw)
                        times = parse_time_spent(clocks, is_white)
                        if len(times) >= 5:
                            med_t = statistics.median(times)
                            threshold = max(5.0, med_t * 3.0)
                            anomalies = [t for t in times if t > threshold]
                            if anomalies:
                                has_clock_anomaly = True
                                game_lost = sum(max(0.0, t - med_t) for t in anomalies)
                    except Exception:
                        pass

                flagged_lag = (is_lag == 1) or has_clock_anomaly
                if flagged_lag:
                    lag_games += 1
                    lag_score += score
                    if game_lost > 0:
                        lost_per_game.append(game_lost)
                else:
                    clean_games += 1
                    clean_score += score

                r_low = (reason or "").lower()
                is_timeout = (won == 0 and draw == 0) and ("просроч" in r_low or "timeout" in r_low)
                if is_timeout:
                    timeouts_total += 1
                    if (max_adv or 0.0) >= 300:
                        timeouts_winning += 1

            out.append({
                "window": window_label(days),
                "total": total,
                "lag_games": lag_games,
                "lag_pct": round(lag_games / total * 100, 1),
                "win_no_lag": round(clean_score / clean_games * 100, 1) if clean_games else 0.0,
                "win_with_lag": round(lag_score / lag_games * 100, 1) if lag_games else 0.0,
                "min_lost_sec": round(min(lost_per_game), 1) if lost_per_game else 0.0,
                "max_lost_sec": round(max(lost_per_game), 1) if lost_per_game else 0.0,
                "timeouts_total": timeouts_total,
                "timeouts_winning": timeouts_winning,
            })
        return out
    finally:
        conn.close()


def dynamic_today_actions(dynamics: list[dict], lag_stats: list[dict]) -> list[str]:
    """
    Формирует актуальные действия на сегодня на базе свежих метрик
    1д / 2д / 90д (без противоречий с блоком ВЕРДИКТ).
    """
    day1 = next((d for d in dynamics if d.get("window") == "1 день"), None)
    day2 = next((d for d in dynamics if d.get("window") == "2 дня"), None)
    day90 = next((d for d in dynamics if d.get("window") == "90 дней"), None)
    lag1 = next((x for x in lag_stats if x.get("window") == "1 день"), None)

    actions = []
    short = day1 if (day1 and day1.get("games", 0) >= 3) else day2

    if short and day90:
        p90_short = short.get("p90", 0)
        d_gs = short.get("delta_gs", 0)
        d_as = short.get("delta_as", 0)
        aggr_r = short.get("aggr_r", 2530)
        win_short = short.get("win_rate", 0.0)
        acpl_short = short.get("acpl", 0.0)
        acpl_90 = day90.get("acpl", 57.5)
        avg_t_short = short.get("avg_time") or 0.0
        avg_t_90 = day90.get("avg_time") or 1.15

        is_haste = (d_gs < -30) and not (win_short > 55.0 and acpl_short <= acpl_90 + 6.0)
        if p90_short >= 95 or is_haste:
            actions.append(
                f"На ходах 16–25 — микро-пауза 0.2 сек: проверь шахи и коневые вилки (P90 = {p90_short})  → 04_psych_focus.txt"
            )
        elif d_gs > 30:
            if avg_t_short > 0 and avg_t_short <= avg_t_90:
                actions.append(
                    f"Держи текущий ритм ({avg_t_short:.2f} с/ход, ΔGS = {d_gs:+d}): пиковая точность без затягивания → 05_psych_state.txt"
                )
            else:
                actions.append(
                    f"Ускорь дебют и простые ходы: перекос в счёт (ΔGS = {d_gs:+d}, {avg_t_short:.2f} с/ход) жжёт время  → 05_psych_state.txt"
                )

        if d_as > 40 or (lag1 and lag1.get("timeouts_winning", 0) > 0):
            actions.append(
                "При +3.0 — держи темп (не замедляйся в расчёте) и упрощай без зевания флага     → 02_middlegame.txt"
            )
        elif aggr_r < 2500:
            actions.append(
                "Против 2600+ не сжимайся — навязывай темп и инициативу (режим Охотника > 8.0)    → 07_opponents.txt"
            )

    if lag1 and lag1.get("lag_games", 0) > 0:
        actions.append(
            f"Зафиксированы лаги ({lag1['lag_games']} игр, до {lag1['max_lost_sec']:.1f} с) — без премувов на чужой половине → 05_psych_state.txt"
        )

    actions.append(
        "Пауза 3 сек (выдох) после первого зевка — не отыгрывайся на эмоциях                   → 04_psych_focus.txt"
    )
    actions.append(
        "Против aggressive — сушить позицию (менять фигуры, закрывать линии)                  → 07_opponents.txt"
    )

    return actions[:4]