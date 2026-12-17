# File: app/src/main/assets/py_project/src/build_ui_data.py
# Version: v30.4
# Date: 2026-12-17

import json
import math
import re
import sqlite3
import statistics
import time
from contextlib import closing
from pathlib import Path
from typing import Any

try:
    from export_ui import export_all
except ImportError:
    export_all = None  # type: ignore

PLAYER_USERNAME = "ayrat_1986"
SESSION_GAP_SEC = 1800  # 30 минут между партиями = единая сессия (v30.1)

WINDOWS_DAYS: dict[str, int | None] = {
    "1d": 1,
    "2d": 2,
    "7d": 7,
    "30d": 30,
    "90d": 90,
    "365d": 365,
}

# Эталон из analysis/dashboard_db.py (v28.1)
_HUNTER_SCALE = 7.8 / 28.0
_SAN_TOKEN_RE = re.compile(
    r"^(?:O-O-O|O-O|[KQRBN]?[a-h]?[1-8]?x?[a-h][1-8](?:=[QRBN])?[+#]?)$"
)
_SQLITE_IN_CHUNK = 900


def _connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn


def _table_cols(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table});").fetchall()}


def _pick_col(cols: set[str], candidates: list[str], default: str = "NULL") -> str:
    for c in candidates:
        if c in cols:
            return c
    return default


def _classify_blade(combr: float) -> str:
    if combr >= 2650:
        return "🗡️ Острый Клинок"
    if combr >= 2550:
        return "⚔️ Боевой Клинок"
    if combr >= 2450:
        return "🪵 Тупеющий Клинок"
    if combr >= 2300:
        return "🧱 Тупой Клинок"
    return "💀 Сломанный Клинок"


def _percentile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    pos = (len(sorted_vals) - 1) * q
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return round(sorted_vals[lo], 1)
    return round(sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo), 1)


def _format_freeze_display(max_freeze: float, max_excess: float) -> str:
    return f"{max_freeze} с (сверх мед. {max_excess} с)"


def _extract_move_times(clocks_raw: Any, is_white: bool, base_sec: float = 60.0) -> list[float]:
    if not clocks_raw:
        return []
    try:
        clocks = json.loads(clocks_raw) if isinstance(clocks_raw, str) else list(clocks_raw)
    except Exception:
        return []
    if not isinstance(clocks, list) or len(clocks) < 2:
        return []
    start_idx = 0 if is_white else 1
    times: list[float] = []
    prev_clock = base_sec
    for idx in range(start_idx, len(clocks), 2):
        try:
            cur = float(clocks[idx])
        except (TypeError, ValueError):
            continue
        times.append(max(0.0, prev_clock - cur))
        prev_clock = cur
    return times


def _analyze_game_lags(move_times: list[float], db_is_lag: bool) -> tuple[bool, float, float, float]:
    """Возвращает (has_lag, sum_delay_sec, max_move_time_sec, max_move_excess_over_median_sec)."""
    if not move_times:
        return db_is_lag, 0.0, 0.0, 0.0
    med = statistics.median(move_times)
    thresh = max(5.0, 3.0 * med)
    delays = [t - med for t in move_times if t > thresh]
    max_t = max(move_times)
    max_excess = max(0.0, max_t - med)
    if delays:
        return True, sum(delays), max_t, max_excess
    return db_is_lag, 0.0, max_t, max_excess


def _extract_aggr_pct(pgn_raw: Any, is_white: bool) -> float | None:
    """Парсит PGN 1-в-1 с analysis/dashboard_db.py: строгий фильтр SAN-токенов."""
    if not pgn_raw or not isinstance(pgn_raw, str):
        return None
    body = re.sub(r"\[[^\]]*\]", " ", pgn_raw)
    body = re.sub(r"\{[^}]*\}", " ", body)
    body = re.sub(r"\b\d+\.(?:\.\.)?", " ", body)
    tokens = [t for t in body.split() if _SAN_TOKEN_RE.match(t)]
    my_moves = tokens[0::2] if is_white else tokens[1::2]
    if not my_moves:
        return None
    aggr_moves = sum(1 for m in my_moves if ("x" in m or "+" in m or "#" in m))
    return (aggr_moves / len(my_moves)) * 100.0


