# File: app/src/main/assets/py_project/src/build_ui_data.py
# Version: v30.6
# Date: 2026-12-19

import json
import logging
import math
import os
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

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
DEFAULT_PLAYER_USERNAME = "ayrat_1986"
SESSION_GAP_SEC = 1800  # 30 минут между партиями = единая сессия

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
    r"^(?:O-O-O|O-O|[KQRBN]?[a-h]?[1-8]?x?[a-h][1-8](?:=[QRBN])?)[+#]?$"
)
_PGN_TC_RE = re.compile(r'\[TimeControl\s+"(\d+)(?:\+(\d+))?"\]')
_SQLITE_IN_CHUNK = 900


def _load_player_username(db_path: Path | None = None) -> str:
    env_name = os.environ.get("CHESS_ANALYTICS_USERNAME", "").strip()
    if env_name:
        return env_name
    candidates: list[Path] = []
    if db_path is not None:
        candidates.append(db_path.parent / "config.json")
    candidates.append(Path(__file__).resolve().parent.parent / "data" / "config.json")
    for cfg_path in candidates:
        try:
            if cfg_path.is_file():
                data = json.loads(cfg_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    for key in ("username", "player_username", "lichess_username", "chess_username"):
                        val = str(data.get(key) or "").strip()
                        if val:
                            return val
        except Exception as exc:
            logger.debug("Не удалось прочитать %s: %s", cfg_path, exc)
    return DEFAULT_PLAYER_USERNAME


def _connect(db_path: Path, readonly: bool = False) -> sqlite3.Connection:
    if readonly:
        if not db_path.is_file():
            raise FileNotFoundError(f"База данных не найдена: {db_path}")
        conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=15.0)
    else:
        conn = sqlite3.connect(str(db_path), timeout=15.0)
        conn.execute("PRAGMA journal_mode=WAL;")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000;")
    return conn


def _table_cols(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table});").fetchall()}


def _pick_col(cols: set[str], candidates: list[str], default: str = "NULL") -> str:
    for c in candidates:
        if c in cols:
            return c
    return default


def _fen_board_key(fen: str) -> str:
    parts = str(fen or "").strip().split()
    return " ".join(parts[:4]) if len(parts) >= 4 else str(fen or "").strip()


def _classify_blade(combr: int | float | None) -> str:
    if combr is None:
        return "⚪ Мало данных"
    val = round(combr)
    if val >= 2650:
        return "🗡️ Острый Клинок"
    if val >= 2550:
        return "⚔️ Боевой Клинок"
    if val >= 2450:
        return "🪵 Тупеющий Клинок"
    if val >= 2300:
        return "🧱 Тупой Клинок"
    return "💀 Сломанный Клинок"


def _percentile(sorted_vals: list[float], q: float) -> float | None:
    if not sorted_vals:
        return None
    pos = (len(sorted_vals) - 1) * q
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return round(sorted_vals[lo], 1)
    return round(sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo), 1)


def _format_freeze_display(max_freeze: float, max_excess: float) -> str:
    return f"{max_freeze} с (сверх мед. {max_excess} с)"


def _parse_time_control(tc_raw: Any, pgn_raw: Any) -> tuple[float, float]:
    """Возвращает (base_sec, inc_sec) с приоритетом заголовка [TimeControl] в PGN."""
    if isinstance(pgn_raw, str) and pgn_raw:
        m = _PGN_TC_RE.search(pgn_raw)
        if m:
            base_val = float(m.group(1))
            inc_val = float(m.group(2)) if m.group(2) is not None else 0.0
            if base_val > 0:
                return base_val, max(0.0, inc_val)

    if tc_raw is not None:
        s = str(tc_raw).strip()
        # Заочные партии формата "1/86400"
        if "/" in s:
            parts = s.split("/", 1)
            if parts[1].isdigit() and int(parts[1]) > 0:
                return float(parts[1]), 0.0
        m = re.fullmatch(r"(\d+)\+(\d+)", s)
        if m:
            base_n = int(m.group(1))
            inc_n = int(m.group(2))
            if base_n > 0:
                # Короткая запись с "+" ("1+0", "3+2", "5+0", "15+10") -> минуты, если <= 30
                base_sec = float(base_n * 60) if base_n <= 30 else float(base_n)
                return base_sec, float(max(0, inc_n))
        if s.isdigit() and int(s) > 0:
            base_n = int(s)
            # Без "+": 1..10 -> минуты, иначе секунды (Chess.com "60", "180")
            return (float(base_n * 60) if base_n <= 10 else float(base_n)), 0.0

    return 60.0, 0.0


