"""KiriCadence 定跡USIラッパー本体 (DESIGN.md §8)。

go を受けたらまず book/ の優先定跡を判定し、ヒットしたらエンジンには
転送せず直接 bestmove を返す。定跡が介入するのは時間制御付きの通常対局
go のみで、go infinite / go mate は素通し。go ponder は素通しして
ponderhit の瞬間に定跡を確認する。

状態: IDLE / SEARCH (goを転送し bestmove/checkmate 待ち) /
RECOVERY (エンジン再起動中 — この間のエンジン出力はGUIへ中継しない)。

状態機械の構造は custom_engine3 v2.1〜v3 (複数回の査読で実バグを潰した
実績のあるもの) を踏襲し、csa.db 前例段を削除、定跡段を book_repo に
差し替えた。
"""

from __future__ import annotations

import os
import sys
import threading
import time
import random
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import cshogi  # type: ignore

from book_repo import (BookRepository, board_sfen_main, MISS_NO_MOVES,
                       MISS_TERMINAL_ONLY, MISS_ILLEGAL_ONLY, MISS_DEPTH_GATE)
from config import Config, ConfigError, load_config, reload_book_settings
from decision_log import DecisionLogger
from engine_proxy import EngineProxy
from selector import make_tie_breaker
from sfen_guard import validate_sfen
from task_emitter import TaskEmitter
from bookminer_live import LiveBookMiner
from book_stop import BookStops
from live_position import LivePosition
from resign import ResignJudge

VERSION = "1.3"

IDLE, SEARCH, RECOVERY = 0, 1, 2

#: エンジン再起動のリトライ回数 (1発勝負で resign しない。§8)
RECOVERY_ATTEMPTS = 3
#: 再起動ハンドシェイクの応答待ち上限 (超えたらエンジンを殺して失敗扱い)。
#: readyok は評価関数ロードで時間がかかり得るため長めに取る。
USIOK_TIMEOUT = 30.0
READYOK_TIMEOUT = 180.0
#: reader ループで連続エラーがこの回数に達したら読み取りを諦める
#: (壊れたハンドルでの無限スピンを避ける)。
READER_MAX_ERRORS = 20
BOOK_PV_TIME_LIMIT_S = 0.2

OWN_OPTIONS = (
    "option name BookEnabled type check default true",
)

#: 決定ログの一括miss理由 (§5.1)
REASON_REPETITION = "repetition_guard"
REASON_BOOK_STOP = "book_stop"

# These misses still prove that an applicable book contains this position.
REGISTERED_BOOK_MISSES = frozenset((MISS_NO_MOVES, MISS_TERMINAL_ONLY,
                                   MISS_ILLEGAL_ONLY, MISS_DEPTH_GATE))


def history_return_move(board, counts, hit, misses):
    """White may return to an exact past position with ANY legal move.

    Book membership is required, but value/depth/count filters do not limit
    the returning move. Keys include side and hands, and never use flipping.
    """
    if board.turn != cshogi.WHITE:
        return None
    if hit is None and not any(r in REGISTERED_BOOK_MISSES
                               for r in misses.values()):
        return None
    # An irreversible move cannot match; on ordinary positions this is only
    # a few dozen cheap board copies, with no further book I/O or search.
    for usi in sorted(cshogi.move_to_usi(m) for m in board.legal_moves):
        child = board.copy()
        child.push_usi(usi)
        if counts.get(board_sfen_main(child), 0):
            # 自分の連続王手で戻る手は、繰り返すと反則負けになるので選ばない。
            if perpetual_check_return(board, usi):
                continue
            return usi
    return None


