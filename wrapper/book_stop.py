"""定跡停止局面 (BookStopFile)。

指定した局面に**一度でも到達した対局**では、それ以降の自分の手番で定跡を使わず、
エンジンに任せる。次の対局 (usinewgame) で元に戻る。

ファイルの書式 (1行1局面。# 以降はコメント):

    <b/w/x> position startpos moves 7g7f 3c3d ...
    <b/w/x> position sfen <SFEN> moves ...

- 先頭の b/w/x は「自分がどちらの手番で指している対局に効かせるか」。
  b=先手番のとき、w=後手番のとき、x=どちらでも。省略すると x。
- 到達の判定は盤面・手番・持駒の一致 (手数は見ない)。手順が違っても同じ局面なら到達。
  その局面が自分の手番か相手の手番かは問わない (対局の手順の途中に現れていればよい)。
- 判定は毎回 position コマンドの手順から行うので、対局途中でラッパーが再起動しても変わらない。

読めない・書式違反・指せない手を含むファイルは、丸ごと前の内容を維持する
(無人運用中の書き損じで、止めたい局面が黙って外れないように)。
"""

from __future__ import annotations

import cshogi  # type: ignore

from book_repo import board_sfen_main
from sfen_guard import validate_sfen

SIDES = ("b", "w", "x")


def position_sfen_main(text: str) -> str:
    """`[position] startpos|sfen ... [moves ...]` の終点を '<board> <turn> <hands>' にする。

    不正な SFEN・指せない手は ValueError (cshogi は黙って無視したり落ちたりするので自分で検証)。
    """
    parts = text.split()
    if parts and parts[0] == "position":
        parts = parts[1:]
    if not parts:
        raise ValueError("局面がありません")
    board = cshogi.Board()
    if parts[0] == "startpos":
        moves_idx = 1
    elif parts[0] == "sfen":
        moves_idx = parts.index("moves") if "moves" in parts else len(parts)
        sfen = " ".join(parts[1:moves_idx])
        error = validate_sfen(sfen)
        if error:
            raise ValueError(f"不正なsfen: {error}")
        board.set_sfen(sfen)
    else:
        raise ValueError(f"startpos か sfen で始めてください: {parts[0]!r}")
    if len(parts) > moves_idx:
        if parts[moves_idx] != "moves":
            raise ValueError(f"moves が必要です: {parts[moves_idx]!r}")
        for index, token in enumerate(parts[moves_idx + 1:], start=1):
            move = board.move_from_usi(token)
            if move == 0 or not board.is_legal(move):
                raise ValueError(f"{index}手目 {token!r} が指せません")
            board.push(move)
    return board_sfen_main(board)


def read_book_stops(path: str) -> tuple[tuple[str, str, int], ...]:
    """BookStopFile を読む。((side, sfen_main, 行番号), ...)。

    読めなければ OSError、書式違反は ValueError (呼び出し側が前の値を維持する)。
    """
    with open(path, encoding="utf-8-sig") as f:
        lines = f.read().splitlines()
    stops = []
    for lineno, raw in enumerate(lines, start=1):
        text = raw.split("#", 1)[0].strip()
        if not text:
            continue
        head, _, rest = text.partition(" ")
        side = "x"
        if head.lower() in SIDES:
            side, text = head.lower(), rest.strip()
        try:
            stops.append((side, position_sfen_main(text), lineno))
        except ValueError as e:
            raise ValueError(f"{lineno}行目: {e}") from None
    return tuple(stops)


class BookStops:
    def __init__(self, log=lambda msg: None):
        self.log = log
        self.path = ""
        self.stops: tuple[tuple[str, str, int], ...] = ()

    def load(self, path: str) -> None:
        """読み直す。読めない・書式違反なら前の内容を維持。"""
        if not path:
            if self.stops:
                self.log("[Book] BookStopFile 無効化: 定跡停止局面なし")
            self.path, self.stops = "", ()
            return
        try:
            stops = read_book_stops(path)
        except (OSError, ValueError) as e:
            self.log(f"[Book] BookStopFile を読めません (前の {len(self.stops)} 局面を維持): "
                     f"{path}: {e}")
            return
        if stops != self.stops or path != self.path:
            self.log(f"[Book] 定跡停止局面 ({path}): {len(stops)} 局面"
                     + (" (" + ", ".join(f"{n}行目={s}" for s, _, n in stops) + ")" if stops else ""))
        self.path, self.stops = path, stops

    def reached(self, side: str, position_counts) -> int | None:
        """この対局の手順に停止局面が現れていれば、その行番号。side は自分の手番 ('b'/'w')。"""
        for stop_side, sfen_main, lineno in self.stops:
            if stop_side in ("x", side) and position_counts.get(sfen_main, 0) > 0:
                return lineno
        return None
