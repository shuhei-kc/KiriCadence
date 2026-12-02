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
- 自分が指した手には、その手を決めた探索の最後の評価値と読み筋を添える (notes。手数 → {score, pv})。
  GUI へ返した info 行 (エンジンのものも、定跡で指したときのものも) から拾う。評価値は指した側から見た値で、
  読み筋は USI のまま (先頭はふつう指した手)。対局の最初から覚えておき、毎回まとめて書く。
  last_cp は、その探索で最後に出た cp の評価値 (詰みを読み切ると score は mate になるが、これは残る。
  ShogiHome が floodgate へ送る評価値と同じもの。cp が 1 回も出なければ無い)。
- 書き込みは別スレッドで行う (USI の応答を待たせない)。一時ファイル + os.replace で置き換える
  (読む側が書きかけを読まない)。読む側がちょうど開いていると置き換えが拒否されるので、
  少し待ってやり直す。その間に新しい局面が来たら、古いほうは捨てて新しいほうを書く。
"""

from __future__ import annotations

import json
import os
import re
import threading
import time

#: 置き換えが拒否されたときに、やり直す間隔 (秒) と回数。合わせて 3 秒ほど粘る
RETRY_INTERVAL = 0.05
RETRY_COUNT = 60
#: 対局の go に付く時計の指定 (main.py の「対局の go」の見分けと同じ)
CLOCK_TOKENS = ("btime", "wtime", "byoyomi", "movetime")
#: 読み筋として覚える手の形と、覚える手数の上限
USI_MOVE = re.compile(r"[1-9][a-i][1-9][a-i]\+?|[PLNSGBR]\*[1-9][a-i]")
PV_MAX = 40


class LivePosition:
    def __init__(self, path: str | None, log=lambda msg: None):
        self.path = path
        self.log = log
        self.position = ""       # 最後に受けた position コマンド (正規化済み)
        self.pondering = False   # go ponder 中で、まだ ponderhit していない
        self.game_go = False     # 最後の go が対局の go (検討ではない) か
        self.game_id = ""
        self._info: dict | None = None        # いまの探索の最新の評価値・読み筋
        self._notes: dict[str, dict] = {}     # この対局で自分が指した手の評価値・読み筋 (手数 → {score, pv})
        self._failed = False
        self._pending: dict | None = None
        self._wake = threading.Condition()
        self._thread: threading.Thread | None = None

    def newgame(self, game_id: str) -> None:
        self.game_id = game_id
        self.position = ""
        self.pondering = False
        self.game_go = False
        self._info = None
        self._notes = {}

    def set_position(self, line: str) -> None:
        self.position = " ".join(line.split())

    def go(self, parts: list[str], game_id: str) -> None:
        if game_id != self.game_id:
            self._notes = {}
        self.game_id = game_id
        self._info = None                # 前の探索の読み筋を、次の手に付けない
        args = parts[1:]
        self.game_go = (not any(tok in ("infinite", "mate") for tok in args)
                        and any(tok in CLOCK_TOKENS for tok in args))
        self.pondering = self.game_go and "ponder" in args
        if not self.game_go or self.pondering:
            return
        self._publish(self.position)

    def observe(self, line: str) -> None:
        """GUI へ返す info 行から、いまの探索の最新の評価値と読み筋 (multipv 1) を覚える。"""
        if " pv " not in line and " score " not in line:
            return
        parts = line.split()
        if len(parts) < 2 or parts[0] != "info" or parts[1] == "string":
            return
        if "multipv" in parts:
            i = parts.index("multipv")
            if i + 1 < len(parts) and parts[i + 1] != "1":
                return
        # 行に無い項目は、同じ探索の前の行のものを持ち越す (ShogiHome が floodgate へ送るコメントと同じ作り)
        note: dict = dict(self._info) if self._info else {}
        if "score" in parts:
            i = parts.index("score")
            if i + 2 < len(parts) and parts[i + 1] in ("cp", "mate"):
                note["score"] = f"{parts[i + 1]} {parts[i + 2]}"
                if parts[i + 1] == "cp" and re.fullmatch(r"-?\d+", parts[i + 2]):
                    note["last_cp"] = parts[i + 2]      # 詰みを読み切ったあとも残る
        pv = []
        if "pv" in parts:
            for tok in parts[parts.index("pv") + 1:]:
                if not USI_MOVE.fullmatch(tok):
                    break
                pv.append(tok)
                if len(pv) >= PV_MAX:
                    break
        elif "currmove" in parts:
            i = parts.index("currmove")
            if i + 1 < len(parts) and USI_MOVE.fullmatch(parts[i + 1]):
                pv.append(parts[i + 1])
        if pv:
            note["pv"] = " ".join(pv)
        if note:
            self._info = note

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
        after = base + (" " if " moves" in base else " moves ") + move
        if self._info:
            words = after.split()
            self._notes[str(len(words) - words.index("moves") - 1)] = self._info
            self._info = None
        self._publish(after)

    # -- 書き込み (別スレッド) ---------------------------------------------------

    def _publish(self, position: str) -> None:
        if not self.path or not position.startswith("position "):
            return
        record = {"ts": time.time(), "game_id": self.game_id, "position": position}
        if self._notes:
            record["notes"] = dict(self._notes)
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
