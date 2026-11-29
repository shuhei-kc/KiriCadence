"""観戦用に、いまの対局の局面を logs/live-position.json に書き出す。

外部の観戦・追従ツールが読む。対局には関わらないので、
書けなくても何もしない (失敗が続いたら 1 回だけ wrapper.log に残す)。

- 書くのは「実際に盤に現れた局面」だけ:
  - 対局の go (時計つき。ponder でない) を受けたとき: GUI から来た position そのもの (相手の手まで入っている)
  - ponderhit を受けたとき: 先読みしていた position (予想が当たったので実際の局面になった)
  - GUI へ bestmove を返したとき: その position に自分の手を足したもの
- go ponder の position には相手がまだ指していない手が入っているので書かない。
  ponder の探索の bestmove (外れて止めた探索の残骸を含む) も、ponderhit の後でなければ書かない。
- **検討 (go infinite / go mate / 時計の無い go) は対局ではないので、何も書かない。**
  止めたときに返る bestmove も「指した手」ではないので書かない。
- 書き込みは別スレッドで行う (USI の応答を待たせない)。一時ファイル + os.replace で置き換える
  (読む側が書きかけを読まない)。読む側がちょうど開いていると置き換えが拒否されるので、
  少し待ってやり直す。その間に新しい局面が来たら、古いほうは捨てて新しいほうを書く。
"""

from __future__ import annotations

import json
import os
import threading
import time

#: 置き換えが拒否されたときに、やり直す間隔 (秒) と回数。合わせて 3 秒ほど粘る
RETRY_INTERVAL = 0.05
RETRY_COUNT = 60
#: 対局の go に付く時計の指定 (main.py の「対局の go」の見分けと同じ)
CLOCK_TOKENS = ("btime", "wtime", "byoyomi", "movetime")


class LivePosition:
    def __init__(self, path: str | None, log=lambda msg: None):
        self.path = path
        self.log = log
        self.position = ""       # 最後に受けた position コマンド (正規化済み)
        self.pondering = False   # go ponder 中で、まだ ponderhit していない
        self.game_go = False     # 最後の go が対局の go (検討ではない) か
        self.game_id = ""
        self._failed = False
        self._pending: dict | None = None
        self._wake = threading.Condition()
        self._thread: threading.Thread | None = None

    def newgame(self, game_id: str) -> None:
        self.game_id = game_id
        self.position = ""
        self.pondering = False
        self.game_go = False

    def set_position(self, line: str) -> None:
        self.position = " ".join(line.split())

    def go(self, parts: list[str], game_id: str) -> None:
        self.game_id = game_id
        args = parts[1:]
        self.game_go = (not any(tok in ("infinite", "mate") for tok in args)
                        and any(tok in CLOCK_TOKENS for tok in args))
        self.pondering = self.game_go and "ponder" in args
        if not self.game_go or self.pondering:
            return
        self._publish(self.position)

    def ponderhit(self) -> None:
        if self.game_go and self.pondering:
            self.pondering = False
            self._publish(self.position)

    def bestmove(self, line: str) -> None:
        parts = line.split()
        if not self.game_go or self.pondering or len(parts) < 2 or not self.position:
            return
        move = parts[1]
        if move in ("resign", "win", "(none)"):
            return
        base = self.position
        self._publish(base + (" " if " moves" in base else " moves ") + move)

    # -- 書き込み (別スレッド) ---------------------------------------------------

    def _publish(self, position: str) -> None:
        if not self.path or not position.startswith("position "):
            return
        record = {"ts": time.time(), "game_id": self.game_id, "position": position}
        with self._wake:
            self._pending = record          # まだ書けていない古い局面は捨てる
            if self._thread is None:
                self._thread = threading.Thread(target=self._writer, name="live-position", daemon=True)
                self._thread.start()
            self._wake.notify()

    def flush(self, timeout: float = 5.0) -> bool:
        """書き込み待ちが無くなるまで待つ (テスト用)。"""
        until = time.monotonic() + timeout
        with self._wake:
            while self._pending is not None or self._writing:
                left = until - time.monotonic()
                if left <= 0:
                    return False
                self._wake.wait(min(left, 0.05))
        return True

    _writing = False

    def _writer(self) -> None:
        while True:
            with self._wake:
                while self._pending is None:
                    self._wake.wait()
                record, self._pending = self._pending, None
                self._writing = True
            try:
                self._write(record)
            except Exception as e:  # 観戦用の書き出しでラッパーを落とさない
                self.log(f"[Live] 予期しないエラー (対局は続行): {e!r}")
            finally:
                with self._wake:
                    self._writing = False
                    self._wake.notify_all()

    def _write(self, record: dict) -> None:
        tmp = f"{self.path}.{os.getpid()}.tmp"
        error: OSError | None = None
        for attempt in range(RETRY_COUNT):
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    f.write(json.dumps(record, ensure_ascii=False))
                os.replace(tmp, self.path)
                self._failed = False
                return
            except OSError as e:
                error = e
            with self._wake:
                if self._pending is not None:    # 新しい局面が来た。こちらはやめて、そちらを書く
                    return
            time.sleep(RETRY_INTERVAL)
        if not self._failed:
            self._failed = True
            self.log(f"[Live] 局面の書き出しに失敗 (対局は続行): {error}")