def _extract_move_times(
    clocks_raw: Any,
    is_white: bool,
    base_sec: float = 60.0,
    inc_sec: float = 0.0,
) -> list[float]:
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
    prev_clock: float | None = base_sec
    for idx in range(start_idx, len(clocks), 2):
        try:
            cur = float(clocks[idx])
        except (TypeError, ValueError):
            prev_clock = None
            continue
        if prev_clock is None:
            # После пропуска битого значения синхронизируем prev_clock, не искажая следующий ход
            prev_clock = cur
            continue
        available = prev_clock + (inc_sec if times else 0.0)
        times.append(max(0.0, available - cur))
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
    if b_url_col == "NULL":
        return {}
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
            "avg_move_time": None,
            "timeout_count": 0,
            "timeout_plus3_count": 0,
            "timeout_pct": 0.0,
            "plus3_games_count": 0,
        }

    ratings = [g["my_rating"] for g in subset]
    opps = [g["opp_rating"] for g in subset]
    scores = [g["score"] for g in subset]
    acpls_pos = sorted(g["acpl"] for g in subset if g["acpl"] is not None and g["acpl"] > 0)

    home_rating = round(sum(ratings) / n_games)
    avg_opp = sum(opps) / n_games
    win_rate = sum(scores) / n_games
    perf = round(avg_opp + 800.0 * (win_rate - 0.5))

    p10 = _percentile(acpls_pos, 0.10)
    p50 = _percentile(acpls_pos, 0.50)
    p90 = _percentile(acpls_pos, 0.90)
    avg_acpl_raw = (sum(acpls_pos) / len(acpls_pos)) if acpls_pos else None
    avg_acpl = round(avg_acpl_raw, 1) if avg_acpl_raw is not None else None
    std_acpl = (
        round(statistics.pstdev(acpls_pos), 1)
        if len(acpls_pos) > 1
        else (0.0 if len(acpls_pos) == 1 else None)
    )

    plus3_games = [g for g in subset if g["had_plus3"]]
    sliv_plus3 = [g for g in plus3_games if g["score"] == 0.0]
    sliv_plus3_pct_raw = (100.0 * len(sliv_plus3) / len(plus3_games)) if plus3_games else None
    sliv_plus3_pct = round(sliv_plus3_pct_raw, 1) if sliv_plus3_pct_raw is not None else None

    subset_timeouts = sum(1 for g in subset if g["is_timeout_loss"])
    subset_timeouts_plus3 = sum(1 for g in subset if g["is_timeout_loss"] and g["had_plus3"])
    subset_timeout_pct = round(100.0 * subset_timeouts / n_games, 1)

    all_t = [t for g in subset for t in g["move_times"]]
    avg_t_raw = (sum(all_t) / len(all_t)) if all_t else None
    avg_t = round(avg_t_raw, 2) if avg_t_raw is not None else None

    aggr_vals = [g["aggr_pct"] for g in subset if g["aggr_pct"] is not None]
    if aggr_vals:
        aggr_scores = [v * _HUNTER_SCALE for v in aggr_vals]
        hunter_index_raw: float | None = statistics.mean(aggr_scores)
        hunter_index: float | None = round(hunter_index_raw, 2)
        hunter_pct: int | None = round(100.0 * sum(1 for a in aggr_scores if a > 8.0) / len(aggr_scores))
    else:
        hunter_index_raw = None
        hunter_index = None
        hunter_pct = None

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
                if not is_berserk:
                    cascade_moves_by_game.setdefault(g_url, []).append(m_no)

    for moves_list in all_moves_by_game.values():
        first_blunder_moves.append(min(moves_list))

    if cascade_moves_by_game:
        casc_games = 0
        for moves_list in cascade_moves_by_game.values():
            moves_sorted = sorted(moves_list)
            if any(moves_sorted[i + 1] - moves_sorted[i] <= 5 for i in range(len(moves_sorted) - 1)):
                casc_games += 1
        cascade_pct_raw: float | None = 100.0 * casc_games / len(cascade_moves_by_game)
        cascade_pct: float | None = round(cascade_pct_raw, 1)
    elif acpls_pos:
        # В окне есть проанализированные партии, но зевков не было
        cascade_pct_raw = 0.0
        cascade_pct = 0.0
    else:
        cascade_pct_raw = None
        cascade_pct = None

    game_r_raw = max(0.0, 3200.0 - 11.5 * avg_acpl_raw) if avg_acpl_raw is not None else None
    speed_r_raw = max(0.0, 3200.0 - 575.0 * avg_t_raw) if avg_t_raw is not None else None
    aggr_r_raw = (
        max(0.0, 3200.0 - 255.0 * max(0.0, 10.0 - hunter_index_raw))
        if hunter_index_raw is not None
        else None
    )
    state_r_raw = (
        max(0.0, 3200.0 - (14.7 * sliv_plus3_pct_raw + 2.25 * cascade_pct_raw))
        if (sliv_plus3_pct_raw is not None and cascade_pct_raw is not None)
        else None
    )

    if all(v is not None for v in (game_r_raw, speed_r_raw, aggr_r_raw, state_r_raw)):
        combr_raw: float | None = 0.25 * (
            float(game_r_raw) + float(speed_r_raw) + float(aggr_r_raw) + float(state_r_raw)  # type: ignore[arg-type]
        )
    else:
        combr_raw = None

    game_r = round(game_r_raw) if game_r_raw is not None else None
    speed_r = round(speed_r_raw) if speed_r_raw is not None else None
    aggr_r = round(aggr_r_raw) if aggr_r_raw is not None else None
    state_r = round(state_r_raw) if state_r_raw is not None else None
    combr = round(combr_raw) if combr_raw is not None else None

    bucket_summary = {
        k: {
            "avg_time": round(sum(step_times[k]) / len(step_times[k]), 2) if step_times[k] else None,
            "blunders": bucket_blunders[k],
        }
        for k in ("11-15", "16-20", "21-25", "26-30")
    }
    first_blunder_med = round(statistics.median(first_blunder_moves)) if first_blunder_moves else None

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
            "delta": (combr - home_rating) if combr is not None else None,
            "blade": _classify_blade(combr),
        },
        "contours": {
            "game_r": game_r,
            "speed_r": speed_r,
            "aggr_r": aggr_r,
            "state_r": state_r,
            "d_gs": (game_r - speed_r) if (game_r is not None and speed_r is not None) else None,
            "d_as": (aggr_r - state_r) if (aggr_r is not None and state_r is not None) else None,
            "hunter_index": hunter_index,
            "hunter_pct": hunter_pct,
        },
        "acpl_band": {"p10": p10, "p50": p50, "p90": p90, "std": std_acpl},
        "middlegame": {
            "buckets": bucket_summary,
            "phases": {k: round(sum(v) / len(v), 2) if v else None for k, v in phase_times.items()},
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

    measured_delays = [g["lag_delay"] for g in session_games if g["has_lag"] and g["lag_delay"] > 0]
    lag_count = sum(1 for g in session_games if g["has_lag"])
    avg_lag = round(sum(measured_delays) / len(measured_delays), 1) if measured_delays else 0.0
    avg_lag_all = round(sum(measured_delays) / n_sess, 1) if n_sess else 0.0

    peak_game = max(session_games, key=lambda g: g["max_move_excess"], default=None)
    max_freeze = round(peak_game["max_move_t"], 1) if peak_game else 0.0
    max_freeze_excess = round(peak_game["max_move_excess"], 1) if peak_game else 0.0
    max_excess_any = round(max((g["max_move_excess"] for g in session_games), default=0.0), 1)
    max_freeze_display = _format_freeze_display(max_freeze, max_freeze_excess)

    last5_lags = sum(1 for g in session_games[:5] if g["has_lag"])
    timeouts = sum(1 for g in session_games if g["is_timeout_loss"])
    timeouts_plus3 = sum(1 for g in session_games if g["is_timeout_loss"] and g["had_plus3"])

    lag_label = f"ср. {avg_lag} с • " if measured_delays else ""
    if avg_lag >= 5.5 or max_excess_any >= 4.5 or last5_lags >= 3:
        status = "red"
        advice = " — закрой игру или смени сеть!" if is_active else " — сессия завершена с высоким лагом."
        status_text = f"🔴 СТОП-ИГРА: критический лаг — {lag_label}пик {max_freeze_display}{advice}"
    elif avg_lag >= 3.5 or max_excess_any >= 3.0 or last5_lags >= 2:
        status = "yellow"
        advice = " — убери премувы на чужой половине." if is_active else " — в последней сессии были паузы/лаги."
        status_text = f"🟡 ОСТОРОЖНО: нестабильная сеть — {lag_label}пик {max_freeze_display}{advice}"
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


def _build_window_alerts(
    clean_stats: dict[str, Any],
    time_block: dict[str, Any],
    clean_is_fallback: bool,
    n_all: int,
) -> list[dict[str, str]]:
    alerts: list[dict[str, str]] = []
    if n_all == 0:
        return alerts
    if clean_is_fallback:
        alerts.append({
            "level": "warn",
            "text": (
                f"В окне нет чистых партий без лага ({time_block.get('lag_games', 0)} из {n_all} с лагом) "
                "— срез построен по всем партиям."
            ),
        })
    to_plus3 = int(time_block.get("timeout_plus3_count") or 0)
    if to_plus3 > 0:
        alerts.append({
            "level": "danger",
            "text": f"Флагов с выигранным перевесом (+3.0 и выше): {to_plus3}. Упрощай позицию и держи темп.",
        })
    sliv = clean_stats.get("middlegame", {}).get("sliv_plus3_pct")
    if sliv is not None and sliv >= 35.0:
        alerts.append({"level": "warn", "text": f"Высокий слив перевеса +3.0: {sliv}%."})
    casc = clean_stats.get("psychology", {}).get("cascade_pct")
    if casc is not None and casc >= 60.0:
        alerts.append({
            "level": "warn",
            "text": f"Каскад ошибок (≤5 ходов после зевка): {casc}% — делай паузу 3 секунды после ошибки.",
        })
    if (
        int(time_block.get("lag_games") or 0) >= 2
        and time_block.get("win_no_lag_pct") is not None
        and time_block.get("win_lag_pct") is not None
        and float(time_block["win_no_lag_pct"]) - float(time_block["win_lag_pct"]) >= 15.0
    ):
        alerts.append({
            "level": "info",
            "text": (
                f"Просадка очков на лагах: {time_block['win_no_lag_pct']}% без лага "
                f"против {time_block['win_lag_pct']}% с лагом."
            ),
        })
    return alerts


def _load_enriched_games(
    conn: sqlite3.Connection,
    max_days: int | None,
    now_ts: int,
    player_username: str,
) -> tuple[list[dict[str, Any]], dict[Any, list[tuple[int, str, int]]]]:
    g_cols = _table_cols(conn, "games")
    b_cols = _table_cols(conn, "blunders")

    ts_col = _pick_col(g_cols, ["end_time", "played_at", "timestamp", "created_at"])
    rating_col = _pick_col(g_cols, ["my_rating", "rating"], "2500")
    opp_col = _pick_col(g_cols, ["opp_rating", "opponent_rating"], "2500")
    acpl_col = _pick_col(g_cols, ["acpl", "my_acpl"], "NULL")
    term_col = _pick_col(g_cols, ["reason", "termination", "end_reason"], "''")
    url_col = _pick_col(g_cols, ["url", "game_url", "id"], "rowid")
    adv_col = _pick_col(g_cols, ["max_eval_advantage"], "0")
    clocks_col = _pick_col(g_cols, ["clocks"], "NULL")
    pgn_col = _pick_col(g_cols, ["pgn"], "NULL")
    white_col = _pick_col(g_cols, ["white"], "''")
    tc_col = _pick_col(g_cols, ["time_control"], "NULL")

    score_expr = (
        "CASE WHEN won = 1 THEN 1.0 WHEN draw = 1 THEN 0.5 ELSE 0.0 END"
        if ("won" in g_cols and "draw" in g_cols)
        else _pick_col(g_cols, ["my_score", "score"], "0.5")
    )
    cheater_filter = "AND COALESCE(is_cheater, 0) = 0" if "is_cheater" in g_cols else ""
    lag_col = "COALESCE(is_lag, 0)" if "is_lag" in g_cols else "0"

    where_sql = f"1=1 {cheater_filter}"
    params: list[Any] = []
    if max_days is not None and ts_col != "NULL":
        where_sql += f" AND {ts_col} >= ?"
        params.append(now_ts - max_days * 86400)

    raw_rows = conn.execute(
        f"""
        SELECT {url_col} AS game_url, {rating_col} AS my_rating, {opp_col} AS opp_rating,
               {score_expr} AS score, {acpl_col} AS acpl, {term_col} AS termination,
               {ts_col} AS ts, {adv_col} AS max_adv, {clocks_col} AS clocks,
               {pgn_col} AS pgn, {white_col} AS white, {tc_col} AS time_control,
               {lag_col} AS db_is_lag
        FROM games WHERE {where_sql} ORDER BY {ts_col} ASC
        """,
        params,
    ).fetchall()

    player_low = player_username.strip().lower()
    enriched: list[dict[str, Any]] = []
    for r in raw_rows:
        score = float(r["score"] if r["score"] is not None else 0.5)
        term_str = str(r["termination"] or "").lower()
        is_timeout_loss = score == 0.0 and ("просроч" in term_str or "timeout" in term_str)
        is_white = str(r["white"] or "").strip().lower() == player_low
        base_sec, inc_sec = _parse_time_control(r["time_control"], r["pgn"])
        m_times = _extract_move_times(r["clocks"], is_white, base_sec=base_sec, inc_sec=inc_sec)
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

    g_urls_all = [g["game_url"] for g in enriched if g["game_url"] is not None]
    blunders_by_game_all = _fetch_blunders_by_game(conn, g_urls_all, b_cols)
    return enriched, blunders_by_game_all


def _build_window_payload(
    enriched: list[dict[str, Any]],
    blunders_by_game_all: dict[Any, list[tuple[int, str, int]]],
    now_ts: int,
    player_username: str,
) -> dict[str, Any]:
    if not enriched:
        empty_subset = _compute_subset_metrics([], 0, {})
        return {
            "schema_version": SCHEMA_VERSION,
            "player_username": player_username,
            "alerts": [],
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
            "clean": empty_subset,
            "all": empty_subset,
            "time": {
                "timeout_count": 0,
                "timeout_plus3_count": 0,
                "timeout_pct": 0.0,
                "avg_move_time": None,
                "avg_move_time_all": None,
                "lag_games": 0,
                "lag_pct": 0.0,
                "win_no_lag_pct": None,
                "win_lag_pct": None,
                "avg_lag_sec": 0.0,
                "avg_lag_all_sec": 0.0,
                "max_freeze_sec": 0.0,
                "max_freeze_excess_sec": 0.0,
                "max_freeze_excess_any_sec": 0.0,
                "max_freeze_display": _format_freeze_display(0.0, 0.0),
            },
            "session": _compute_session_summary([], now_ts),
        }

    non_lag_games = [g for g in enriched if not g["has_lag"]]
    lag_games = [g for g in enriched if g["has_lag"]]
    clean_is_fallback = len(non_lag_games) == 0
    clean_games = non_lag_games or enriched

    cur_rating = enriched[-1]["my_rating"]
    clean_stats = _compute_subset_metrics(clean_games, cur_rating, blunders_by_game_all)
    all_stats = _compute_subset_metrics(enriched, cur_rating, blunders_by_game_all)

    timeouts_all = sum(1 for g in enriched if g["is_timeout_loss"])
    timeouts_plus3 = sum(1 for g in enriched if g["is_timeout_loss"] and g["had_plus3"])
    timeout_pct = round(100.0 * timeouts_all / len(enriched), 1)

    win_peak_game = max(enriched, key=lambda g: g["max_move_excess"], default=None)
    win_max_freeze = round(win_peak_game["max_move_t"], 1) if win_peak_game else 0.0
    win_max_freeze_excess = round(win_peak_game["max_move_excess"], 1) if win_peak_game else 0.0
    win_max_excess_any = round(max((g["max_move_excess"] for g in enriched), default=0.0), 1)
    win_max_freeze_display = _format_freeze_display(win_max_freeze, win_max_freeze_excess)

    measured_delays = [g["lag_delay"] for g in lag_games if g["lag_delay"] > 0]
    time_block = {
        "timeout_count": timeouts_all,
        "timeout_plus3_count": timeouts_plus3,
        "timeout_pct": timeout_pct,
        "avg_move_time": clean_stats["avg_move_time"],
        "avg_move_time_all": all_stats["avg_move_time"],
        "lag_games": len(lag_games),
        "lag_pct": round(100.0 * len(lag_games) / len(enriched), 1),
        "win_no_lag_pct": round(100.0 * sum(g["score"] for g in non_lag_games) / len(non_lag_games), 1) if non_lag_games else None,
        "win_lag_pct": round(100.0 * sum(g["score"] for g in lag_games) / len(lag_games), 1) if lag_games else None,
        "avg_lag_sec": round(sum(measured_delays) / len(measured_delays), 1) if measured_delays else 0.0,
        "avg_lag_all_sec": round(sum(measured_delays) / len(enriched), 1),
        "max_freeze_sec": win_max_freeze,
        "max_freeze_excess_sec": win_max_freeze_excess,
        "max_freeze_excess_any_sec": win_max_excess_any,
        "max_freeze_display": win_max_freeze_display,
    }

    return {
        "schema_version": SCHEMA_VERSION,
        "player_username": player_username,
        "alerts": _build_window_alerts(clean_stats, time_block, clean_is_fallback, len(enriched)),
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
        "clean": clean_stats,
        "all": all_stats,
        "time": time_block,
        "session": _compute_session_summary(list(reversed(enriched)), now_ts),
    }


def _build_deck(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    b_cols = _table_cols(conn, "blunders")
    g_cols = _table_cols(conn, "games")
    if not b_cols:
        return []
    fen_col = _pick_col(b_cols, ["fen_before", "fen"])
    played_col = _pick_col(b_cols, ["move_uci", "played_uci", "played_move"])
    best_col = _pick_col(b_cols, ["best_move_uci", "best_uci", "best_move"])
    if "NULL" in (fen_col, played_col, best_col):
        return []

    solved_keys: set[str] = set()
    tp_cols = _table_cols(conn, "trainer_progress")
    if tp_cols and "fen" in tp_cols and "status" in tp_cols:
        mode_filter = "AND COALESCE(mode, 'B') = 'B'" if "mode" in tp_cols else ""
        for r in conn.execute(
            f"SELECT fen FROM trainer_progress WHERE status IN ('solved', 'archived') {mode_filter}"
        ).fetchall():
            if r[0]:
                solved_keys.add(_fen_board_key(str(r[0])))

    url_col = _pick_col(b_cols, ["game_url", "url"])
    url_select = f"b.{url_col}" if url_col != "NULL" else "NULL"
    t_col = _pick_col(b_cols, ["time_spent", "move_time"])
    t_select = f"b.{t_col}" if t_col != "NULL" else "NULL"
    tag_col = _pick_col(b_cols, ["pattern_tag", "tag"], "'blunder'")
    tag_select = f"b.{tag_col}" if tag_col in b_cols else tag_col
    loss_col = _pick_col(b_cols, ["loss_cp", "cp_loss"], "150")
    my_b = "AND b.is_my_blunder = 1" if "is_my_blunder" in b_cols else ""

    join_sql = ""
    cheater_sql = ""
    g_url_col = _pick_col(g_cols, ["url", "game_url", "id"])
    if "is_cheater" in g_cols and url_col != "NULL" and g_url_col != "NULL":
        join_sql = f"LEFT JOIN games g ON b.{url_col} = g.{g_url_col}"
        cheater_sql = "AND COALESCE(g.is_cheater, 0) = 0"

    cur = conn.execute(
        f"""
        SELECT b.{fen_col} AS fen, b.{played_col} AS played_uci, b.{best_col} AS best_uci,
               COALESCE(b.{loss_col}, 150) AS cp_loss, {tag_select} AS pattern_tag,
               {url_select} AS game_url, {t_select} AS time_spent
        FROM blunders b
        {join_sql}
        WHERE b.{fen_col} IS NOT NULL AND b.{played_col} IS NOT NULL AND b.{best_col} IS NOT NULL
          AND b.{played_col} != '' AND b.{best_col} != ''
          AND b.{played_col} != b.{best_col} {my_b} {cheater_sql}
        ORDER BY COALESCE(b.{loss_col}, 150) DESC
        """
    )

    deck: list[dict[str, Any]] = []
    overflow: list[dict[str, Any]] = []
    used_games: set[Any] = set()
    used_fens: set[str] = set()
    tag_counts: dict[str, int] = {}

    for r in cur:
        fen = str(r["fen"]).strip()
        if len(fen.split()) < 2:
            continue
        f_key = _fen_board_key(fen)
        if f_key in solved_keys or f_key in used_fens:
            continue
        g_url = r["game_url"]
        if g_url and g_url in used_games:
            continue
        tag = str(r["pattern_tag"] or "blunder")
        item = {
            "fen": fen,
            "fen_key": f_key,
            "side": fen.split()[1],
            "played_uci": str(r["played_uci"]),
            "best_uci": str(r["best_uci"]),
            "cp_loss": int(r["cp_loss"] or 150),
            "pattern_tag": tag,
            "game_url": g_url,
            "time_spent": float(r["time_spent"]) if r["time_spent"] is not None else None,
        }
        if tag_counts.get(tag, 0) < 3:
            used_fens.add(f_key)
            if g_url:
                used_games.add(g_url)
            tag_counts[tag] = tag_counts.get(tag, 0) + 1
            deck.append(item)
            if len(deck) == 20:
                break
        elif len(overflow) < 40:
            overflow.append(item)

    # Второй проход: добираем до 20 задач без лимита на тег
    if len(deck) < 20:
        for item in overflow:
            if item["fen_key"] in used_fens:
                continue
            g_url = item["game_url"]
            if g_url and g_url in used_games:
                continue
            used_fens.add(item["fen_key"])
            if g_url:
                used_games.add(g_url)
            deck.append(item)
            if len(deck) == 20:
                break

    for idx, item in enumerate(deck, start=1):
        item["slot_index"] = idx
    return deck


def _build_globals(conn: sqlite3.Connection, now_ts: int, player_username: str) -> dict[str, Any]:
    g_cols = _table_cols(conn, "games")
    eco_col = _pick_col(g_cols, ["eco"], "''")
    name_col = _pick_col(g_cols, ["opening", "opening_name"], "''")
    line_col = _pick_col(g_cols, ["opening_line"], "''")
    white_col = _pick_col(g_cols, ["white"], "''")
    opp_name_col = _pick_col(g_cols, ["opp_username", "opponent", "opp_name"], "NULL")
    opp_rat_col = _pick_col(g_cols, ["opp_rating", "opponent_rating"], "NULL")
    rating_col = _pick_col(g_cols, ["my_rating", "rating"], "NULL")
    acpl_col = _pick_col(g_cols, ["acpl", "my_acpl"], "NULL")
    ts_col = _pick_col(g_cols, ["end_time", "played_at", "timestamp"], "rowid")

    score_expr = (
        "CASE WHEN won = 1 THEN 1.0 WHEN draw = 1 THEN 0.5 ELSE 0.0 END"
        if ("won" in g_cols and "draw" in g_cols)
        else _pick_col(g_cols, ["my_score", "score"], "0.5")
    )
    cheater_filter = "AND COALESCE(is_cheater, 0) = 0" if "is_cheater" in g_cols else ""
    player_low = player_username.strip().lower()
    side_expr = f"CASE WHEN LOWER({white_col}) = ? THEN 'white' ELSE 'black' END"
    cutoff_365 = now_ts - 365 * 86400

    openings = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT {eco_col} AS eco, MAX({name_col}) AS name, MAX({line_col}) AS opening_line,
                   {side_expr} AS side, COUNT(*) AS games,
                   ROUND(100.0 * AVG({score_expr}), 1) AS score_pct,
                   ROUND(AVG(CASE WHEN {acpl_col} > 0 THEN {acpl_col} END), 1) AS avg_acpl
            FROM games
            WHERE {eco_col} != '' AND {ts_col} >= ? {cheater_filter}
            GROUP BY {eco_col}, side HAVING COUNT(*) >= 5
            ORDER BY games DESC LIMIT 30
            """,
            (player_low, cutoff_365),
        ).fetchall()
    ]

    opp_buckets: list[dict[str, Any]] = []
    if opp_rat_col != "NULL":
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
                FROM games
                WHERE {ts_col} >= ? AND {opp_rat_col} IS NOT NULL {cheater_filter}
                GROUP BY bucket ORDER BY MIN({opp_rat_col}) ASC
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
                       ROUND(AVG(CASE WHEN {acpl_col} > 0 THEN {acpl_col} END), 1) AS avg_acpl
                FROM games
                WHERE {opp_name_col} IS NOT NULL AND {opp_name_col} != '' {cheater_filter}
                GROUP BY {opp_name_col}
                HAVING COUNT(*) >= 5 AND ROUND(100.0 * AVG({score_expr}), 1) <= 30.0
                ORDER BY score_pct ASC, games DESC LIMIT 25
                """
            ).fetchall()
        ]

    all_ratings: list[int] = []
    if rating_col != "NULL":
        all_ratings = [
            int(r[0])
            for r in conn.execute(
                f"SELECT {rating_col} FROM games WHERE {rating_col} IS NOT NULL {cheater_filter} ORDER BY {ts_col} ASC"
            ).fetchall()
        ]
    progress_blocks = [
        {
            "block": f"#{idx // 50 + 1}",
            "games_end": idx + len(all_ratings[idx : idx + 50]),
            "avg_rating": round(sum(all_ratings[idx : idx + 50]) / len(all_ratings[idx : idx + 50])),
            "end_rating": all_ratings[idx : idx + 50][-1],
        }
        for idx in range(0, len(all_ratings), 50)
        if all_ratings[idx : idx + 50]
    ]

    return {
        "player_username": player_username,
        "openings": openings,
        "opponents": {"crushed_by": crushed_by, "rating_buckets": opp_buckets},
        "progress": {"blocks": progress_blocks[-30:]},
        "coach": {
            "mantra": "Я — Охотник. При 🔴 СТОП-ИГРА закрываю клиент; при +3.0 держу ритм и не отдаю флаг.",
            "rules": [
                "Светофор сессии (<30м): при ср. лаге >= 5.5 с или превышении пика хода сверх медианы >= 4.5 с — немедленный стоп.",
                "Пауза 3 секунды после первого зевка — обрывай каскад.",
                "При перевесе +3.0 и выше не зависай в расчёте: упрощай и контролируй флаг.",
                "На ходах 16–25 («Час X») микро-пауза 0.2 сек на проверку шахов и коневых вилок.",
            ],
        },
    }


