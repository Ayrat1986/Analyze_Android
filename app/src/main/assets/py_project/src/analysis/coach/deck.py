# ============================================================
# analysis/coach/deck.py — v28.4
# FIX: Обязательное наличие best_move_uci для каждой карточки
#      и валидация FEN через python-chess перед включением в колоду.
# ============================================================
import os
import sqlite3
import csv
from datetime import datetime, timezone, timedelta

import _common

try:
    import chess  # type: ignore
    _HAS_CHESS = True
except ImportError:
    _HAS_CHESS = False

DB_FILE = str(_common.BASE_DIR / "data" / "chess.db")
REPORTS_DIR = str(_common.REPORTS_DIR)


def _conn():
    return sqlite3.connect(DB_FILE)


def _to_san(fen: str, uci: str) -> str:
    """UCI → SAN через python-chess. Если недоступно — вернуть UCI."""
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


def _is_valid_training_pos(fen: str, played_uci: str, best_uci: str) -> bool:
    """Проверяет валидность FEN/ходов и отсекает позиции, где сыгранный ход ставит мат."""
    if not fen or not best_uci:
        return False
    if not _HAS_CHESS:
        return True
    try:
        board = chess.Board(fen)
        if not board.is_valid():
            return False
        best_mv = chess.Move.from_uci(best_uci)
        if best_mv not in board.legal_moves:
            return False
        if played_uci:
            played_mv = chess.Move.from_uci(played_uci)
            if played_mv in board.legal_moves:
                board.push(played_mv)
                if board.is_checkmate():
                    return False
        return True
    except Exception:
        return False