def _fetch_blunders_by_game(
    conn: sqlite3.Connection,
    g_urls: list[Any],
    b_cols: set[str],
) -> dict[Any, list[tuple[int, str, int]]]:
    if not b_cols or not g_urls:
        return {}
    b_url_col = _pick_col(b_cols, ["game_url", "url"])
    ply_col = _pick_col(b_cols, ["move_num", "ply", "move_number"], "0")
    tag_col = _pick_col(b_cols, ["pattern_tag", "tag"], "'blunder'")
    berserk_col = "COALESCE(is_berserk, 0)" if "is_berserk" in b_cols else "0"
    my_b_filter = "AND is_my_blunder = 1" if "is_my_blunder" in b_cols else ""

    by_game: dict[Any, list[tuple[int, str, int]]] = {}
    unique_urls = list(dict.fromkeys(g_urls))
    for i in range(0, len(unique_urls), _SQLITE_IN_CHUNK):
        chunk = unique_urls[i : i + _SQLITE_IN_CHUNK]
        placeholders = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"SELECT {b_url_col} AS g_url, {ply_col} AS move_no, {tag_col} AS tag, "
            f"{berserk_col} AS is_berserk "
            f"FROM blunders WHERE {b_url_col} IN ({placeholders}) {my_b_filter} "
            f"ORDER BY {ply_col} ASC",
            chunk,
        ).fetchall()
        for b in rows:
            by_game.setdefault(b["g_url"], []).append(
                (int(b["move_no"] or 0), str(b["tag"] or "blunder"), int(b["is_berserk"] or 0))
            )
    return by_game


