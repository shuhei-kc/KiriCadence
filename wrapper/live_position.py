"""観戦用に、いまの対局の局面を logs/live-position.json に書き出す (X3 で追加)。

KiriCanvas の追従ツール (C:\\shogi\\tools\\kiricadence-watch) が読む。対局には関わらないので、
書けなくても何もしない (1 回だけ wrapper.log に残す)。

- 書くのは「実際に盤に現れた局面」だけ:
  - 通常の go (ponder でない) を受けたとき: GUI から来た position そのもの (相手の手まで入っている)
  - ponderhit を受けたとき: 先読みしていた position (予想が当たったので実際の局面になった)
  - GUI へ bestmove を返したとき: その position に自分の手を足したもの
- go ponder の position には相手がまだ指していない手が入っているので書かない。
  ponder の探索の bestmove (外れて止めた探索の残骸を含む) も、ponderhit の後でなければ書かない。
- 1 回の書き込みは一時ファイル + os.replace (読む側が書きかけを読まない)。
"""

from __future__ import annotations

import json
import os
import time


class LivePosition:
    def __init__(self, path: str | None, log=lambda msg: None):
        self.path = path
        self.log = log
        self.position = ""       # 最後に受けた position コマンド (正規化済み)
        self.pondering = False   # go ponder 中で、まだ ponderhit していない
        self.game_id = ""
        self._failed = False

    def newgame(self, game_id: str) -> None:
        self.game_id = game_id
        self.position = ""
        self.pondering = False

    def set_position(self, line: str) -> None:
        self.position = " ".join(line.split())

    def go(self, parts: list[str], game_id: str) -> None:
        self.game_id = game_id
        self.pondering = "ponder" in parts[1:]
        if self.pondering or any(tok in ("infinite", "mate") for tok in parts[1:]):
            return
        self._publish(self.position)

    def ponderhit(self) -> None:
        if self.pondering:
            self.pondering = False
            self._publish(self.position)

    def bestmove(self, line: str) -> None:
        parts = line.split()
        if self.pondering or len(parts) < 2 or not self.position:
            return
        move = parts[1]
        if move in ("resign", "win", "(none)"):
            return
        base = self.position
        self._publish(base + (" " if " moves" in base else " moves ") + move)

    def _publish(self, position: str) -> None:
        if not self.path or not position.startswith("position "):
            return
        record = {"ts": time.time(), "game_id": self.game_id, "position": position}
        tmp = f"{self.path}.{os.getpid()}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False))
            os.replace(tmp, self.path)
            self._failed = False
        except OSError as e:
            if not self._failed:
                self._failed = True
                self.log(f"[Live] 局面の書き出しに失敗 (対局は続行): {e}")