def report_daily_deck():
    if not os.path.exists(DB_FILE):
        print("⚠️ daily_deck пропущен.")
        return
    conn = _conn()
    cur = conn.cursor()

    cur.execute("PRAGMA table_info(blunders)")
    cols = {row[1] for row in cur.fetchall()}
    if "fen_before" not in cols:
        print("⚠️ daily_deck пропущен: нет blunders.fen_before.")
        conn.close()
        return
    has_pattern = "pattern_tag" in cols

    now = datetime.now(timezone.utc)
    ts_7d = int((now - timedelta(days=7)).timestamp())

    pattern_col = ", b.pattern_tag" if has_pattern else ", NULL AS pattern_tag"
    base_query = f"""
        SELECT b.fen_before, b.move_num, MIN(b.loss_cp, 1000) AS loss_capped,
               b.best_move_uci, b.move_uci {pattern_col},
               g.white, g.black, g.url, g.end_time
        FROM blunders b
        JOIN games g ON g.url = b.game_url
        WHERE g.is_lag=0 AND g.is_cheater=0
          AND b.is_my_blunder=1 AND b.is_berserk=0 AND b.is_instant=0
          AND b.loss_cp > 150
          AND b.fen_before IS NOT NULL AND b.fen_before != ''
          AND b.best_move_uci IS NOT NULL AND b.best_move_uci != ''
          AND (b.move_uci IS NULL OR b.move_uci != b.best_move_uci)
    """

    seen_fen = set()
    seen_url = set()

    def _select_block(rows, limit=10, max_per_pattern=2):
        selected = []
        pattern_counts = {}
        for row in rows:
            fen = row[0]
            best = row[3]
            played = row[4]
            pattern = row[5] if has_pattern else None
            url = row[8]

            if fen in seen_fen or url in seen_url:
                continue
            if not _is_valid_training_pos(fen, played, best):
                continue
            if pattern and pattern_counts.get(pattern, 0) >= max_per_pattern:
                continue

            seen_fen.add(fen)
            seen_url.add(url)
            if pattern:
                pattern_counts[pattern] = pattern_counts.get(pattern, 0) + 1
            selected.append(row)
            if len(selected) >= limit:
                break
        return selected

    # --- 1. Свежие (7 дней) ---
    cur.execute(
        base_query + " AND g.end_time >= ? ORDER BY loss_capped DESC, g.end_time DESC",
        (ts_7d,),
    )
    fresh = _select_block(cur.fetchall(), limit=10, max_per_pattern=2)

    # --- 2. Случайные из тяжёлых зевков (>= 300 CP) по всей истории ---
    cur.execute(
        base_query + " AND MIN(b.loss_cp, 1000) >= 300 ORDER BY RANDOM() LIMIT 500"
    )
    top_pool = cur.fetchall()
    random_sel = _select_block(top_pool, limit=10, max_per_pattern=2)

    # Фолбэк: если после фильтра по pattern_tag набралось меньше 10, добираем без лимита на паттерн
    if len(random_sel) < 10:
        extra = _select_block(top_pool, limit=10 - len(random_sel), max_per_pattern=99)
        random_sel.extend(extra)

    txt_path = os.path.join(REPORTS_DIR, "deck_latest.txt")
    csv_path = os.path.join(REPORTS_DIR, "deck_latest.csv")

    def fmt_date(ts):
        try:
            return datetime.fromtimestamp(ts).strftime("%d.%m.%y")
        except Exception:
            return "?"

    def _reason(category, pattern):
        if category == "fresh":
            return "свежая ошибка (≤7 дней)"
        if category == "random":
            return f"повтор мотива «{pattern}»" if pattern else "топ по CP"
        return category

    def _render_block(w, rows, category):
        if not rows:
            w(f" ⚠️ {category}: пусто.")
            w()
            return
        for i, row in enumerate(rows, 1):
            fen, mn, loss, best, played, pattern, wh, bl, url, ts = row
            w(f"  {i}. {wh[:15]} vs {bl[:15]} ({fmt_date(ts)}, ход {mn}, потеря {int(loss)} CP)")
            w(f"     Причина включения: {_reason(category, pattern)}")
            w(f"     FEN: {fen}")
            if played:
                w(f"     Сыграно: {_to_san(fen, played)}  (UCI {played})")
            if best:
                w(f"     Лучше:   {_to_san(fen, best)}  (UCI {best})")
            w(f"     Тренируй: https://lichess.org/analysis/standard/{fen.replace(' ', '_')}")
            w()

    with open(txt_path, "w", encoding="utf-8") as f:
        def w(line=""):
            print(line)
            f.write(line + "\n")

        w(f"Сформирована: {datetime.now().strftime('%Y-%m-%d %H:%M')}")
        w("Причина включения указана у каждой позиции. "
          "Не более 1 позиции из одной партии, не более 2 на pattern_tag в блоке.")
        w(f"Свежих (7 дней): {len(fresh)} | Случайных из топа: {len(random_sel)}")
        w()

        w(" РЕЖИМЫ ТРЕНИРОВКИ:")
        w("  A) Быстрый — 3 сек на позицию.")
        w("     Задача: назвать угрозу, шахи, взятия или тактический мотив.")
        w("  B) Расчётный — 30–60 сек на позицию (для 58+ ходов и эндшпилей).")
        w("     Задача: выбрать ход, объяснить план, проверить вариант.")
        w("  Оценка успеха: ✅ решено / ⚠️ частично / ❌ не решено.")
        w()

        w(" СВЕЖИЕ (последние 7 дней):")
        _render_block(w, fresh, "fresh")
        w(" СЛУЧАЙНЫЕ ИЗ ТОПА:")
        _render_block(w, random_sel, "random")

        w(" КАК ТРЕНИРОВАТЬ:")
        w("  1. Открой Lichess Analysis (ссылка у каждой позиции).")
        w("  2. НЕ смотри лучший ход сразу — попробуй найти сам.")
        w("  3. Сравни с Stockfish. Если ошибся — запиши, ПОЧЕМУ.")
        w("  4. Отметь результат (✅/⚠️/❌) — это основа для прогресса.")

    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        wr = csv.writer(f)
        wr.writerow([
            "category", "fen", "move_num", "loss_cp", "played_uci",
            "best_move_uci", "pattern_tag", "white", "black", "url", "end_time",
        ])
        for cat, rows in [("fresh", fresh), ("random", random_sel)]:
            for row in rows:
                fen, mn, loss, best, played, pattern, wh, bl, url, ts = row
                wr.writerow([
                    cat, fen, mn, int(loss), played or "", best or "",
                    pattern or "", wh, bl, url, ts,
                ])

    training_dir = os.path.join(REPORTS_DIR, "training")
    os.makedirs(training_dir, exist_ok=True)
    archive = os.path.join(training_dir, f"deck_{datetime.now().strftime('%Y-%m-%d')}.txt")
    try:
        import shutil
        shutil.copy2(txt_path, archive)
        print(f" Архив: {archive}")
    except Exception as e:
        print(f"⚠️ Архив не сохранён: {e}")

    print(f"\n✅ {txt_path}")
    print(f"✅ {csv_path}")
    conn.close()