def _compute_subset_metrics(
    subset: list[dict[str, Any]],
    cur_rating: int,
    blunders_by_game_all: dict[Any, list[tuple[int, str, int]]],
) -> dict[str, Any]:
    n_games = len(subset)
    if n_games == 0:
        return {
            "n_games": 0,
            "kpi": {},
            "contours": {},
            "acpl_band": {},
            "middlegame": {},
            "psychology": {},
            "avg_move_time": 0.0,
            "timeout_count": 0,
            "timeout_plus3_count": 0,
            "timeout_pct": 0.0,
            "plus3_games_count": 0,
        }

    ratings = [g["my_rating"] for g in subset]
    opps = [g["opp_rating"] for g in subset]
    scores = [g["score"] for g in subset]
    acpls_all = [g["acpl"] for g in subset if g["acpl"] is not None]
    acpls_pos = sorted(a for a in acpls_all if a > 0)

    home_rating = round(sum(ratings) / n_games)
    avg_opp = sum(opps) / n_games
    win_rate = sum(scores) / n_games
    perf = round(avg_opp + 800.0 * (win_rate - 0.5))

    p10 = _percentile(acpls_pos, 0.10)
    p50 = _percentile(acpls_pos, 0.50)
    p90 = _percentile(acpls_pos, 0.90)
    avg_acpl_raw = (sum(acpls_all) / len(acpls_all)) if acpls_all else 57.7
    avg_acpl = round(avg_acpl_raw, 1)
    std_acpl = round(statistics.pstdev(acpls_pos), 1) if len(acpls_pos) > 1 else 0.0

    plus3_games = [g for g in subset if g["had_plus3"]]
    sliv_plus3 = [g for g in plus3_games if g["score"] == 0.0]
    sliv_plus3_pct_raw = (100.0 * len(sliv_plus3) / len(plus3_games)) if plus3_games else 34.8
    sliv_plus3_pct = round(sliv_plus3_pct_raw, 1)

    subset_timeouts = sum(1 for g in subset if g["is_timeout_loss"])
    subset_timeouts_plus3 = sum(1 for g in subset if g["is_timeout_loss"] and g["had_plus3"])
    subset_timeout_pct = round(100.0 * subset_timeouts / n_games, 1)

    all_t = [t for g in subset for t in g["move_times"]]
    avg_t_raw = (sum(all_t) / len(all_t)) if all_t else 1.16
    avg_t = round(avg_t_raw, 2)

    aggr_vals = [g["aggr_pct"] for g in subset if g["aggr_pct"] is not None]
    if aggr_vals:
        aggr_scores = [v * _HUNTER_SCALE for v in aggr_vals]
        # Совпадает с calc_aggr_score_from_pgn (dashboard_db.py): округление только итога до 2 знаков
        hunter_index = round(statistics.mean(aggr_scores), 2)
        hunter_pct = round(100.0 * sum(1 for a in aggr_scores if a > 8.0) / len(aggr_scores))
    else:
        hunter_index = 7.8
        hunter_pct = 36

    # Фазы и походный разбор миттельшпиля (Час X)
    phase_times: dict[str, list[float]] = {"opening": [], "middlegame": [], "endgame": []}
    step_times: dict[str, list[float]] = {"11-15": [], "16-20": [], "21-25": [], "26-30": []}
    for g in subset:
        for move_idx, dt_val in enumerate(g["move_times"], start=1):
            if move_idx <= 10:
                phase_times["opening"].append(dt_val)
            elif move_idx <= 30:
                phase_times["middlegame"].append(dt_val)
                if move_idx <= 15:
                    step_times["11-15"].append(dt_val)
                elif move_idx <= 20:
                    step_times["16-20"].append(dt_val)
                elif move_idx <= 25:
                    step_times["21-25"].append(dt_val)
                else:
                    step_times["26-30"].append(dt_val)
            else:
                phase_times["endgame"].append(dt_val)

    pattern_counts: dict[str, int] = {}
    bucket_blunders: dict[str, int] = {"11-15": 0, "16-20": 0, "21-25": 0, "26-30": 0}
    first_blunder_moves: list[int] = []
    cascade_pct_raw = 69.3
    all_moves_by_game: dict[Any, list[int]] = {}
    cascade_moves_by_game: dict[Any, list[int]] = {}

    for g in subset:
        g_url = g["game_url"]
        if g_url is None or g_url not in blunders_by_game_all:
            continue
        for m_no, tag, is_berserk in blunders_by_game_all[g_url]:
            pattern_counts[tag] = pattern_counts.get(tag, 0) + 1
            if m_no > 0:
                all_moves_by_game.setdefault(g_url, []).append(m_no)
                if 11 <= m_no <= 15:
                    bucket_blunders["11-15"] += 1
                elif 16 <= m_no <= 20:
                    bucket_blunders["16-20"] += 1
                elif 21 <= m_no <= 25:
                    bucket_blunders["21-25"] += 1
                elif 26 <= m_no <= 30:
                    bucket_blunders["26-30"] += 1
            # Как в dashboard_kpis.py: каскад считается строго по не-берсерк партиям (is_berserk = 0)
            if not is_berserk:
                cascade_moves_by_game.setdefault(g_url, [])
                if m_no > 0:
                    cascade_moves_by_game[g_url].append(m_no)

    for moves_list in all_moves_by_game.values():
        first_blunder_moves.append(min(moves_list))

    if cascade_moves_by_game:
        casc_games = 0
        for moves_list in cascade_moves_by_game.values():
            moves_sorted = sorted(moves_list)
            if any(moves_sorted[i + 1] - moves_sorted[i] <= 5 for i in range(len(moves_sorted) - 1)):
                casc_games += 1
        cascade_pct_raw = 100.0 * casc_games / len(cascade_moves_by_game)
    cascade_pct = round(cascade_pct_raw, 1)

    # Расчёт 4 контуров и CombR от сырых float (без промежуточного округления)
    game_r_raw = 3200.0 - 11.5 * avg_acpl_raw
    speed_r_raw = 3200.0 - 575.0 * avg_t_raw
    aggr_r_raw = 3200.0 - 255.0 * max(0.0, 10.0 - hunter_index)
    state_r_raw = 3200.0 - (14.7 * sliv_plus3_pct_raw + 2.25 * cascade_pct_raw)
    combr_raw = 0.25 * (game_r_raw + speed_r_raw + aggr_r_raw + state_r_raw)

    game_r = round(game_r_raw)
    speed_r = round(speed_r_raw)
    aggr_r = round(aggr_r_raw)
    state_r = round(state_r_raw)
    combr = round(combr_raw)

    bucket_summary = {
        k: {
            "avg_time": round(sum(step_times[k]) / len(step_times[k]), 2) if step_times[k] else 0.0,
            "blunders": bucket_blunders[k],
        }
        for k in ("11-15", "16-20", "21-25", "26-30")
    }
    first_blunder_med = int(statistics.median(first_blunder_moves)) if first_blunder_moves else 18

    return {
        "n_games": n_games,
        "kpi": {
            "rating": cur_rating,
            "home_rating": home_rating,
            "combr": combr,
            "perf": perf,
            "win_pct": round(100.0 * win_rate, 1),
            "acpl_avg": avg_acpl,
            "acpl_median": p50,
            "delta": combr - home_rating,
            "blade": _classify_blade(combr_raw),
        },
        "contours": {
            "game_r": game_r,
            "speed_r": speed_r,
            "aggr_r": aggr_r,
            "state_r": state_r,
            "d_gs": game_r - speed_r,
            "d_as": aggr_r - state_r,
            "hunter_index": hunter_index,
            "hunter_pct": hunter_pct,
        },
        "acpl_band": {"p10": p10, "p50": p50, "p90": p90, "std": std_acpl},
        "middlegame": {
            "buckets": bucket_summary,
            "phases": {
                k: round(sum(v) / len(v), 2) if v else 0.0 for k, v in phase_times.items()
            },
            "first_blunder_median_move": first_blunder_med,
            "sliv_plus3_pct": sliv_plus3_pct,
        },
        "psychology": {
            "patterns": pattern_counts,
            "first_blunder_move": first_blunder_med,
            "cascade_pct": cascade_pct,
        },
        "avg_move_time": avg_t,
        "timeout_count": subset_timeouts,
        "timeout_plus3_count": subset_timeouts_plus3,
        "timeout_pct": subset_timeout_pct,
        "plus3_games_count": len(plus3_games),
    }


