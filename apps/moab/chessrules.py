"""Chess rules for networked games (#370): what the server needs to know to keep a game honest, and nothing else.

A networked game is a move list the server holds. The server has to decide three things that the browser cannot be trusted with: is this move legal for the side to move, has the
game ended (checkmate, stalemate), and who won. This module is that decision, the same rule set the Chess cartridge plays (castling, promotion, check, checkmate, stalemate; no en
passant, no repetition or fifty-move draw, no insufficient-material draw: a game ends by mate, stalemate, resignation or an agreed draw), written once on the server so a forged
"checkmate" from a client records nothing.

Squares are (row, col) with row 0 the eighth rank, as in the cartridge. A move is the text "e2e4" (and "e7e8q" for a promotion: q, r, b or n), which is what the cartridge sends and what
the server stores. Pieces are letters: upper case white, lower case black, "." empty.

Where the cartridge's generator is looser than the rules (it lets a king castle through a square only a pawn attacks, and after its rook was captured), this module follows the rules of chess;
a move the cartridge offers and the server refuses is answered with "that move is not legal" and the board re-reads the game.
"""
import re
from dataclasses import dataclass

FILES = "abcdefgh"
START = ("rnbqkbnr", "pppppppp", "........", "........", "........", "........", "PPPPPPPP", "RNBQKBNR")
MOVE = re.compile(r"^([a-h][1-8])([a-h][1-8])([qrbn])?$")

KNIGHT = ((-2, -1), (-2, 1), (-1, -2), (-1, 2), (1, -2), (1, 2), (2, -1), (2, 1))
KING = ((-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1))
ROOK = ((-1, 0), (1, 0), (0, -1), (0, 1))
BISHOP = ((-1, -1), (-1, 1), (1, -1), (1, 1))


class IllegalMove(ValueError):
    """The text is not a move, or it is not a legal move in this position."""


@dataclass(frozen=True)
class Position:
    board: tuple  # 64 letters, index row * 8 + col
    turn: str  # "w" or "b"
    rights: frozenset  # castling rights still held: "K", "Q" (white), "k", "q" (black)


def start() -> Position:
    return Position(tuple("".join(START)), "w", frozenset("KQkq"))


def color_of(piece: str) -> str:
    return "w" if piece.isupper() else "b"


def square(text: str) -> int:
    return (8 - int(text[1])) * 8 + FILES.index(text[0])


