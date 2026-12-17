# ============================================================
# core/метрики.py (v27.9)
# Единый источник формул (PROJECT_RULES §17).
# Единая база потолка Stockfish = 3200 для всех 4 контуров:
#   GameR  = 3200 - 11.5 * ACPL
#   SpeedR = 3200 - 575.0 * AvgT
#   AggrR  = 3200 - 255.0 * max(0, 10 - Aggr)
#   StateR = 3200 - (14.7 * Sliv% + 2.25 * Casc%)
# Веса CombR: по 0.25 на каждый из 4 контуров (среднее арифметическое).
# Калибровка: Δ = CombR − Дом ≈ −3..−1 на окнах 90 и 365 дней.
# ============================================================
import json
import os

STOCKFISH_BASE = 3200.0
MIN_RATING = 1000.0

GAMER_PENALTY_K = 11.5
SPEED_PENALTY_K = 575.0
AGGR_IDEAL = 10.0
AGGR_PENALTY_K = 255.0
SLIV_PENALTY_K = 14.7
CASCADE_PENALTY_K = 2.25

# Базовые значения фолбэка при отсутствии данных в окне (90д ориентир)
CONV_BASELINE = 65.9
CASCADE_BASELINE = 71.5

W_GAME = 0.25
W_SPEED = 0.25
W_AGGR = 0.25
W_STATE = 0.25

_COEFS_CACHE = {"mtime": 0.0, "coefs": None}


def _coefs_path() -> str:
    try:
        import _common
        return str(_common.BASE_DIR / "data" / "combined_rating_coefs.json")
    except Exception:
        return ""


def _load_coefs() -> dict:
    global _COEFS_CACHE
    path = _coefs_path()
    if not path or not os.path.exists(path):
        return {}
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return {}
    if _COEFS_CACHE["mtime"] == mtime and _COEFS_CACHE["coefs"] is not None:
        return _COEFS_CACHE["coefs"]
    try:
        with open(path, "r", encoding="utf-8") as f:
            coefs = json.load(f)
        if not isinstance(coefs, dict):
            coefs = {}
        _COEFS_CACHE["mtime"] = mtime
        _COEFS_CACHE["coefs"] = coefs
        return coefs
    except Exception:
        return {}


def game_rating(acpl: float) -> float:
    """Точность/Мышление: 3200 − 11.5 × ACPL."""
    if acpl is None or acpl <= 0:
        return 0.0
    val = STOCKFISH_BASE - GAMER_PENALTY_K * float(acpl)
    return max(MIN_RATING, min(STOCKFISH_BASE, val))


def speed_rating(avg_time: float, coefs: dict = None) -> float:
    """Скорость/Интуиция: 3200 − 575 × AvgT."""
    if avg_time is None or avg_time <= 0:
        return 0.0
    k = SPEED_PENALTY_K
    if isinstance(coefs, dict) and "speed_k" in coefs:
        k = abs(float(coefs["speed_k"]))
    val = STOCKFISH_BASE - k * float(avg_time)
    return max(MIN_RATING, min(STOCKFISH_BASE, val))


def aggression_rating(aggr_score: float) -> float:
    """Агрессия/Ощущения: 3200 − 255 × max(0, 10 − Aggr)."""
    if aggr_score is None or aggr_score <= 0:
        return 0.0
    deficit = max(0.0, AGGR_IDEAL - float(aggr_score))
    val = STOCKFISH_BASE - AGGR_PENALTY_K * deficit
    return max(MIN_RATING, min(STOCKFISH_BASE, val))


def state_rating(conv_pct: float, cascade_pct: float) -> float:
    """Тильт/Чувства: 3200 − (14.7 × Sliv% + 2.25 × Casc%)."""
    if conv_pct is None or cascade_pct is None:
        return 0.0
    sliv_pct = max(0.0, 100.0 - float(conv_pct))
    casc_pct = max(0.0, float(cascade_pct))
    val = STOCKFISH_BASE - (SLIV_PENALTY_K * sliv_pct + CASCADE_PENALTY_K * casc_pct)
    return max(MIN_RATING, min(STOCKFISH_BASE, val))


def combined_rating(
    game_r: float,
    speed_r: float,
    aggr_r: float = None,
    state_r: float = None,
    coefs: dict = None,
) -> float:
    """
    Основной CombR:
      0.25 * GameR + 0.25 * SpeedR + 0.25 * AggrR + 0.25 * StateR.
    Сохраняет 2-факторный фолбэк для обратной совместимости.
    """
    if isinstance(aggr_r, dict):
        coefs = aggr_r
        aggr_r = None

    if aggr_r is not None and state_r is not None:
        if not all([game_r, speed_r, aggr_r, state_r]):
            return 0.0
        return (
            W_GAME * float(game_r)
            + W_SPEED * float(speed_r)
            + W_AGGR * float(aggr_r)
            + W_STATE * float(state_r)
        )

    if not game_r or not speed_r:
        return 0.0
    if coefs is None:
        coefs = _load_coefs()
    w1 = float(coefs.get("w1", 0.50))
    w2 = float(coefs.get("w2", 0.50))
    return w1 * float(game_r) + w2 * float(speed_r)


def combined_rating_v2(game_r: float, speed_r: float, aggr_r: float, state_r: float) -> float:
    """Алиас обратной совместимости на основной 4-факторный combined_rating."""
    return combined_rating(game_r, speed_r, aggr_r, state_r)


def perf_rating(avg_opp: float, wins: int, draws: int, total: int) -> float:
    if not total or not avg_opp:
        return 0.0
    score = (wins + 0.5 * draws) / total
    return float(avg_opp) + (score - 0.5) * 800.0


def anchor(min_window: float, peak: float, avg_opp: float) -> float:
    if not min_window or not peak or not avg_opp:
        return 0.0
    return (float(min_window) + (float(peak) - 150.0) + float(avg_opp) * 0.98) / 3.0


def home_zone(hist_peak: float, avg_my: float) -> float:
    if not hist_peak or not avg_my:
        return 0.0
    return ((float(hist_peak) - 100.0) + float(avg_my) + float(avg_my)) / 3.0