def _compute_session_summary(rows_desc: list[dict[str, Any]], now_ts: int) -> dict[str, Any]:
    if not rows_desc:
        return {
            "active": False,
            "idle_min": 999,
            "games": 0,
            "lag_games": 0,
            "lag_pct": 0.0,
            "avg_lag_sec": 0.0,
            "avg_lag_all_sec": 0.0,
            "max_move_freeze_sec": 0.0,
            "max_move_excess_sec": 0.0,
            "max_move_excess_any_sec": 0.0,
            "max_move_freeze_display": _format_freeze_display(0.0, 0.0),
            "timeouts": 0,
            "timeouts_plus3": 0,
            "status": "green",
            "status_text": "🟢 НОРМА: нет недавних партий",
        }

    session_games: list[dict[str, Any]] = [rows_desc[0]]
    for idx in range(1, len(rows_desc)):
        if int(rows_desc[idx - 1]["ts"] or 0) - int(rows_desc[idx]["ts"] or 0) < SESSION_GAP_SEC:
            session_games.append(rows_desc[idx])
        else:
            break

    last_ts = int(session_games[0]["ts"] or now_ts)
    idle_min = max(0, (now_ts - last_ts) // 60)
    is_active = (now_ts - last_ts) < SESSION_GAP_SEC
    n_sess = len(session_games)

    lag_delays = [g["lag_delay"] for g in session_games if g["has_lag"]]
    lag_count = len(lag_delays)
    avg_lag = round(sum(lag_delays) / lag_count, 1) if lag_count else 0.0
    avg_lag_all = round(sum(lag_delays) / n_sess, 1) if n_sess else 0.0

    # Полное время хода и превышение над медианой берутся из одной и той же пиковой партии
    peak_game = max(session_games, key=lambda g: g["max_move_t"], default=None)
    max_freeze = round(peak_game["max_move_t"], 1) if peak_game else 0.0
    max_freeze_excess = round(peak_game["max_move_excess"], 1) if peak_game else 0.0
    max_excess_any = round(max((g["max_move_excess"] for g in session_games), default=0.0), 1)
    max_freeze_display = _format_freeze_display(max_freeze, max_freeze_excess)

    last5_lags = sum(1 for g in session_games[:5] if g["has_lag"])
    timeouts = sum(1 for g in session_games if g["is_timeout_loss"])
    timeouts_plus3 = sum(1 for g in session_games if g["is_timeout_loss"] and g["had_plus3"])

    if avg_lag >= 5.5 or max_freeze >= 4.5 or last5_lags >= 3:
        status = "red"
        status_text = (
            f"🔴 СТОП-ИГРА: критический лаг — ср. {avg_lag} с • пик {max_freeze_display} "
            f"— закрой игру или смени сеть!"
        )
    elif avg_lag >= 3.5 or max_freeze >= 3.0 or last5_lags >= 2:
        status = "yellow"
        status_text = (
            f"🟡 ОСТОРОЖНО: нестабильная сеть — ср. {avg_lag} с • пик {max_freeze_display} "
            f"— убери премувы на чужой половине."
        )
    else:
        status = "green"
        status_text = f"🟢 НОРМА: сеть стабильна — ср. лаг {avg_lag} с • пик {max_freeze_display}."

    return {
        "active": is_active,
        "idle_min": idle_min,
        "games": n_sess,
        "lag_games": lag_count,
        "lag_pct": round(100.0 * lag_count / n_sess, 1) if n_sess else 0.0,
        "avg_lag_sec": avg_lag,
        "avg_lag_all_sec": avg_lag_all,
        "max_move_freeze_sec": max_freeze,
        "max_move_excess_sec": max_freeze_excess,
        "max_move_excess_any_sec": max_excess_any,
        "max_move_freeze_display": max_freeze_display,
        "timeouts": timeouts,
        "timeouts_plus3": timeouts_plus3,
        "status": status,
        "status_text": status_text,
    }


def _compute_window_stats(conn: sqlite3.Connection, days: int | None, now_ts: int) -> dict[str, Any]:
    g_cols = _table_cols(conn, "games")
    b_cols = _table_cols(conn, "blunders")

    ts_col = _pick_col(g_cols, ["end_time", "played_at", "timestamp", "created_at"])
    rating_col = _pick_col(g_cols, ["my_rating", "rating"], "2500")
    opp_col = _pick_col(g_cols, ["opp_rating", "opponent_rating"], "2500")
    acpl_col = _pick_col(g_cols, ["acpl", "my_acpl"], "55")
    term_col = _pick_col(g_cols, ["reason", "termination", "end_reason"], "''")
    url_col = _pick_col(g_cols, ["url", "game_url", "id"], "rowid")
    adv_col = _pick_col(g_cols, ["max_eval_advantage"], "0")
    clocks_col = _pick_col(g_cols, ["clocks"], "NULL")
    pgn_col = _pick_col(g_cols, ["pgn"], "NULL")
    white_col = _pick_col(g_cols, ["white"], "''")

    score_expr = (
        "CASE WHEN won = 1 THEN 1.0 WHEN draw = 1 THEN 0.5 ELSE 0.0 END"
        if ("won" in g_cols and "draw" in g_cols)
        else _pick_col(g_cols, ["my_score", "score"], "0.5")
    )
    cheater_filter = "AND COALESCE(is_cheater, 0) = 0" if "is_cheater" in g_cols else ""
    lag_col = "COALESCE(is_lag, 0)" if "is_lag" in g_cols else "0"

    where_sql = f"1=1 {cheater_filter}"
    params: list[Any] = []
    if days is not None and ts_col != "NULL":
        where_sql += f" AND {ts_col} >= ?"
        params.append(now_ts - days * 86400)

    raw_rows = conn.execute(
        f"""
        SELECT {url_col} AS game_url, {rating_col} AS my_rating, {opp_col} AS opp_rating,
               {score_expr} AS score, {acpl_col} AS acpl, {term_col} AS termination,
               {ts_col} AS ts, {adv_col} AS max_adv, {clocks_col} AS clocks,
               {pgn_col} AS pgn, {white_col} AS white, {lag_col} AS db_is_lag
        FROM games WHERE {where_sql} ORDER BY {ts_col} ASC
        """,
        params,
    ).fetchall()

    if not raw_rows:
        return {
            "n_games": 0,
            "n_games_clean": 0,
            "n_games_all": 0,
            "n_games_lag": 0,
            "clean_is_fallback": False,
            "kpi": {},
            "contours": {},
            "acpl_band": {},
            "middlegame": {},
            "psychology": {},
            "clean": {},
            "all": {},
            "time": {},
            "session": {},
        }

    enriched: list[dict[str, Any]] = []
    for r in raw_rows:
        score = float(r["score"] if r["score"] is not None else 0.5)
        term_str = str(r["termination"] or "").lower()
        is_timeout_loss = score == 0.0 and ("просроч" in term_str or "timeout" in term_str)
        is_white = str(r["white"] or "").strip().lower() == PLAYER_USERNAME
        m_times = _extract_move_times(r["clocks"], is_white)
        has_lag, lag_delay, max_move_t, max_move_excess = _analyze_game_lags(m_times, bool(r["db_is_lag"]))
        enriched.append({
            "game_url": r["game_url"],
            "my_rating": int(r["my_rating"] or 2500),
            "opp_rating": int(r["opp_rating"] or 2500),
            "score": score,
            "acpl": float(r["acpl"]) if r["acpl"] is not None else None,
            "ts": int(r["ts"] or 0),
            "had_plus3": float(r["max_adv"] or 0) >= 300.0,
            "is_timeout_loss": is_timeout_loss,
            "move_times": m_times,
            "has_lag": has_lag,
            "lag_delay": lag_delay,
            "max_move_t": max_move_t,
            "max_move_excess": max_move_excess,
            "aggr_pct": _extract_aggr_pct(r["pgn"], is_white),
        })

    non_lag_games = [g for g in enriched if not g["has_lag"]]
    lag_games = [g for g in enriched if g["has_lag"]]
    clean_is_fallback = len(non_lag_games) == 0
    clean_games = non_lag_games or enriched

    cur_rating = enriched[-1]["my_rating"]
    g_urls_all = [g["game_url"] for g in enriched if g["game_url"] is not None]
    blunders_by_game_all = _fetch_blunders_by_game(conn, g_urls_all, b_cols)

    clean_stats = _compute_subset_metrics(clean_games, cur_rating, blunders_by_game_all)
    all_stats = _compute_subset_metrics(enriched, cur_rating, blunders_by_game_all)

    timeouts_all = sum(1 for g in enriched if g["is_timeout_loss"])
    timeouts_plus3 = sum(1 for g in enriched if g["is_timeout_loss"] and g["had_plus3"])
    timeout_pct = round(100.0 * timeouts_all / len(enriched), 1)

    win_peak_game = max(enriched, key=lambda g: g["max_move_t"], default=None)
    win_max_freeze = round(win_peak_game["max_move_t"], 1) if win_peak_game else 0.0
    win_max_freeze_excess = round(win_peak_game["max_move_excess"], 1) if win_peak_game else 0.0
    win_max_excess_any = round(max((g["max_move_excess"] for g in enriched), default=0.0), 1)
    win_max_freeze_display = _format_freeze_display(win_max_freeze, win_max_freeze_excess)

    return {
        # Верхний уровень сохранён для обратной совместимости с текущим app.js (чистые партии без лагов)
        "n_games": clean_stats["n_games"],
        "n_games_clean": len(non_lag_games),
        "n_games_all": len(enriched),
        "n_games_lag": len(lag_games),
        "clean_is_fallback": clean_is_fallback,
        "kpi": clean_stats["kpi"],
        "contours": clean_stats["contours"],
        "acpl_band": clean_stats["acpl_band"],
        "middlegame": clean_stats["middlegame"],
        "psychology": clean_stats["psychology"],
        # Явные оба среза: без лагов и все партии окна (как в Индексе)
        "clean": clean_stats,
        "all": all_stats,
        "time": {
            "timeout_count": timeouts_all,
            "timeout_plus3_count": timeouts_plus3,
            "timeout_pct": timeout_pct,
            "avg_move_time": clean_stats["avg_move_time"],
            "avg_move_time_all": all_stats["avg_move_time"],
            "lag_games": len(lag_games),
            "lag_pct": round(100.0 * len(lag_games) / len(enriched), 1),
            "win_no_lag_pct": round(100.0 * sum(g["score"] for g in non_lag_games) / len(non_lag_games), 1) if non_lag_games else 0.0,
            "win_lag_pct": round(100.0 * sum(g["score"] for g in lag_games) / len(lag_games), 1) if lag_games else 0.0,
            "avg_lag_sec": round(sum(g["lag_delay"] for g in lag_games) / len(lag_games), 1) if lag_games else 0.0,
            "avg_lag_all_sec": round(sum(g["lag_delay"] for g in lag_games) / len(enriched), 1),
            "max_freeze_sec": win_max_freeze,
            "max_freeze_excess_sec": win_max_freeze_excess,
            "max_freeze_excess_any_sec": win_max_excess_any,
            "max_freeze_display": win_max_freeze_display,
        },
        "session": _compute_session_summary(list(reversed(enriched)), now_ts),
    }


def _build_deck(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    b_cols = _table_cols(conn, "blunders")
    if not b_cols:
        return []
    fen_col = _pick_col(b_cols, ["fen_before", "fen"])
    played_col = _pick_col(b_cols, ["move_uci", "played_uci", "played_move"])
    best_col = _pick_col(b_cols, ["best_move_uci", "best_uci", "best_move"])
    if "NULL" in (fen_col, played_col, best_col):
        return []

    solved_fens: set[str] = set()
    if _table_cols(conn, "trainer_progress"):
        for r in conn.execute("SELECT fen FROM trainer_progress WHERE status IN ('solved', 'understood', 'archived')").fetchall():
            if r[0]:
                solved_fens.add(str(r[0]).strip())

    url_col = _pick_col(b_cols, ["game_url", "url"])
    tag_col = _pick_col(b_cols, ["pattern_tag", "tag"], "'blunder'")
    t_col = _pick_col(b_cols, ["time_spent", "move_time"], "NULL")
    loss_col = _pick_col(b_cols, ["loss_cp", "cp_loss"], "150")
    my_b = "AND is_my_blunder = 1" if "is_my_blunder" in b_cols else ""

    rows = conn.execute(
        f"""
        SELECT {fen_col} AS fen, {played_col} AS played_uci, {best_col} AS best_uci,
               COALESCE({loss_col}, 150) AS cp_loss, {tag_col} AS pattern_tag,
               {url_col} AS game_url, {t_col} AS time_spent
        FROM blunders
        WHERE {fen_col} IS NOT NULL AND {played_col} IS NOT NULL AND {best_col} IS NOT NULL
          AND {played_col} != {best_col} {my_b}
        ORDER BY cp_loss DESC LIMIT 400
        """
    ).fetchall()

    deck: list[dict[str, Any]] = []
    used_games: set[Any] = set()
    tag_counts: dict[str, int] = {}
    for r in rows:
        fen = str(r["fen"]).strip()
        if fen in solved_fens or len(fen.split()) < 2:
            continue
        g_url = r["game_url"]
        tag = str(r["pattern_tag"] or "blunder")
        if (g_url and g_url in used_games) or tag_counts.get(tag, 0) >= 3:
            continue
        if g_url:
            used_games.add(g_url)
        tag_counts[tag] = tag_counts.get(tag, 0) + 1
        deck.append({
            "slot_index": len(deck) + 1,
            "fen": fen,
            "side": fen.split()[1],
            "played_uci": str(r["played_uci"]),
            "best_uci": str(r["best_uci"]),
            "cp_loss": int(r["cp_loss"] or 150),
            "pattern_tag": tag,
            "game_url": g_url,
            "time_spent": float(r["time_spent"]) if r["time_spent"] is not None else None,
        })
        if len(deck) == 20:
            break
    return deck


def _build_globals(conn: sqlite3.Connection, now_ts: int) -> dict[str, Any]:
    g_cols = _table_cols(conn, "games")
    eco_col = _pick_col(g_cols, ["eco"], "''")
    name_col = _pick_col(g_cols, ["opening", "opening_name"], "''")
    line_col = _pick_col(g_cols, ["opening_line"], "''")
    white_col = _pick_col(g_cols, ["white"], "''")
    opp_name_col = _pick_col(g_cols, ["opp_username", "opponent", "opp_name"], "NULL")
    opp_rat_col = _pick_col(g_cols, ["opp_rating", "opponent_rating"], "2500")
    rating_col = _pick_col(g_cols, ["my_rating", "rating"], "2500")
    acpl_col = _pick_col(g_cols, ["acpl", "my_acpl"], "55")
    ts_col = _pick_col(g_cols, ["end_time", "played_at", "timestamp"], "rowid")

    score_expr = (
        "CASE WHEN won = 1 THEN 1.0 WHEN draw = 1 THEN 0.5 ELSE 0.0 END"
        if ("won" in g_cols and "draw" in g_cols)
        else _pick_col(g_cols, ["my_score", "score"], "0.5")
    )
    side_expr = f"CASE WHEN LOWER({white_col}) = '{PLAYER_USERNAME}' THEN 'white' ELSE 'black' END"
    cutoff_365 = now_ts - 365 * 86400

    openings = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT {eco_col} AS eco, MAX({name_col}) AS name, MAX({line_col}) AS opening_line,
                   {side_expr} AS side, COUNT(*) AS games,
                   ROUND(100.0 * AVG({score_expr}), 1) AS score_pct,
                   ROUND(AVG({acpl_col}), 1) AS avg_acpl
            FROM games WHERE {eco_col} != '' AND {ts_col} >= ?
            GROUP BY {eco_col}, {side_expr} HAVING COUNT(*) >= 5
            ORDER BY games DESC LIMIT 30
            """,
            (cutoff_365,),
        ).fetchall()
    ]

    opp_buckets = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT CASE
                WHEN {opp_rat_col} < 2400 THEN '< 2400'
                WHEN {opp_rat_col} < 2500 THEN '2400-2499'
                WHEN {opp_rat_col} < 2600 THEN '2500-2599'
                WHEN {opp_rat_col} < 2700 THEN '2600-2699'
                WHEN {opp_rat_col} < 2800 THEN '2700-2799'
                ELSE '2800+'
            END AS bucket, COUNT(*) AS games, ROUND(100.0 * AVG({score_expr}), 1) AS win_pct
            FROM games WHERE {ts_col} >= ? GROUP BY bucket ORDER BY MIN({opp_rat_col}) ASC
            """,
            (cutoff_365,),
        ).fetchall()
    ]

    crushed_by: list[dict[str, Any]] = []
    if opp_name_col != "NULL":
        crushed_by = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT {opp_name_col} AS opponent, COUNT(*) AS games,
                       ROUND(100.0 * AVG({score_expr}), 1) AS score_pct,
                       ROUND(AVG({acpl_col}), 1) AS avg_acpl
                FROM games WHERE {opp_name_col} IS NOT NULL AND {opp_name_col} != ''
                GROUP BY {opp_name_col} HAVING COUNT(*) >= 5 AND AVG({score_expr}) < 0.30
                ORDER BY score_pct ASC, games DESC LIMIT 25
                """
            ).fetchall()
        ]

    all_ratings = [
        int(r[0])
        for r in conn.execute(f"SELECT {rating_col} FROM games WHERE {rating_col} IS NOT NULL ORDER BY {ts_col} ASC").fetchall()
    ]
    progress_blocks = [
        {"block": f"#{idx // 50 + 1}", "games_end": idx + len(all_ratings[idx : idx + 50]), "avg_rating": round(sum(all_ratings[idx : idx + 50]) / len(all_ratings[idx : idx + 50])), "end_rating": all_ratings[idx : idx + 50][-1]}
        for idx in range(0, len(all_ratings), 50)
        if all_ratings[idx : idx + 50]
    ]

    return {
        "openings": openings,
        "opponents": {"crushed_by": crushed_by, "rating_buckets": opp_buckets},
        "progress": {"blocks": progress_blocks[-30:]},
        "coach": {
            "mantra": "Я — Охотник. При 🔴 СТОП-ИГРА закрываю клиент; при +3.0 держу ритм и не отдаю флаг.",
            "rules": [
                "Светофор сессии (<30м): при ср. лаге >= 5.5 с или пике хода >= 4.5 с — немедленный стоп.",
                "Пауза 3 секунды после первого зевка — обрывай каскад.",
                "При перевесе +3.0 и выше не зависай в расчёте: упрощай и контролируй флаг.",
                "На ходах 16–25 («Час X») микро-пауза 0.2 сек на проверку шахов и коневых вилок.",
            ],
        },
    }


def _persist_ui_snapshots(db_path: Path, ui_data: dict[str, Any], now_ts: int) -> None:
    with closing(_connect(db_path)) as conn:
        info = conn.execute("PRAGMA table_info(ui_snapshots);").fetchall()
        cols = {str(r[1]) for r in info}
        required = {"snapshot_key", "json_payload", "updated_at"}
        has_extra_notnull = any(
            str(r[1]) not in required and int(r[3]) == 1 and r[4] is None
            for r in info
        )
        if info and (not required.issubset(cols) or has_extra_notnull):
            conn.execute("DROP TABLE ui_snapshots")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS ui_snapshots (
                snapshot_key TEXT PRIMARY KEY,
                json_payload TEXT NOT NULL,
                updated_at INTEGER NOT NULL
            )
            """
        )
        rows: list[tuple[str, str, int]] = [("full_payload", json.dumps(ui_data, ensure_ascii=False), now_ts)]
        for win_key, payload in ui_data.get("windows", {}).items():
            rows.append((f"window:{win_key}", json.dumps(payload, ensure_ascii=False), now_ts))
        gl = ui_data.get("globals", {})
        rows.append(("global:all", json.dumps(gl, ensure_ascii=False), now_ts))
        for g_key, g_val in gl.items():
            rows.append((f"global:{g_key}", json.dumps(g_val, ensure_ascii=False), now_ts))
        rows.append(("global:deck", json.dumps(ui_data.get("deck", []), ensure_ascii=False), now_ts))

        conn.executemany(
            """
            INSERT INTO ui_snapshots (snapshot_key, json_payload, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(snapshot_key) DO UPDATE SET
                json_payload = excluded.json_payload,
                updated_at = excluded.updated_at
            """,
            rows,
        )

        # Обновляем ui_trainer_deck для мгновенной загрузки колоды в app.py
        conn.execute("DROP TABLE IF EXISTS ui_trainer_deck")
        conn.execute(
            """
            CREATE TABLE ui_trainer_deck (
                slot_index INTEGER PRIMARY KEY,
                fen TEXT,
                side TEXT,
                played_uci TEXT,
                best_uci TEXT,
                cp_loss INTEGER,
                pattern_tag TEXT,
                game_url TEXT,
                time_spent REAL
            )
            """
        )
        conn.executemany(
            """
            INSERT INTO ui_trainer_deck
                (slot_index, fen, side, played_uci, best_uci, cp_loss, pattern_tag, game_url, time_spent)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    d["slot_index"], d["fen"], d["side"], d["played_uci"], d["best_uci"],
                    d["cp_loss"], d["pattern_tag"], d["game_url"], d["time_spent"],
                )
                for d in ui_data.get("deck", [])
            ],
        )
        conn.commit()


def build_and_export(db_path: str | Path) -> dict[str, Any]:
    path = Path(db_path)
    now_ts = int(time.time())
    with closing(_connect(path)) as conn:
        windows = {win: _compute_window_stats(conn, days, now_ts) for win, days in WINDOWS_DAYS.items()}
        globals_blk = _build_globals(conn, now_ts)
        deck = _build_deck(conn)

    ui_data = {"updated_at": now_ts, "windows": windows, "globals": globals_blk, "deck": deck}
    _persist_ui_snapshots(path, ui_data, now_ts)
    if callable(export_all):
        try:
            export_all(ui_data, path)
        except Exception:
            pass
    return ui_data


if __name__ == "__main__":
    default_db = Path(__file__).resolve().parent.parent / "data" / "chess.db"
    build_and_export(default_db)
