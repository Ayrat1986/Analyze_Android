# ============================================================
# analysis/psych_focus/missed.py (v28.3)
# FIX: Дедупликация по game_url (не более 1 позиции на партию)
#      в missed_mates и missed_threats с сохранением SAN и
#      фильтрации ложных матов.
# ============================================================
from analysis.common import report_context
from .common import _conn

try:
    import chess  # type: ignore
    _HAS_CHESS = True
except ImportError:
    _HAS_CHESS = False


def _to_san(fen: str, uci: str) -> str:
    if not _HAS_CHESS or not fen or not uci:
        return uci or "?"
    try:
        board = chess.Board(fen)
        mv = chess.Move.from_uci(uci)
        if mv in board.legal_moves:
            return board.san(mv)
    except Exception:
        pass
    return uci


def _is_checkmate_move(fen: str, uci: str) -> bool:
    if not _HAS_CHESS or not fen or not uci:
        return False
    try:
        board = chess.Board(fen)
        mv = chess.Move.from_uci(uci)
        if mv in board.legal_moves:
            board.push(mv)
            return board.is_checkmate()
    except Exception:
        pass
    return False


def report_missed_mates():
    conn = _conn()
    cur = conn.cursor()

    cur.execute("""
        SELECT g.white, g.black, b.move_num, b.what, b.fen_before,
               b.move_uci, b.best_move_uci, MIN(b.loss_cp, 1000), g.url
        FROM blunders b JOIN games g ON g.url = b.game_url
        WHERE g.is_lag = 0 AND g.is_cheater = 0
          AND b.is_my_blunder = 1
          AND b.pattern_tag IN ('missed_mate', 'missed_own_mate')
          AND (b.move_uci IS NULL OR b.best_move_uci IS NULL OR b.move_uci != b.best_move_uci)
        ORDER BY g.end_time DESC, b.move_num ASC LIMIT 120
    """)
    raw_rows = cur.fetchall()

    rows = []
    seen_games = set()
    for r in raw_rows:
        fen, played_uci, url = r[4], r[5], r[8]
        if url in seen_games:
            continue
        if _is_checkmate_move(fen, played_uci):
            continue
        seen_games.add(url)
        rows.append(r)
        if len(rows) >= 20:
            break

    with report_context("missed_mates") as w:
        w.w_separator(title="ЧТО Я НЕ УВИДЕЛ (Пропущенные маты)")
        w.w(f"Найдено позиций: {len(rows)} (не более 1 на партию)")
        w.w()

        if not rows:
            w.w("✅ За последнее время пропущенных матов нет. Отличная тактика!")
        else:
            w.w("💡 Здесь ты мог поставить мат, но сыграл иначе. Тренируй эти позиции:")
            w.w()
            for i, (white, black, move_num, what, fen, played_uci, best_uci, loss, url) in enumerate(rows, 1):
                w.w(f"#{i}. {white} vs {black} (Ход {move_num})")
                w.w(f"    Что случилось: {what}")
                if fen:
                    w.w(f"    FEN: {fen}")
                if played_uci:
                    w.w(f"    Сыграно: {_to_san(fen, played_uci)} (UCI {played_uci})")
                if best_uci:
                    w.w(f"    💡 Лучший ход: {_to_san(fen, best_uci)} (UCI {best_uci})")
                if fen:
                    w.w(f"    Тренируй: https://lichess.org/analysis/standard/{fen.replace(' ', '_')}")
                w.w(f"    Ссылка: {url}")
                w.w()
    conn.close()


def report_missed_threats():
    conn = _conn()
    cur = conn.cursor()

    with report_context("missed_threats") as w:
        w.w_separator(title="ПРОПУЩЕННЫЕ УГРОЗЫ (Missed Threats)")
        w.w("Здесь собраны зевки, после которых у соперника был явный тактический удар.\n")

        cur.execute("""
            SELECT b.move_num, MIN(b.loss_cp, 1000) AS loss_capped,
                   b.pattern_tag, b.fen_before, b.move_uci, b.best_move_uci,
                   g.white, g.black, g.url
            FROM blunders b JOIN games g ON g.url = b.game_url
            WHERE g.is_lag = 0 AND g.is_cheater = 0
              AND b.is_my_blunder = 1 AND b.is_berserk = 0 AND b.is_instant = 0
              AND b.missed_threat = 1
              AND (b.move_uci IS NULL OR b.best_move_uci IS NULL OR b.move_uci != b.best_move_uci)
            ORDER BY loss_capped DESC, g.end_time DESC LIMIT 150
        """)
        raw_rows = cur.fetchall()

        rows = []
        seen_games = set()
        for r in raw_rows:
            url = r[8]
            if url in seen_games:
                continue
            seen_games.add(url)
            rows.append(r)
            if len(rows) >= 50:
                break

        if not rows:
            w.w("✅ Отлично! Ты не пропускал явных тактических угроз.")
        else:
            w.w(f"Найдено позиций: {len(rows)} (не более 1 на партию)\n")
            for i, (move_num, loss_cp, tag, fen, played_uci, best_uci, white, black, url) in enumerate(rows, 1):
                w.w(f"#{i}. {white[:15]} vs {black[:15]} (Ход {move_num}, потеря {int(loss_cp)} CP)")
                w.w(f"    Паттерн: {tag or 'blunder'}")
                if fen:
                    w.w(f"    FEN: {fen}")
                    if played_uci:
                        w.w(f"    Сыграно: {_to_san(fen, played_uci)}  |  Лучше: {_to_san(fen, best_uci)}")
                    w.w(f"    Тренируй: https://lichess.org/analysis/standard/{fen.replace(' ', '_')}")
                w.w(f"    Ссылка: {url}")
                w.w()

    conn.close()


def run_missed():
    print("  1/2. Missed Mates")
    report_missed_mates()
    print("  2/2. Missed Threats")
    report_missed_threats()