def name(index: int) -> str:
    return FILES[index % 8] + str(8 - index // 8)


def _attacked(board, target: int, by: str) -> bool:
    """Is `target` attacked by a piece of colour `by`? A pawn attacks its two forward diagonals whether or not anything stands there."""
    row, col = divmod(target, 8)
    pawn, knight, king, bishop, rook, queen = ("P", "N", "K", "B", "R", "Q") if by == "w" else ("p", "n", "k", "b", "r", "q")
    step = 1 if by == "w" else -1  # a white pawn that attacks (row, col) stands one row below it
    for dc in (-1, 1):
        r, c = row + step, col + dc
        if 0 <= r < 8 and 0 <= c < 8 and board[r * 8 + c] == pawn:
            return True
    for dr, dc in KNIGHT:
        r, c = row + dr, col + dc
        if 0 <= r < 8 and 0 <= c < 8 and board[r * 8 + c] == knight:
            return True
    for dr, dc in KING:
        r, c = row + dr, col + dc
        if 0 <= r < 8 and 0 <= c < 8 and board[r * 8 + c] == king:
            return True
    for directions, pieces in ((ROOK, (rook, queen)), (BISHOP, (bishop, queen))):
        for dr, dc in directions:
            r, c = row + dr, col + dc
            while 0 <= r < 8 and 0 <= c < 8:
                found = board[r * 8 + c]
                if found != ".":
                    if found in pieces:
                        return True
                    break
                r += dr
                c += dc
    return False


def in_check(pos: Position, color: str | None = None) -> bool:
    color = color or pos.turn
    king = "K" if color == "w" else "k"
    return _attacked(pos.board, pos.board.index(king), "b" if color == "w" else "w")


def _pseudo(pos: Position):
    """Every move the side to move could make if leaving its king in check were allowed: (from, to, promotion or "")."""
    board, me = pos.board, pos.turn
    enemy = "b" if me == "w" else "w"
    for index, piece in enumerate(board):
        if piece == "." or color_of(piece) != me:
            continue
        row, col = divmod(index, 8)
        kind = piece.upper()
        if kind == "P":
            forward, start_row, last_row = (-1, 6, 0) if me == "w" else (1, 1, 7)
            targets = []
            if 0 <= row + forward < 8 and board[(row + forward) * 8 + col] == ".":
                targets.append((row + forward, col))
                if row == start_row and board[(row + 2 * forward) * 8 + col] == ".":
                    targets.append((row + 2 * forward, col))
            for dc in (-1, 1):
                r, c = row + forward, col + dc
                if 0 <= r < 8 and 0 <= c < 8 and board[r * 8 + c] != "." and color_of(board[r * 8 + c]) == enemy:
                    targets.append((r, c))
            for r, c in targets:
                for promo in ("q", "r", "b", "n") if r == last_row else ("",):
                    yield index, r * 8 + c, promo
        elif kind in "NK":
            for dr, dc in KNIGHT if kind == "N" else KING:
                r, c = row + dr, col + dc
                if 0 <= r < 8 and 0 <= c < 8 and (board[r * 8 + c] == "." or color_of(board[r * 8 + c]) == enemy):
                    yield index, r * 8 + c, ""
            if kind == "K":
                yield from _castles(pos, index)
        else:
            for dr, dc in (ROOK if kind == "R" else BISHOP if kind == "B" else ROOK + BISHOP):
                r, c = row + dr, col + dc
                while 0 <= r < 8 and 0 <= c < 8:
                    found = board[r * 8 + c]
                    if found == ".":
                        yield index, r * 8 + c, ""
                    else:
                        if color_of(found) == enemy:
                            yield index, r * 8 + c, ""
                        break
                    r += dr
                    c += dc


def _castles(pos: Position, king_at: int):
    """Castling: the king on its square, the rook on its corner, the right still held, the squares between empty, and the king not in, through or into check."""
    me = pos.turn
    home = 60 if me == "w" else 4
    if king_at != home or in_check(pos):
        return
    enemy = "b" if me == "w" else "w"
    board = pos.board
    rook = "R" if me == "w" else "r"
    for right, rook_at, between, passes, lands in (("K" if me == "w" else "k", home + 3, (home + 1, home + 2), home + 1, home + 2), ("Q" if me == "w" else "q", home - 4, (home - 1, home - 2, home - 3), home - 1, home - 2)):
        if right in pos.rights and board[rook_at] == rook and all(board[i] == "." for i in between) and not _attacked(board, passes, enemy) and not _attacked(board, lands, enemy):
            yield king_at, lands, ""


def apply(pos: Position, move: tuple) -> Position:
    """The position after a move already known to be legal (no check of legality here: the stored move list was validated one move at a time)."""
    source, target, promo = move
    board = list(pos.board)
    piece = board[source]
    rights = set(pos.rights)
    if piece.upper() == "K":
        rights -= set("KQ" if piece == "K" else "kq")
        if abs(target - source) == 2:  # castling: the rook crosses over
            rook_from, rook_to = (target + 1, target - 1) if target > source else (target - 2, target + 1)
            board[rook_to], board[rook_from] = board[rook_from], "."
    for corner, right in ((56, "Q"), (63, "K"), (0, "q"), (7, "k")):  # a rook leaving a corner, or being taken on it, ends that castling
        if source == corner or target == corner:
            rights.discard(right)
    board[target] = (promo.upper() if piece.isupper() else promo) if promo else piece
    board[source] = "."
    return Position(tuple(board), "b" if pos.turn == "w" else "w", frozenset(rights))


def legal(pos: Position) -> list:
    out = []
    for move in _pseudo(pos):
        after = apply(pos, move)
        if not in_check(after, pos.turn):
            out.append(move)
    return out


def parse(text: str) -> tuple:
    found = MOVE.match(text) if isinstance(text, str) else None
    if not found:
        raise IllegalMove("a move is written like e2e4, or e7e8q for a promotion")
    return square(found.group(1)), square(found.group(2)), found.group(3) or ""


def play(pos: Position, text: str) -> Position:
    """The position after `text`, or IllegalMove when the move is not one of the side to move's legal moves."""
    move = parse(text)
    if move not in legal(pos):
        raise IllegalMove("that move is not legal")
    return apply(pos, move)


def replay(moves) -> Position:
    """The position a stored move list reaches. The list was checked move by move when it was recorded, so this only applies it."""
    pos = start()
    for text in moves:
        pos = apply(pos, parse(text))
    return pos


def outcome(pos: Position) -> str | None:
    """How the game stands for the side to move: "checkmate", "stalemate", or None while play goes on."""
    if legal(pos):
        return None
    return "checkmate" if in_check(pos) else "stalemate"
