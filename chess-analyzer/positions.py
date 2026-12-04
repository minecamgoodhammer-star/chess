"""Position helpers: FEN parsing/validation, game state, PV -> SAN conversion.

Everything here is engine-agnostic. It only uses python-chess.
"""
from __future__ import annotations

from typing import Optional

import chess

# Human readable explanations for python-chess' board.status() flags.
_STATUS_MESSAGES = {
    "EMPTY": "The board is empty.",
    "NO_WHITE_KING": "White has no king.",
    "NO_BLACK_KING": "Black has no king.",
    "TOO_MANY_KINGS": "There is more than one king for a side.",
    "TOO_MANY_WHITE_PAWNS": "White has more than 8 pawns.",
    "TOO_MANY_BLACK_PAWNS": "Black has more than 8 pawns.",
    "PAWNS_ON_BACKRANK": "Pawns cannot stand on the first or last rank.",
    "TOO_MANY_WHITE_PIECES": "White has more than 16 pieces.",
    "TOO_MANY_BLACK_PIECES": "Black has more than 16 pieces.",
    "OPPOSITE_CHECK": "The side that is NOT to move is in check - that position is impossible.",
    "TOO_MANY_CHECKERS": "The king is attacked by too many pieces.",
    "IMPOSSIBLE_CHECK": "The check on the king is impossible.",
}
# Flags we silently repair instead of rejecting.
_REPAIRABLE = {"BAD_CASTLING_RIGHTS", "INVALID_EP_SQUARE"}


def parse_position(fen: Optional[str]) -> tuple[Optional[chess.Board], Optional[str]]:
    """Parse + sanitise a FEN. Returns (board, None) or (None, error message).

    Castling rights that do not match the pieces are removed and an en-passant
    square is kept only if an en-passant capture is actually legal. Positions an
    engine could choke on (no king, pawns on the back rank, side not to move
    in check, ...) are rejected with an explanation.
    """
    fen = (fen or "").strip()
    if not fen:
        return None, "Empty FEN."
    if len(fen) > 200:
        return None, "FEN is too long."
    try:
        board = chess.Board(fen)
    except ValueError as exc:
        return None, f"Invalid FEN: {exc}"

    board.castling_rights = board.clean_castling_rights()
    ep = board.ep_square
    board.ep_square = None

    status = board.status()
    problems = []
    for flag in chess.Status:
        if not flag or flag.name in _REPAIRABLE:
            continue
        if status & flag:
            problems.append(_STATUS_MESSAGES.get(flag.name or "", (flag.name or "invalid").replace("_", " ").lower()))
    if problems:
        return None, " ".join(problems)

    if ep is not None:
        board.ep_square = ep
        try:
            if not board.has_legal_en_passant():
                board.ep_square = None
        except Exception:
            board.ep_square = None
    return board, None


def position_info(board: chess.Board, legal: bool = True) -> dict:
    """JSON-friendly summary of a (valid) position."""
    terminal = None
    if board.is_checkmate():
        terminal = "checkmate"
    elif board.is_stalemate():
        terminal = "stalemate"
    info = {
        "ok": True,
        "fen": board.fen(),
        "turn": "w" if board.turn == chess.WHITE else "b",
        "in_check": board.is_check(),
        "terminal": terminal,
        "insufficient": board.is_insufficient_material(),
        "fullmove": board.fullmove_number,
    }
    if legal:
        info["legal"] = [m.uci() for m in board.legal_moves]
    return info


def pv_to_san(board: chess.Board, pv: list[chess.Move], limit: int = 16) -> tuple[list[str], list[str], str]:
    """Convert a principal variation to (uci list, san list, formatted text).

    Stops at the first move that is not legal (engines occasionally print
    garbage PVs for odd positions) so we never raise.
    """
    b = board.copy(stack=False)
    ucis: list[str] = []
    sans: list[str] = []
    parts: list[str] = []
    for i, mv in enumerate(pv[:limit]):
        try:
            if not b.is_legal(mv):
                break
            san = b.san(mv)
        except Exception:
            break
        if b.turn == chess.WHITE:
            parts.append(f"{b.fullmove_number}.\u00a0{san}")
        elif i == 0:
            parts.append(f"{b.fullmove_number}...\u00a0{san}")
        else:
            parts.append(san)
        ucis.append(mv.uci())
        sans.append(san)
        b.push(mv)
    return ucis, sans, " ".join(parts)
