# ============================================================
# analysis/openings/common.py (v29.1)
# Единый парсер ходов и конвертер UCI/SAN -> нумерованный SAN
# ============================================================
import re
import chess
import _common

REPORTS_DIR = str(_common.REPORTS_DIR)
PLAYER = _common.CONFIG.get("player", "")

_UCI_RE = re.compile(r"^[a-h][1-8][a-h][1-8][qrbnQRBN]?$")


def _parse_plies(raw_line, max_moves=20):
    """Разбирает строку ходов (UCI или SAN) и возвращает список легальных chess.Move."""
    if not raw_line:
        return []
    cleaned = re.sub(r"\{[^}]*\}", " ", str(raw_line))
    cleaned = re.sub(r"\([^)]*\)", " ", cleaned)
    raw_tokens = cleaned.split()

    tokens = []
    for tok in raw_tokens:
        if tok in ("1-0", "0-1", "1/2-1/2", "*"):
            break
        if re.match(r"^\d+\.(\.\.)?$", tok):
            continue
        tok = re.sub(r"^\d+\.(\.\.)?", "", tok)
        if tok:
            tokens.append(tok)

    board = chess.Board()
    moves = []
    for tok in tokens[:max_moves]:
        try:
            if _UCI_RE.match(tok):
                move = chess.Move.from_uci(tok.lower())
                if move not in board.legal_moves:
                    break
            else:
                move = board.parse_san(tok)
            moves.append(move)
            board.push(move)
        except Exception:
            break
    return moves


def _format_san_moves(moves, numbered=True):
    """Форматирует список chess.Move в нумерованный SAN."""
    if not moves:
        return ""
    board = chess.Board()
    san_parts = []
    for move in moves:
        san_parts.append(board.san(move))
        board.push(move)

    if not numbered:
        return " ".join(san_parts)

    formatted = []
    for i in range(0, len(san_parts), 2):
        move_no = i // 2 + 1
        w_m = san_parts[i]
        b_m = san_parts[i + 1] if i + 1 < len(san_parts) else ""
        formatted.append(f"{move_no}.{w_m} {b_m}".strip())
    return " ".join(formatted)


def _uci_to_san(uci_line, max_moves=20, numbered=True):
    """Переводит дебютную строку из UCI/SAN в '1.e4 d5 2.exd5 Qxd5' без обрыва ходов."""
    if not uci_line:
        return uci_line or "?"
    try:
        moves = _parse_plies(uci_line, max_moves=max_moves)
        if not moves:
            return str(uci_line)
        return _format_san_moves(moves, numbered=numbered)
    except Exception:
        return str(uci_line)