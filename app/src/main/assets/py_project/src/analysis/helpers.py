# ============================================================
# analysis/helpers.py (v28.2)
# FIX:
# 1. Обработка mate_n == 0 в _mate_for_player() (исключает ложный
#    allowed_opponent_mate при собственном мате на доске).
# 2. Учёт чистого баланса материала (net_loss) в describe_blunder()
#    и корректные окончания множественного числа.
# ============================================================
import math
import chess
import chess.pgn

PIECE_NAMES_RU = {
    chess.QUEEN: "ферзь",
    chess.ROOK: "ладья",
    chess.BISHOP: "слон",
    chess.KNIGHT: "конь",
    chess.PAWN: "пешка",
    chess.KING: "король",
}
PIECE_GENITIVE_PLURAL_RU = {
    chess.QUEEN: "ферзей",
    chess.ROOK: "ладей",
    chess.BISHOP: "слонов",
    chess.KNIGHT: "коней",
    chess.PAWN: "пешек",
    chess.KING: "королей",
}
PIECE_VALUES = {
    chess.QUEEN: 900,
    chess.ROOK: 500,
    chess.BISHOP: 300,
    chess.KNIGHT: 300,
    chess.PAWN: 100,
    chess.KING: 10000,
}


def get_opening_name(game: chess.pgn.Game) -> str:
    eco = game.headers.get("ECO", "")
    eco_url = game.headers.get("ECOUrl", "")
    if eco_url:
        name = eco_url.split("/")[-1].replace("-", " ")
        return f"{eco} {name}"
    return eco if eco else "Unknown"


def get_result_info(game, player_is_white):
    result = game.headers.get("Result", "?")
    termination = game.headers.get("Termination", "?").lower()
    won = (result == "1-0") if player_is_white else (result == "0-1")
    draw = (result == "1/2-1/2")
    if draw:
        return {"won": False, "draw": True, "reason": "ничья", "termination": termination}
    if "time" in termination or "timeout" in termination:
        reason = "просрочка"
    elif "checkmate" in termination or "mate" in termination:
        reason = "мат"
    elif "resign" in termination:
        reason = "сдача"
    elif "abandon" in termination:
        reason = "отключение"
    else:
        reason = termination or "unknown"
    return {"won": won, "draw": False, "reason": reason, "termination": termination}


def material(board: chess.Board, color: bool) -> int:
    return sum(len(board.pieces(pt, color)) * val for pt, val in PIECE_VALUES.items())


def calculate_accuracy(avg_cp_loss) -> float:
    if avg_cp_loss is None:
        return 0.0
    return max(0.0, min(100.0, 100 * math.exp(-0.002 * avg_cp_loss)))


def _mate_for_player(
    score,
    my_color: bool,
    mate_zero_for_player: bool | None = None,
) -> bool | None:
    """True — мат в пользу игрока, False — против, None — не мат."""
    if score is None or not score.is_mate():
        return None
    mate_n = score.mate()
    if mate_n is None:
        return None
    if mate_n == 0:
        return mate_zero_for_player
    return (mate_n > 0) == (my_color == chess.WHITE)


def describe_blunder(
    board_before,
    board_after_response,
    my_color,
    loss,
    eval_before,
    eval_after,
    score_before,
    score_after,
    score_after_response=None,
):
    """
    Возвращает (описание, тег).
    Теги: missed_own_mate / allowed_opponent_mate / lost_queen /
          lost_piece / positional / blunder.
    """
    # 1. Матовые признаки (с учетом цвета и позиции мата на доске)
    mate_before = _mate_for_player(score_before, my_color, mate_zero_for_player=None)
    mate_after = _mate_for_player(score_after, my_color, mate_zero_for_player=True)

    if mate_before is True and mate_after is not True:
        return "упущен свой мат", "missed_own_mate"
    if mate_after is False and mate_before is not False:
        return "допущен мат соперника", "allowed_opponent_mate"

    if score_after_response is not None:
        mate_resp = _mate_for_player(score_after_response, my_color, mate_zero_for_player=False)
        if mate_after is False and mate_resp is not False:
            return "допущен мат соперника", "allowed_opponent_mate"
        if mate_before is True and mate_resp is not True and mate_after is not True:
            return "упущен свой мат", "missed_own_mate"

    # 2. Потеря материала (с проверкой чистого материального баланса)
    opp_color = not my_color
    my_diff = material(board_before, my_color) - material(board_after_response, my_color)
    opp_diff = material(board_before, opp_color) - material(board_after_response, opp_color)
    net_loss = my_diff - opp_diff

    if net_loss >= 250 and loss > 300:
        lost_pieces = []
        for pt, val in PIECE_VALUES.items():
            if pt == chess.KING:
                continue
            before_count = len(board_before.pieces(pt, my_color))
            after_count = len(board_after_response.pieces(pt, my_color))
            if after_count < before_count:
                lost_pieces.append((pt, before_count - after_count, val))
        if lost_pieces:
            lost_pieces.sort(key=lambda x: x[2], reverse=True)
            pt, count, val = lost_pieces[0]
            if pt == chess.QUEEN and net_loss < 650 and opp_diff > 0:
                return "невыгодный размен ферзя", "lost_piece"
            piece_name = PIECE_NAMES_RU.get(pt, "фигура")
            tag = "lost_queen" if pt == chess.QUEEN else "lost_piece"
            if count > 1:
                plural_name = PIECE_GENITIVE_PLURAL_RU.get(pt, "фигур")
                return f"потеря {count} {plural_name}", tag
            return f"потеря {piece_name}", tag

    # 3. Позиционные
    if loss > 500:
        return "позиционный провал", "positional"
    if loss > 300:
        return "позиционная ошибка", "positional"
    return "зевок", "blunder"