def perpetual_check_return(board, usi) -> bool:
    """usi を指すと「指した側の連続王手」で既出局面へ戻るなら True。

    連続王手の千日手は王手を掛け続けた側の負け。同じ局面が直前に現れた所まで
    さかのぼり、その間の自分の手がすべて王手だったかを見る (途中に王手でない手が
    1つでもあれば普通の千日手)。規則は最初の出現からの連続を問うので、直前の1周
    だけで判定するのは安全側 (危ない手を見逃さない)。

    board は position から指し手を積んで作った盤 (履歴つき) であること。
    copy() は履歴ごと写すので、元の盤は変えない。
    """
    child = board.copy()
    move = child.move_from_usi(usi)
    if not move or not child.is_legal(move):
        return False
    child.push(move)
    if not child.is_check():
        return False
    target = board_sfen_main(child)
    for _ in range(len(child.history) // 2):
        child.pop()     # 自分の手を戻す
        child.pop()     # 相手の手を戻す → 自分が指した直後の局面
        if board_sfen_main(child) == target:
            return True
        if not child.is_check():
            return False
    return False


def resend_go_line(line: str, *, pondering: bool, black: bool | None,
                   elapsed_ms: int) -> str:
    """エンジン再起動後に送り直す go を組み立てる。

    - 先読みが的中済み (pondering=False) なら ``ponder`` を外す。残したまま送ると、
      エンジンはもう来ない ponderhit を待ち続ける。
    - 自分の時計が動き始めてからの経過 (elapsed_ms) を、手番側の持ち時間から引く。
      持ち時間で足りない分は秒読みから引く。movetime からも引く。
      先読み中 (pondering=True) は時計が動いていないので引かない。

    数として読めない値や手番が分からないとき (black=None) は、その部分に触らない。
    """
    parts = line.split()
    cut = parts.index("searchmoves") if "searchmoves" in parts else len(parts)
    head, tail = parts[:cut], parts[cut:]
    if pondering:
        return line
    head = [tok for tok in head if tok != "ponder"]
    rest = max(0, int(elapsed_ms))

    def value_of(key):
        try:
            index = head.index(key)
            return index, int(head[index + 1])
        except (ValueError, IndexError):
            return None

    if rest and black is not None:
        clock = value_of("btime" if black else "wtime")
        if clock is not None:
            index, remaining = clock
            used = min(max(remaining, 0), rest)
            head[index + 1] = str(remaining - used)
            # 持ち時間で引き切れなかった分だけ秒読みへ回す。
            overflow = rest - used
            byoyomi = value_of("byoyomi")
            if overflow and byoyomi is not None and byoyomi[1] > 0:
                head[byoyomi[0] + 1] = str(max(1, byoyomi[1] - overflow))
    if rest:
        movetime = value_of("movetime")
        if movetime is not None and movetime[1] > 0:
            head[movetime[0] + 1] = str(max(1, movetime[1] - rest))
    return " ".join(head + tail)


def black_book_return_target(board, counts, usi):
    """Reject the selected Black book move if its exact child is in history."""
    if board.turn != cshogi.BLACK:
        return None
    child = board.copy()
    move = child.move_from_usi(usi)
    if not move or not child.is_legal(move):
        return None
    child.push(move)
    target = board_sfen_main(child)
    return target if counts.get(target, 0) else None


class Wrapper:
    def __init__(self, config: Config):
        self.config = config
        os.makedirs(config.log_dir, exist_ok=True)
        self.log_path = os.path.join(config.log_dir, "wrapper.log")
        self.log(f"=== KiriCadence v{VERSION} started (pid={os.getpid()}) ===")
        self.log(f"[Config] {config.config_path}")
        self.log(f"[Config] TieBreak={config.tie_break} BookDepthBonus={config.book_depth_bonus} "
                 f"BookPVMaxPly={config.book_pv_max_ply} "
                 f"BookEdgePawnLast={int(config.book_edge_pawn_last)} "
                 f"BookPawn44Last={int(config.book_pawn_44_last)} "
                 f"BookPawnSacLast={int(config.book_pawn_sac_last)} "
                 f"BookDepthTie={int(config.book_depth_tie)}")

        self.engine = EngineProxy(config.engine_path, config.engine_encoding,
                                  self.log)
        self.repo = BookRepository(self.log)
        self.repo.refresh(config.book_dir, config.book_ignore_file,
                          config.book_side_file)
        self.book_stops = BookStops(self.log)
        self.book_stops.load(config.book_stop_file)
        self.tie_breaker = make_tie_breaker(config.tie_break)
        self.decisions = DecisionLogger(
            os.path.join(config.log_dir, "decisions.jsonl"), self.log)
        self.rng = random.Random()
        self.live_bookminer = LiveBookMiner(config, self.log)
        self.live_position = LivePosition(os.path.join(config.log_dir, "live-position.json"), self.log)
        self.resign = ResignJudge(self.log)
        self.resign.load(config.resign_file)
        if config.bookminer_live:
            self.log(f'[BookMinerLive] 有効: 定跡離脱を即時送信（件数制限なし） work={config.bookminer_work}')
        self._book_probe_state = 'skip'
        self._book_probe_hit = None
        self._live_game_go = False
        self._live_game_active = False
        # 対局中に勝敗が見えた時点で定跡修正タスクを積む (連携骨格)
        self.task_emitter = TaskEmitter(config.task_dir,
                                        config.task_eval_threshold,
                                        config.task_emit_on, self.log)
        if self.task_emitter.enabled:
            self.log(f"[Task] 連携有効: {config.task_dir} "
                     f"(閾値 {config.task_eval_threshold} / "
                     f"条件 {config.task_emit_on})")

        # --- 状態 ---
        self.state = IDLE
        self.state_lock = threading.Lock()
        self.print_lock = threading.Lock()
        self.recovery_lock = threading.Lock()
        self.in_usi_handshake = False
        self.recovered_this_search = False
        # 放棄した探索の残骸bestmove/checkmateを握りつぶすフラグ
        self.suppress_next_bestmove = False

        # --- 局面追跡 ---
        self.board = None                      # cshogi.Board
        self.ply = 0                           # 対局開始からの消化手数
        self.position_counts: Counter = Counter()  # 手数なしSFEN -> 出現回数
        self.tracking_ok = False

        # --- 再起動リプレイ用 ---
        self.last_position_cmd: str | None = None
        self.last_go_cmd: str | None = None
        # 送り直す go を組み立てるための、いまの探索の状態 (state_lock で守る)。
        self.go_pondering = False              # 先読み中で、まだ的中していない
        self.go_clock_start: float | None = None   # 自分の時計が動き始めた時刻
        self.go_black: bool | None = None      # その go の手番 (追跡できないとき None)
        self.go_searchmoves = False            # searchmoves つき (定跡を引かない)
        self.stop_requested = False            # この探索に stop が来ている
        self.game_started = False
        self.option_journal: dict[str, str] = {}   # name -> setoption行
        self.button_options: set[str] = set()

        # --- 自前オプション ---
        self.book_enabled = True
        self._engine_option_notes: set[str] = set()

        self.reader_thread: threading.Thread | None = None

    # -- 基盤 ---------------------------------------------------------------

    def log(self, message: str) -> None:
        if not self.log_path:
            return
        try:
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%m-%d %H:%M:%S')} {message}\n")
        except OSError:
            pass

    def send_gui(self, *lines: str) -> None:
        with self.print_lock:
            for line in lines:
                print(line)
            sys.stdout.flush()
        for line in lines:
            if line.startswith("bestmove "):
                self._live(self.live_position.bestmove, line)
            elif line.startswith("info "):
                self._live(self.live_position.observe, line)

    def _live(self, fn, *args) -> None:
        """観戦用の書き出し (live_position.py)。対局を止めないよう例外は握る。"""
        try:
            fn(*args)
        except Exception as e:
            self.log(f"[Live] 予期しないエラー (対局は続行): {e!r}")

    def _start_reader(self) -> None:
        self.reader_thread = threading.Thread(target=self._engine_reader,
                                              daemon=True)
        self.reader_thread.start()

    # -- エンジン出力 (reader thread) ----------------------------------------

    def _engine_reader(self) -> None:
        """エンジン出力の中継ループ。

        **ループ本体を丸ごと例外捕捉する**のが要点 (v1.3)。このスレッドが
        死ぬと以降エンジン出力が一切GUIへ流れず、無音のハングになる。
        行の解釈だけでなく、read_line (プロセスハンドルの差し替えと競合し得る)
        と EOF処理 (再起動・監視タイマーを伴う重い経路) も保護対象に含める。
        """
        errors = 0
        while True:
            try:
                line = self.engine.read_line()
                if not line:
                    if self._handle_engine_eof():
                        errors = 0
                        continue
                    return
                line = line.rstrip("\r\n")
                if line.strip():   # 空白のみの行は head 抽出で落ちるので捨てる
                    self._handle_engine_line(line)
                errors = 0
            except Exception as e:
                errors += 1
                self.log(f"[Engine] 出力処理で予期しないエラー "
                         f"({errors}/{READER_MAX_ERRORS}, 継続): {e!r}")
                if errors >= READER_MAX_ERRORS:
                    self.log("[Engine] 連続エラーが上限に達したため "
                             "reader を終了します")
                    self._resign_if_searching("reader停止")
                    return
                time.sleep(0.05)   # 壊れたハンドルでのスピンを避ける

    def _resign_if_searching(self, reason: str) -> bool:
        """GUIがbestmoveを待ったまま取り残されるのを防ぐ最後の手当て。

        探索中でなければ何もしない。呼ぶ側が「もうbestmoveを出せない」と
        判断した場合にだけ使う (ハングより投了の方がまだ良い)。"""
        with self.state_lock:
            if self.state != SEARCH:
                return False
            self.state = IDLE
        self.log(f"[Wrapper] {reason} のため bestmove resign を返します")
        self.send_gui("bestmove resign")
        return True

    def _handle_engine_line(self, line: str) -> None:
        with self.state_lock:
            state = self.state
        if state == RECOVERY:
            return  # RECOVERY中の出力はGUIへ中継しない (§8)

        head = line.split(maxsplit=1)[0]

        # エンジンが engine_options.txt で固定した値・書き損じを記録に残す。
        # isready のたびに同じ行が出るので、初めて見た行だけ書く。
        if ("engine option override" in line
                or line.startswith("Error : option name not found")):
            if line not in self._engine_option_notes:
                self._engine_option_notes.add(line)
                self.log(f"[Engine] {line}")

        # 握りつぶし待ちの間の info は放棄した探索の出力なので流さない
        # (エンジンは逐次処理のため、残骸bestmoveより前に届くinfoは必ず
        #  放棄した探索のもの。info以外は一切対象にしない — readyok等の
        #  ハンドシェイク応答を巻き込まないため)。
        if head == "info":
            with self.state_lock:
                if self.suppress_next_bestmove:
                    return
            if self.task_emitter.enabled:
                # 例外で中継を止めないこと。タスク投入は対局より優先度が低い
                try:
                    self.task_emitter.observe(
                        line, self.last_position_cmd,
                        self.decisions.game_id)
                except Exception as e:
                    self.log(f"[Task] 投入に失敗 (対局は続行): {e!r}")
            self.resign.observe(line)

        if head in ("bestmove", "checkmate"):
            with self.state_lock:
                if self.suppress_next_bestmove:
                    self.suppress_next_bestmove = False
                    self.log(f"[Engine] 放棄済み探索の{head}を抑制: {line}")
                    return
                if self.state == SEARCH:
                    self.state = IDLE
                    self.recovered_this_search = False
                else:
                    self.log(f"[Engine] 迷子の{head}を破棄: {line}")
                    return
            if head == "bestmove":
                line = self._resign_or(line)
            self.send_gui(line)  # ponder句もそのまま中継
            return

        if self.in_usi_handshake:
            if head == "option":
                name = self._option_name(line)
                if "type button" in line and name:
                    self.button_options.add(name)
            elif line == "usiok":
                self.in_usi_handshake = False
                self.send_gui(*OWN_OPTIONS, "usiok")
                return
        self.send_gui(line)

    def _resign_or(self, line: str) -> str:
        """投了タイミング (resign.py)。条件がそろえば bestmove を投了に差し替える。
        判定の失敗で対局を壊さない: 例外ならエンジンの手をそのまま返す。"""
        try:
            if not self.tracking_ok:
                return line
            reason = self.resign.decide(line, self.last_position_cmd, self.board)
        except Exception as e:
            self.log(f"[Resign] 予期しないエラー (エンジンの手を指す): {e!r}")
            return line
        if reason is None:
            return line
        self.log(f"[Resign] 投了: {reason} / エンジンの手は {line}")
        return "bestmove resign"

    @staticmethod
    def _option_name(line: str) -> str | None:
        parts = line.split()
        if len(parts) >= 3 and parts[1] == "name":
            return parts[2]
        return None

    def _handle_engine_eof(self) -> bool:
        """reader threadでのEOF。復旧できたら True (ループ継続)。"""
        with self.state_lock:
            searching = (self.state == SEARCH)
        self.log(f"[Engine] EOF (searching={searching})")
        if searching and not self.recovered_this_search:
            self.recovered_this_search = True
            if self._recover(resend_go=True):
                return True
        if searching:
            with self.state_lock:
                self.state = IDLE
            self.send_gui("bestmove resign")
        return False

    # -- エンジン再起動 (§8) -------------------------------------------------

    def _recover(self, resend_go: bool) -> bool:
        with self.recovery_lock:
            with self.state_lock:
                self.state = RECOVERY
            ok = False
            for attempt in range(1, RECOVERY_ATTEMPTS + 1):
                self.log(f"[Recovery] エンジン再起動... "
                         f"({attempt}/{RECOVERY_ATTEMPTS})")
                ok = (self.engine.restart()
                      and self._handshake_after_restart())
                if ok:
                    break
                time.sleep(0.5 * attempt)   # 一時的な起動失敗に備える
            resent = None
            with self.state_lock:
                # 新プロセスに旧探索の残骸は存在しない
                self.suppress_next_bestmove = False
                if ok and resend_go and self.last_go_cmd:
                    self.state = SEARCH
                    # 送信までロックの中で行う。ponderhit / stop の処理 (メイン
                    # スレッド) と順序が入れ替わると、エンジンが的中済みの先読みに
                    # 戻ったり、stop を取りこぼしたりする。
                    resent = self._resend_go_line()
                    self.engine.send(resent)
                    stop_after = self.stop_requested
                    if stop_after:
                        self.engine.send("stop")
                else:
                    self.state = IDLE
            if not ok:
                self.log("[Recovery] 失敗")
                return False
            if resent is not None:
                note = "" if resent == self.last_go_cmd else f" (元: {self.last_go_cmd})"
                self.log(f"[Recovery] go を送り直し: {resent}{note}"
                         f"{' + stop' if stop_after else ''}")
            self.log("[Recovery] 完了")
            return True

    def _resend_go_line(self) -> str:
        """再起動後に送り直す go (state_lock を持って呼ぶ)。"""
        elapsed_ms = 0
        if self.go_clock_start is not None:
            elapsed_ms = int((time.monotonic() - self.go_clock_start) * 1000)
        try:
            return resend_go_line(self.last_go_cmd, pondering=self.go_pondering,
                                  black=self.go_black, elapsed_ms=elapsed_ms)
        except Exception as e:      # 組み立てに失敗しても対局は続ける
            self.log(f"[Recovery] go の組み立てに失敗 (元のまま送る): {e!r}")
            return self.last_go_cmd

    def _handshake_after_restart(self) -> bool:
        """usi→usiok, journal再送, isready→readyok, usinewgame, position再送。
        この間の出力はGUIへ渡さない (usiok/readyok は待機解除にのみ使う)。"""
        self.engine.send("usi")
        if not self._wait_token("usiok", USIOK_TIMEOUT):
            return False
        for line in self.option_journal.values():
            self.engine.send(line)
        self.engine.send("isready")
        if not self._wait_token("readyok", READYOK_TIMEOUT):
            return False
        if self.game_started:
            self.engine.send("usinewgame")
        if self.last_position_cmd:
            self.engine.send(self.last_position_cmd)
        return True

    def _wait_token(self, token: str, timeout: float) -> bool:
        """token が来るまで読む。timeout 秒応答が無ければエンジンを殺して
        False (killすると read_line が EOF を返すので安全に抜けられる。
        生きているが無反応のエンジンで RECOVERY に籠城しないための保険)。

        待機終了と発火が競合しても正常なエンジンを殺さないよう、
        「まだ待機中か」を専用ロックで確認してから terminate する
        (Timer.cancel は既に走り出したタイマーを止められないため)。"""
        waiting = [True]
        guard = threading.Lock()

        def on_timeout() -> None:
            with guard:
                if not waiting[0]:
                    return          # 既にtokenが来ている。殺さない
                waiting[0] = False
            self.log(f"[Recovery] {token} 応答待ちタイムアウト。"
                     f"エンジンを強制終了します")
            self.engine.terminate()

        watchdog = threading.Timer(timeout, on_timeout)
        watchdog.daemon = True
        watchdog.start()
        try:
            while True:
                line = self.engine.read_line()
                if not line:
                    return False
                if line.strip() == token:
                    return True
        finally:
            with guard:
                waiting[0] = False
            watchdog.cancel()

    def _abandon_search(self, reason: str) -> None:
        """未完了の探索を放棄する (stop+suppress の安全網)。

        探索中に position / usinewgame / gameover / 新しいgo を受けた場合、
        stopを送り、これから届く残骸のbestmove/checkmateを握りつぶす。
        これが無いと、放棄した探索の応答が次のgoの答えとしてGUIに
        誤送信され得る (致命的)。"""
        with self.state_lock:
            if self.state != SEARCH:
                return
            self.state = IDLE
            self.suppress_next_bestmove = True
        self.log(f"[Wrapper] 未完了の探索を放棄 ({reason})")
        self.engine.send("stop")
        for _ in range(50):  # 最大0.5秒、残骸の握りつぶし完了を待つ
            with self.state_lock:
                if not self.suppress_next_bestmove:
                    return
            time.sleep(0.01)
        self.log("[Wrapper] stop応答待ちタイムアウト (フラグ保持で継続)")

    def _ensure_engine_for_go(self) -> bool:
        """go転送前のエンジン死活確認。死んでいたら1回だけ再起動を試す。"""
        if self.engine.alive():
            return True
        if not self.config.engine_path:
            return False  # 定跡専用モード
        old_reader = self.reader_thread
        if old_reader is not None and old_reader.is_alive() \
                and old_reader is not threading.current_thread():
            old_reader.join(timeout=1.0)
        if not self._recover(resend_go=False):
            return False
        self._start_reader()
        return True

    # -- 局面追跡 -----------------------------------------------------------

    def _track_position(self, parts: list[str]) -> None:
        """position コマンドから現局面と局面出現回数 (§5.1) を再構築する。"""
        self.tracking_ok = False
        try:
            board = cshogi.Board()
            ply0 = 0
            if len(parts) < 2 or parts[1] == "startpos":
                moves_idx = 2
            elif parts[1] == "sfen":
                moves_idx = (parts.index("moves") if "moves" in parts
                             else len(parts))
                sfen_tokens = parts[2:moves_idx]
                sfen = " ".join(sfen_tokens)
                # cshogi の set_sfen は不正な SFEN でプロセスごと落ちるため、
                # 必ず事前検証する (try/except では受けられない)。
                error = validate_sfen(sfen)
                if error:
                    raise ValueError(f"不正なsfen: {error}")
                board.set_sfen(sfen)
                if len(sfen_tokens) >= 4 and sfen_tokens[3].isdigit():
                    ply0 = max(0, int(sfen_tokens[3]) - 1)
            else:
                raise ValueError(f"unknown position kind: {parts[1]}")

            counts: Counter = Counter()
            counts[board_sfen_main(board)] += 1
            count = 0
            if len(parts) > moves_idx and parts[moves_idx] == "moves":
                for token in parts[moves_idx + 1:]:
                    # cshogi の push_usi は**指せない手を例外なしで黙って
                    # 無視する**。それに任せると盤面がズレたまま
                    # tracking_ok が立ち、ズレた局面に対して合法手
                    # フィルタを掛けることになる → 実局面では非合法な手を
                    # bestmove で返し得る (反則負け)。必ず自分で検証する。
                    move = board.move_from_usi(token)
                    if move == 0 or not board.is_legal(move):
                        raise ValueError(
                            f"{count + 1}手目 {token!r} が指せません "
                            f"(局面: {board_sfen_main(board)})")
                    board.push(move)
                    counts[board_sfen_main(board)] += 1
                    count += 1
            self.board = board
            self.ply = ply0 + count
            self.position_counts = counts
            self.tracking_ok = True
        except Exception as e:  # 追跡失敗 → この局面では定跡を引かない (§8)
            self.log(f"[Track] position解析失敗 (定跡を引かずに続行): {e!r}")

    # -- 定跡判定 (§5) -------------------------------------------------------

    def _book_decision(self):
        """定跡判定のみ。(info行list, usi手) を返す。無ければ None。"""
        self._book_probe_state = 'skip'
        self._book_probe_hit = None
        if not self.book_enabled:
            return None
        sfen_main = board_sfen_main(self.board)
        is_black = (self.board.turn == cshogi.BLACK)
        side = "b" if is_black else "w"

        # 定跡停止局面 (BookStopFile): この対局の手順に一度でも現れていたら、以後は定跡を使わない。
        # 意図して外しているので、定跡離脱 (BookMiner への投入) には数えない (state は skip のまま)。
        stopped = self.book_stops.reached(side, self.position_counts)
        if stopped is not None:
            self.log(f"[Book] 定跡停止局面 ({stopped}行目) に到達済みのため、この対局では定跡を使わない")
            self.decisions.miss(sfen_main, self.ply, side,
                                reason=REASON_BOOK_STOP)
            return None

        # §5.1 千日手: 先手番で既出2回目以降の局面は定跡フル無視。
        # 後手番は、定跡登録局面なら既出局面へ戻る合法手を優先する。
        if is_black and self.position_counts.get(sfen_main, 0) >= 2:
            self.log(f"[Book] 既出局面 (x{self.position_counts[sfen_main]}) "
                     f"のため先手は定跡を無視 (千日手回避)")
            self.decisions.miss(sfen_main, self.ply, side,
                                reason=REASON_REPETITION)
            return None

        hit, misses = self.repo.probe(self.board, self.config.book_min_depth,
                                      self.tie_breaker, self.rng,
                                      depth_bonus=self.config.book_depth_bonus,
                                      edge_pawn_last=self.config.book_edge_pawn_last,
                                      depth_tie=self.config.book_depth_tie,
                                      pawn_44_last=self.config.book_pawn_44_last,
                                      pawn_sac_last=self.config.book_pawn_sac_last)
        returning = history_return_move(self.board, self.position_counts,
                                        hit, misses)
        if returning is not None:
            child = self.board.copy()
            child.push_usi(returning)
            target = board_sfen_main(child)
            source = (hit.file_name if hit is not None else
                      next(name for name, reason in misses.items()
                           if reason in REGISTERED_BOOK_MISSES))
            self.log(f"[Book] 既出局面へ合流: {returning} "
                     f"(既出{self.position_counts[target]}回 book={source})")
            self.decisions.history_return(sfen_main, self.ply, side,
                                          returning, source, target,
                                          self.position_counts[target])
            # This is a deliberate book policy, not a book exit. No fabricated
            # value is attached to an unregistered move, and no depth0 tasks
            # are generated against the value of the displaced book move.
            self._book_probe_state = 'hit'
            pv = ' '.join(self._book_pv(returning))
            return ([f"info pv {pv} string Book_History_Return book={source}"],
                    returning)
        if hit is None:
            self.decisions.miss(sfen_main, self.ply, side, files=misses)
            if misses and not any(r in ('io_error','unsorted','illegal_only') for r in misses.values()):
                self._book_probe_state = 'miss'
            return None

        if perpetual_check_return(self.board, hit.usi):
            self.log(f"[Book] 定跡手 {hit.usi} は自分の連続王手で既出局面へ戻るため不採用 "
                     f"(book={hit.file_name}) → エンジンへ")
            self.decisions.perpetual_check_rejected(sfen_main, self.ply, side,
                                                    hit.usi, hit.file_name)
            # 意図した不採用。定跡離脱 (BookMiner への投入) には数えない。
            return None

        target = black_book_return_target(self.board, self.position_counts, hit.usi)
        if target is not None:
            self.log(f"[Book] 先手定跡手 {hit.usi} は既出局面へ戻るため不採用 "
                     f"(既出{self.position_counts[target]}回 book={hit.file_name}) → エンジンへ")
            self.decisions.history_return_rejected(sfen_main, self.ply, side,
                hit.usi, hit.file_name, target, self.position_counts[target])
            # Deliberate repetition avoidance, not a missing-book episode.
            # Do not try another book/tied move or enqueue depth0 work.
            return None

        tie = ""
        if hit.tie_candidates > 1:
            tie = (f" tie={hit.tie_candidates}@第{hit.decided_at}応手"
                   if hit.decided_at else f" tie={hit.tie_candidates}")
            if hit.tie_reason:
                tie += f"({hit.tie_reason})"
        self.log(f"[Book] {hit.file_name}: {hit.usi} (value={hit.value} "
                 f"depth={hit.depth}{' flip' if hit.flipped else ''}{tie})")
        self.decisions.hit(sfen_main, self.ply, side, hit,
                           self.tie_breaker.name, prior_misses=misses)
        self._book_probe_state = 'hit'
        self._book_probe_hit = hit
        pv = ' '.join(self._book_pv(hit.usi))
        return ([f"info multipv 1 score cp {hit.value} depth {hit.depth} "
                 f"nodes 0 pv {pv} string Book_Hit"
                 f"{'_Flipped' if hit.flipped else ''} "
                 f"book={hit.file_name}"], hit.usi)

    def _book_pv(self, first_move):
        """Display-only continuation: ordinary selection on copied game state."""
        line = [first_move]
        if self.config.book_pv_max_ply <= 1:
            return line
        try:
            deadline = time.perf_counter() + BOOK_PV_TIME_LIMIT_S
            board = self.board.copy()
            counts = self.position_counts.copy()
            rng = random.Random()
            rng.setstate(self.rng.getstate())
            seen = {board_sfen_main(board)}
            board.push_usi(first_move)
            counts[board_sfen_main(board)] += 1
            while len(line) < self.config.book_pv_max_ply and time.perf_counter() < deadline:
                key = board_sfen_main(board)
                if board.is_game_over() or key in seen:
                    break
                if board.turn == cshogi.BLACK and counts[key] >= 2:
                    break
                seen.add(key)
                hit, misses = self.repo.probe(board, self.config.book_min_depth,
                                         self.tie_breaker, rng,
                                         depth_bonus=self.config.book_depth_bonus)
                returning = history_return_move(board, counts, hit, misses)
                if returning is None and hit is None:
                    break
                usi = returning if returning is not None else hit.usi
                if black_book_return_target(board, counts, usi) is not None:
                    break
                if perpetual_check_return(board, usi):
                    break
                move = board.move_from_usi(usi)
                if not move or not board.is_legal(move):
                    break
                board.push(move)
                line.append(usi)
                counts[board_sfen_main(board)] += 1
        except Exception as exc:
            # A display lookup must never change the chosen move or fall
            # through to engine search. No decision/task hooks are called.
            self.log(f'[BookPV] 読み筋の延長を終了: {exc!r}')
        return line

    def _try_book(self) -> bool:
        """定跡から指せたら True (GUIへ info+bestmove 送信済み)。"""
        result = self._book_decision()
        if result is None:
            return False
        info_lines, usi = result
        self.send_gui(*info_lines, f"bestmove {usi}")
        return True

    # -- GUIコマンド (main thread) -------------------------------------------

    def run(self) -> None:
        if self.engine.start():
            self._start_reader()
        while True:
            try:
                line = sys.stdin.readline()
            except (OSError, ValueError):
                break
            if not line:
                break
            line = line.strip()
            parts = line.split()
            if not parts:
                continue
            try:
                keep_going = self._handle_gui_command(parts[0], parts, line)
            except Exception as e:
                # ここで例外が漏れるとラッパープロセスごと終了してしまう。
                # コマンド1つを捨てて対局を続ける (§8 fail-safe)。
                self.log(f"[Wrapper] コマンド処理で予期しないエラー "
                         f"(無視して継続): {line!r}: {e!r}")
                keep_going = True
            if not keep_going:
                break
        self.engine.terminate()
        self.log("=== KiriCadence stopped ===")

    def _handle_gui_command(self, cmd, parts, line) -> bool:
        if cmd == "usi":
            if self.engine.alive():
                self.in_usi_handshake = True
                self.engine.send("usi")
            else:  # 定跡専用モード (エンジンなしでも定跡だけで応答できる)
                self.send_gui(f"id name KiriCadence v{VERSION} (book only)",
                              "id author KiriCadence",
                              *OWN_OPTIONS, "usiok")

        elif cmd == "isready":
            if self.engine.alive():
                self.engine.send("isready")
            else:
                self.send_gui("readyok")

        elif cmd == "usinewgame":
            self._abandon_search("usinewgame")
            self.game_started = True
            self._reload_book_settings()   # config安全部分の再読込 (§7)
            self.repo.refresh(self.config.book_dir,  # book差し替え反映 (§4.4)
                              self.config.book_ignore_file,
                              self.config.book_side_file)
            self.book_stops.load(self.config.book_stop_file)
            self.resign.load(self.config.resign_file)
            self.decisions.newgame()
            self._live(self.live_position.newgame, self.decisions.game_id)
            self.task_emitter.newgame()
            self.live_bookminer.configure(self.config)
            self.live_bookminer.newgame()
            self._live_game_go = False
            self._live_game_active = True
            self.engine.send(line)

        elif cmd == "setoption":
            self._handle_setoption(parts, line)

        elif cmd == "position":
            self._abandon_search("new position")
            self._track_position(parts)
            self.last_position_cmd = line
            self._live(self.live_position.set_position, line)
            self.engine.send(line)

        elif cmd == "go":
            self._handle_go(parts, line)

        elif cmd == "ponderhit":
            self._handle_ponderhit()

        elif cmd == "stop":
            with self.state_lock:
                if self.state == SEARCH:
                    # 転送した直後にエンジンが落ちていた場合に備えて覚えておく
                    # (再起動後、送り直した go の直後にもう一度送る)。
                    self.stop_requested = True
                    self.engine.send("stop")
                elif self.state == RECOVERY:
                    self.stop_requested = True
                    self.log("[Wrapper] 再起動中の stop: 再起動後に送る")

        elif cmd == "quit":
            self.engine.send("quit")
            time.sleep(0.2)
            return False

        elif cmd == "gameover":
            self._abandon_search("gameover")
            self._live_game_active = False
            self.decisions.gameover(parts[1] if len(parts) > 1 else "")
            self.engine.send(line)

        else:  # 未知コマンドは素通し (前方互換)
            self.engine.send(line)
        return True

    def _reload_book_settings(self) -> None:
        """usinewgame ごとの config 再読込。不正値は前の値を維持 (§7)。"""
        new_config, warnings = reload_book_settings(self.config)
        for message in warnings:
            self.log(f"[Config] {message}")
        if (new_config.book_min_depth != self.config.book_min_depth
                or new_config.tie_break != self.config.tie_break
                or new_config.book_depth_bonus != self.config.book_depth_bonus
                or new_config.book_pv_max_ply != self.config.book_pv_max_ply
                or new_config.book_edge_pawn_last != self.config.book_edge_pawn_last
                or new_config.book_pawn_44_last != self.config.book_pawn_44_last
                or new_config.book_pawn_sac_last != self.config.book_pawn_sac_last
                or new_config.book_depth_tie != self.config.book_depth_tie
                or new_config.book_dir != self.config.book_dir):
            self.log(f"[Config] 再読込: BookDir={new_config.book_dir} "
                     f"BookMinDepth={new_config.book_min_depth} "
                     f"TieBreak={new_config.tie_break} "
                     f"BookDepthBonus={new_config.book_depth_bonus} "
                     f"BookPVMaxPly={new_config.book_pv_max_ply} "
                     f"BookEdgePawnLast={int(new_config.book_edge_pawn_last)} "
                     f"BookPawn44Last={int(new_config.book_pawn_44_last)} "
                     f"BookPawnSacLast={int(new_config.book_pawn_sac_last)} "
                     f"BookDepthTie={int(new_config.book_depth_tie)}")
        self.config = new_config
        self.tie_breaker = make_tie_breaker(self.config.tie_break)

    def _handle_setoption(self, parts, line) -> None:
        name = self._option_name(line)
        value = ""
        if "value" in parts:
            value = " ".join(parts[parts.index("value") + 1:])
        if name == "BookEnabled":
            self.book_enabled = value.strip().lower() != "false"
            self.log(f"[Option] BookEnabled = {self.book_enabled}")
        else:
            if name and name not in self.button_options:
                self.option_journal[name] = line  # button型は記録しない (§8)
            self.engine.send(line)

    def _handle_go(self, parts, line) -> None:
        """go の失敗は GUI を bestmove 待ちで固めるため、投了で閉じる。"""
        self._live(self.live_position.go, parts, self.decisions.game_id)
        try:
            self._handle_go_impl(parts, line)
        except Exception as e:
            self.log(f"[Wrapper] go処理で予期しないエラー: {e!r}")
            with self.state_lock:
                forwarded = (self.state == SEARCH)
            if not forwarded:
                # エンジンへ転送できていない = 誰もbestmoveを返さない
                self.send_gui("info string internal error",
                              "bestmove resign")

    def _handle_go_impl(self, parts, line) -> None:
        received = time.monotonic()
        self._abandon_search("new go")   # 通常来ないが残骸探索の安全網
        # searchmoves は「この手だけを読め」という指定。定跡が別の手を返すと
        # 指定を破るので、定跡を引かずに本体へ渡す。
        self.go_searchmoves = "searchmoves" in parts[1:]
        special = any(tok in ("infinite", "mate", "ponder", "searchmoves")
                      for tok in parts[1:])
        self._live_game_go = (not any(tok in ('infinite','mate') for tok in parts[1:])
                              and any(tok in ('btime','wtime','byoyomi','movetime') for tok in parts[1:]))
        # 検討モードの評価値は対局と無関係なのでタスク投入の対象外にする
        self.task_emitter.set_game_search(
            not any(tok in ("infinite", "mate") for tok in parts[1:]))
        self.resign.start_search(self._live_game_go, "ponder" in parts[1:])
        if self.go_searchmoves and self.book_enabled:
            self.log("[Book] searchmoves つきの go のため定跡を引かない")
        if not special and self.tracking_ok:
            # fail-safe: 定跡側の予期しない例外は「定跡ミス」として
            # エンジンに思考させる。wrapperのバグで対局を壊さない (§8)。
            try:
                hit = self._try_book()
                self._observe_live_bookminer()
                if hit:
                    return  # 定跡ヒット: エンジンには何も転送しない
            except Exception as e:
                self.log(f"[Book] 予期しないエラー "
                         f"(エンジンにフォールスルー): {e!r}")

        if not self._ensure_engine_for_go():
            self.send_gui("info string engine unavailable",
                          "bestmove resign")
            return
        pondering = "ponder" in parts[1:]
        with self.state_lock:
            self.state = SEARCH
            self.recovered_this_search = False
            self.last_go_cmd = line
            self.go_pondering = pondering
            # 先読み中は自分の時計が動いていない (ponderhit で動き出す)。
            self.go_clock_start = None if pondering else received
            self.go_black = ((self.board.turn == cshogi.BLACK)
                             if self.tracking_ok else None)
            self.stop_requested = False
        self.engine.send(line)

    def _handle_ponderhit(self) -> None:
        """予測が当たった瞬間に定跡を確認する (§8)。

        ヒット: 探索を放棄 (stop+握りつぶし) して定跡手を即指し。
        ミス: ponderhit をエンジンへ転送して思考続行。"""
        received = time.monotonic()
        self._live(self.live_position.ponderhit)
        result = None
        if self.tracking_ok and not self.go_searchmoves:
            try:
                result = self._book_decision()
            except Exception as e:  # fail-safe: エンジン続行
                self.log(f"[Book] ponderhitで予期しないエラー: {e!r}")
        if result is not None:
            info_lines, usi = result
            self.log("[Wrapper] ponderhit: 定跡ヒット、探索を放棄して即指し")
            self._abandon_search("ponderhit book hit")
            self.send_gui(*info_lines, f"bestmove {usi}")
            self._observe_live_bookminer()
            return
        with self.state_lock:
            state = self.state
            # 再起動中 (RECOVERY) でも、的中を待っている先読みがあれば的中として
            # 扱う。再起動後は ponder を外した通常の go が送り直される。
            hit = (state == SEARCH
                   or (state == RECOVERY and self.go_pondering))
            if hit and self.go_pondering:
                self.go_pondering = False
                self.go_clock_start = received
            if hit:
                self.resign.ponderhit()     # 転送より先 (的中後の bestmove に間に合わせる)
            if state == SEARCH:
                # ロックの中で送る (再起動の go 送り直しと順序を入れ替えない)。
                self.engine.send("ponderhit")
        if hit:
            if state == RECOVERY:
                self.log("[Wrapper] 再起動中の ponderhit: "
                         "再起動後に通常の go として送り直す")
            self._observe_live_bookminer()
        else:
            self.log("[Wrapper] 探索なしのponderhitを無視")

    def _observe_live_bookminer(self):
        if not self._live_game_active or not self._live_game_go or not self.tracking_ok or not self.last_position_cmd:return
        try:
            self.live_bookminer.observe(self._book_probe_state,self.last_position_cmd,
                                       self.board.sfen(),self.decisions.game_id,
                                       hit=self._book_probe_hit)
        except Exception as exc:
            self.log(f'[BookMinerLive] 記録失敗（対局は続行）: {exc!r}')


def harden_stdio() -> None:
    """stdout/stderr を「壊れた文字で例外を出さない」設定にする。

    GUI/floodgateクライアント起動時の stdout はパイプ = コンソール既定の
    cp932 になり得る。一方エンジン出力は errors='replace' で読むため
    U+FFFD が混ざることがあり、これは cp932 にエンコードできず
    UnicodeEncodeError で中継が死ぬ。エンコーディング自体は変えず
    errors='replace' だけ足す (エンコード不能文字は '?' になる)。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass


def main() -> None:
    harden_stdio()
    try:
        config, warnings = load_config()
    except ConfigError as e:
        print(f"info string config error: {e}", flush=True)
        sys.exit(1)
    wrapper = Wrapper(config)
    for message in warnings:
        wrapper.log(f"[Config] {message}")
    wrapper.run()


if __name__ == "__main__":
    main()
