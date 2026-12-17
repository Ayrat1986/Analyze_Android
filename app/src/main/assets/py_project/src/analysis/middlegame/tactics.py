# ============================================================
# analysis/middlegame/tactics.py (v28.2)
# FIX: Исправлена логика вилок (требуется >= 2 атакуемых фигур,
#      а не 1) и разделены зевнутые угрозы соперника (ответный ход)
#      и упущенные собственные тактические удары (best_move_uci).
# ============================================================
import io
from collections import defaultdict, Counter
import chess
import chess.pgn
from analysis.common import report_context
from .common import _conn, get_base_filter, PLAYER


def _open_game(pgn):
    if not pgn:
        return None
    try:
        return chess.pgn.read_game(io.StringIO(pgn))
    except Exception:
        return None


def _classify_fork(board_after: chess.Board, to_sq: chess.Square):
    """Возвращает 'fork_heavy', 'fork_minor' или None для хода в to_sq."""
    attacker = board_after.piece_at(to_sq)
    if not attacker:
        return None
    targets = board_after.attacks(to_sq)
    heavy = 0
    minor = 0
    for sq in targets:
        tgt = board_after.piece_at(sq)
        if tgt and tgt.color != attacker.color:
            if tgt.piece_type in (chess.QUEEN, chess.ROOK, chess.KING):
                heavy += 1
            elif tgt.piece_type in (chess.KNIGHT, chess.BISHOP):
                minor += 1
    total = heavy + minor
    if total < 2:
        return None
    if heavy >= 1:
        return "fork_heavy"
    return "fork_minor"


def report_tactical_motifs():
    conn = _conn()
    cur = conn.cursor()
    base = get_base_filter()

    cur.execute("PRAGMA table_info(blunders)")
    cols = {row[1] for row in cur.fetchall()}
    best_col = "b.best_move_uci" if "best_move_uci" in cols else "NULL"

    cur.execute(f"""
        SELECT b.game_url, b.move_num, {best_col}
        FROM blunders b JOIN games g ON g.url=b.game_url
        WHERE {base} AND b.is_berserk=0 AND b.is_instant=0
          AND b.is_my_blunder=1 AND b.loss_cp > 200
          AND b.move_num BETWEEN 11 AND 30
    """)
    blunders = cur.fetchall()
    by_url = defaultdict(dict)
    for url, mn, best_uci in blunders:
        by_url[url][mn] = best_uci

    cur.execute(f"SELECT url, pgn, white FROM games WHERE {base} AND pgn IS NOT NULL AND pgn != ''")
    games = cur.fetchall()

    motifs = Counter()
    analyzed = 0
    failed = 0

    for url, pgn, white in games:
        if url not in by_url:
            continue
        game = _open_game(pgn)
        if not game:
            failed += 1
            continue
        player_is_white = ((white or "").lower() == PLAYER.lower())
        board = game.board()
        target_moves = by_url[url]
        nodes = list(game.mainline())

        for idx, node in enumerate(nodes):
            move = node.move
            is_mine = (board.turn == player_is_white)
            current_move_num = board.fullmove_number

            if is_mine and current_move_num in target_moves:
                best_uci = target_moves[current_move_num]

                # 1. Проверяем, не упустили ли мы собственную вилку/шах в best_move
                if best_uci and best_uci != move.uci():
                    try:
                        best_mv = chess.Move.from_uci(best_uci)
                        if best_mv in board.legal_moves:
                            b_best = board.copy()
                            b_best.push(best_mv)
                            own_fork = _classify_fork(b_best, best_mv.to_square)
                            if own_fork:
                                motifs[f"missed_{own_fork}"] += 1
                            elif b_best.is_check():
                                motifs["missed_check"] += 1
                    except Exception:
                        pass

                # 2. Проверяем, что зевнули ответным ходом соперника
                after_my = board.copy()
                after_my.push(move)

                if idx + 1 < len(nodes):
                    opp_move = nodes[idx + 1].move
                    if opp_move in after_my.legal_moves:
                        is_cap = after_my.is_capture(opp_move)
                        after_opp = after_my.copy()
                        after_opp.push(opp_move)

                        opp_fork = _classify_fork(after_opp, opp_move.to_square)
                        if opp_fork:
                            motifs[f"allowed_{opp_fork}"] += 1
                        elif after_opp.is_check():
                            motifs["allowed_check"] += 1
                        elif is_cap:
                            motifs["hung_piece"] += 1

            board.push(move)
        analyzed += 1

    labels = {
        "hung_piece": "Зевнул фигуру / тактическое взятие",
        "allowed_check": "Зевнул ответный шах соперника",
        "allowed_fork_heavy": "Зевнул вилку на ферзя/ладью/короля",
        "allowed_fork_minor": "Зевнул вилку на лёгкие фигуры",
        "missed_fork_heavy": "Упустил свою вилку на тяжёлые фигуры",
        "missed_fork_minor": "Упустил свою вилку на лёгкие фигуры",
        "missed_check": "Упустил сильный промежуточный шах",
    }

    recs = {
        "hung_piece": "Перед ходом проверяй бой всех своих незащищённых фигур.",
        "allowed_check": "Перед ходом спрашивай: «есть ли у соперника шах или вскрышка?»",
        "allowed_fork_heavy": "Следи за полями коневых/пешечных вилок на короля, ферзя и ладьи.",
        "allowed_fork_minor": "Проверяй двойные удары соперника при связке своих лёгких фигур.",
        "missed_fork_heavy": "Ищи двойные удары на незащищённые тяжёлые фигуры соперника.",
        "missed_fork_minor": "Проверяй тактические удары по двум лёгким фигурам.",
        "missed_check": "Всегда считай форсированные шахи перед тихим ходом.",
    }

    with report_context("tactical_motifs") as w:
        w.w_separator(title="TACTICAL MOTIFS (миттельшпиль, 11–30 ход)")
        w.w(f"Партий: {analyzed}, битых PGN: {failed}")
        w.w()

        if not motifs:
            w.w("⚠️ Мотивы не найдены")
        else:
            w.w("📊 РАСПРЕДЕЛЕНИЕ:")
            for m, c in motifs.most_common(10):
                title = labels.get(m, m)
                w.w(f"  {title:<44} {c:>4}")
            w.w()

            top = motifs.most_common(1)[0][0]
            w.w(f"🎯 ГЛАВНОЕ: {labels.get(top, top)}")
            w.w(f"  → {recs.get(top, 'Тренируй тактику.')}")

    conn.close()