def _persist_ui_snapshots(db_path: Path, ui_data: dict[str, Any], now_ts: int) -> None:
    with closing(_connect(db_path, readonly=False)) as conn:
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

        # Обновляем ui_trainer_deck без DROP TABLE (атомарно в той же транзакции)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS ui_trainer_deck (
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
        conn.execute("DELETE FROM ui_trainer_deck")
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
    player_username = _load_player_username(path)
    finite_days = [d for d in WINDOWS_DAYS.values() if d is not None]
    max_days = None if any(d is None for d in WINDOWS_DAYS.values()) else max(finite_days)

    with closing(_connect(path, readonly=True)) as conn:
        enriched_all, blunders_by_game_all = _load_enriched_games(conn, max_days, now_ts, player_username)
        windows: dict[str, dict[str, Any]] = {}
        for win, days in WINDOWS_DAYS.items():
            if days is None:
                subset = enriched_all
            else:
                cutoff = now_ts - days * 86400
                subset = [g for g in enriched_all if g["ts"] >= cutoff]
            windows[win] = _build_window_payload(subset, blunders_by_game_all, now_ts, player_username)
        globals_blk = _build_globals(conn, now_ts, player_username)
        deck = _build_deck(conn)

    ui_data = {
        "schema_version": SCHEMA_VERSION,
        "player_username": player_username,
        "updated_at": now_ts,
        "windows": windows,
        "globals": globals_blk,
        "deck": deck,
    }
    _persist_ui_snapshots(path, ui_data, now_ts)
    if callable(export_all):
        try:
            export_all(ui_data, path)
        except Exception as exc:
            logger.warning("Ошибка export_all: %s", exc)
    return ui_data


if __name__ == "__main__":
    default_db = Path(__file__).resolve().parent.parent / "data" / "chess.db"
    build_and_export(default_db)