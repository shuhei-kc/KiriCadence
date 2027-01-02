"""投了タイミング (ResignFile)。既定は無効。

エンジンが返した bestmove を、条件がそろったときだけ `bestmove resign` に差し替える。
指し手の選び方には一切触れない。定跡手・検討 (go infinite / go mate / 時計の無い go)・
ponder 中の bestmove は対象外。

方式は2つあり、設定ファイルの `Scheme` で選ぶ (既定は 1)。

- Scheme 1: 下の「流れ」。評価値が線より下で、相手の直前の手が決まった形のどれかなら投了。
- Scheme 2: 負けが決まったと見たら、棋譜を汚す手を指す前に、区切りのいい所で投了する。
  判定は resign2.py。値は `Preset` (標準 / 中間 / じっくり) と `Scale` (エンジンの物差し) で
  決まり、個別の名前 (Permit など) を書いた項目だけがそれを上書きする。
  `Compare 1` なら、ほかの設定ならどこで投げたかを wrapper.log に「参考」として出す。

Scheme 1 の流れ (自分の手番で、エンジンが読み終えた評価値を使う):

1. 評価値が -Force 以下 (自玉の詰みを含む)   → 何があっても投了
2. 評価値が -Permit より上                    → 投了しない
3. 駒の取り合いの途中 (HoldOnExchange)        → 続行
4. 相手の直前の手が下の RULES のどれかに当たる → 投了

設定ファイル (config.txt の ResignFile。`名前 値` を1行1項目、# 以降はコメント) は
usinewgame ごとに読み直す。書き損じがあるとファイル全体を前の内容のままにして
wrapper.log に出す。

条件を変えるとき:
- 有効/無効・数値は設定ファイルだけで変えられる (KEYS 参照)。
- 条件そのものを書き換える・足すときは、この下の rule_* 関数と RULES を直す。
  各 rule は Ctx を受け取り、当たれば理由の文字列、外れれば None を返すだけ。
"""

from __future__ import annotations

from dataclasses import dataclass

import cshogi  # type: ignore

import resign2
from task_emitter import parse_score

# --- 設定 -------------------------------------------------------------------

#: 設定キーと既定値 (Scheme 1)。0/1 のものは 1=有効。
KEYS = {
    "Enabled": 0,             # 全体のスイッチ
    "LogOnly": 0,             # 1 なら投了せず「ここで投了していた」を wrapper.log に書くだけ
    "Scheme": 1,              # 1 = 下の条件 / 2 = 区切りで投了 (resign2.py)
    "Permit": 1000,           # 評価値がこれ以下 (-Permit 以下) で投了してよい
    "Force": 9999,            # 評価値がこれ以下 (-Force 以下) なら何があっても投了
    "HoldOnExchange": 1,      # 駒の取り合いの途中は続行
    "CampRanks": 3,           # 「陣地」の段数
    # --- 相手の直前の手を見て投げる条件 ---
    "QuietDrop": 1,           # こちらの陣地への、こちらの駒 (玉を含む) に利いていない駒打ち
    "QuietDropPawn": 1,       # QuietDrop に歩打ちも含める
    "CampGoldSilverDrop": 1,  # 相手が相手自身の陣地に金か銀を打った
    "CampHorse": 1,           # 相手が陣地の外から相手自身の陣地へ馬を入れた (成りながらを含む)
    "LastHandPiece": 1,       # 相手が最後の1枚の持ち駒を打った
    "RookSwing": 1,           # 相手が最下段の飛車を 1〜4筋 ⇔ 6〜9筋 へ振った
}


#: どちらの方式でも使える名前
COMMON_KEYS = ("Enabled", "LogOnly", "Scheme")
#: Scheme 2 だけの名前と既定値 (数値の項目は resign2.BASE。既定値は Preset と Scale で決まる)
KEYS2 = {
    "Preset": "中間",          # standard / middle / slow (標準 / 中間 / じっくり)
    "Scale": 1.0,             # 評価値の線に掛ける倍率。水匠12light の物差しが 1.0
    "Compare": 1,             # ほかの設定ならどこで投げたかを wrapper.log に出す
}


def parse_settings(text: str) -> dict:
    """設定ファイルの中身を {キー: 値} にする。書き損じは ValueError。"""
    given: dict[str, tuple[int, str]] = {}
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.lstrip("\ufeff").split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) != 2:
            raise ValueError(f"{lineno}行目: `名前 値` の形ではありません: {raw.strip()!r}")
        key, value = parts
        if key not in KEYS and key not in KEYS2 and key not in resign2.BASE:
            raise ValueError(f"{lineno}行目: 知らない名前です: {key}")
        if key not in ("Preset", "Scale"):
            try:
                int(value)
            except ValueError:
                raise ValueError(f"{lineno}行目: {key} は整数が必要です: {value!r}")
        given[key] = (lineno, value)

    scheme = int(given["Scheme"][1]) if "Scheme" in given else 1
    if scheme not in (1, 2):
        raise ValueError("Scheme は 1 か 2 が必要です")
    if scheme == 1:
        for key, (lineno, _value) in given.items():
            if key not in KEYS:
                raise ValueError(f"{lineno}行目: {key} は Scheme 2 のときだけ使えます")
        values = dict(KEYS)
        for key, (_lineno, value) in given.items():
            values[key] = int(value)
        if values["Permit"] <= 0:
            raise ValueError("Permit は1以上が必要です")
        if values["Force"] < values["Permit"]:
            raise ValueError("Force は Permit 以上が必要です")
        if not 1 <= values["CampRanks"] <= 9:
            raise ValueError("CampRanks は1〜9が必要です")
        return values

    for key, (lineno, _value) in given.items():
        if key in KEYS and key not in COMMON_KEYS and key not in resign2.BASE:
            raise ValueError(f"{lineno}行目: {key} は Scheme 1 のときだけ使えます")
    name = KEYS2["Preset"]
    if "Preset" in given:
        lineno, value = given["Preset"]
        name = resign2.preset_name(value)
        if name is None:
            raise ValueError(f"{lineno}行目: Preset は standard / middle / slow "
                             f"(標準 / 中間 / じっくり) のどれかが必要です: {value!r}")
    scale = KEYS2["Scale"]
    if "Scale" in given:
        lineno, value = given["Scale"]
        try:
            scale = float(value)
        except ValueError:
            raise ValueError(f"{lineno}行目: Scale は数が必要です: {value!r}")
        if not 0.1 <= scale <= 10:
            raise ValueError("Scale は 0.1〜10 が必要です")
    values = {"Enabled": 0, "LogOnly": 0, "Scheme": 2, "Compare": KEYS2["Compare"],
              "Preset": name, "Scale": scale}
    values.update(resign2.scaled(resign2.PRESETS[name], scale))
    for key, (_lineno, value) in given.items():
        if key not in ("Preset", "Scale"):
            values[key] = int(value)       # 書いた値はそのまま使う (Scale は掛けない)
    for key in resign2.BASE:
        if values[key] < 0:
            raise ValueError(f"{key} は0以上が必要です")
    if values["Permit"] <= 0:
        raise ValueError("Permit は1以上が必要です")
    if values["Force"] < values["Permit"]:
        raise ValueError("Force は Permit 以上が必要です")
    if not 1 <= values["CampRanks"] <= 9:
        raise ValueError("CampRanks は1〜9が必要です")
    if values["Near"] > 8:
        raise ValueError("Near は0〜8が必要です")
    return values


# --- 盤の読み方 (cshogi) -----------------------------------------------------
# マス番号は (筋-1)*9 + (段-1)。駒は 種類(1〜14) + 後手なら16。

EMPTY = 0
PAWN, LANCE, KNIGHT, SILVER, BISHOP, ROOK, GOLD, KING = range(1, 9)
HORSE, DRAGON = 13, 14
DROP_LETTERS = {"P": PAWN, "L": LANCE, "N": KNIGHT, "S": SILVER,
                "B": BISHOP, "R": ROOK, "G": GOLD}
PIECE_NAMES = {PAWN: "歩", LANCE: "香", KNIGHT: "桂", SILVER: "銀",
               BISHOP: "角", ROOK: "飛", GOLD: "金"}


def square(file: int, rank: int) -> int:
    return (file - 1) * 9 + (rank - 1)


def color_of(piece: int) -> int:
    return piece >> 4


def type_of(piece: int) -> int:
    return piece & 15


def parse_square(text: str) -> tuple[int, int]:
    return int(text[0]), ord(text[1]) - ord("a") + 1


def in_camp(color: int, rank: int, ranks: int) -> bool:
    """rank が color 側の陣地 (自陣) か。先手は下 (九段目側)、後手は上。"""
    return rank > 9 - ranks if color == cshogi.BLACK else rank <= ranks


def bottom_rank(color: int) -> int:
    return 9 if color == cshogi.BLACK else 1


def drop_attacks(pieces, color: int, kind: int, file: int, rank: int) -> list[int]:
    """打った駒 (成っていない駒) が利いているマスの一覧。"""
    f = -1 if color == cshogi.BLACK else 1   # 前へ進むと段がどう動くか
    steps: list[tuple[int, int]] = []
    slides: list[tuple[int, int]] = []
    if kind == PAWN:
        steps = [(0, f)]
    elif kind == LANCE:
        slides = [(0, f)]
    elif kind == KNIGHT:
        steps = [(-1, 2 * f), (1, 2 * f)]
    elif kind == SILVER:
        steps = [(0, f), (-1, f), (1, f), (-1, -f), (1, -f)]
    elif kind == GOLD:
        steps = [(0, f), (-1, f), (1, f), (-1, 0), (1, 0), (0, -f)]
    elif kind == BISHOP:
        slides = [(-1, -1), (-1, 1), (1, -1), (1, 1)]
    elif kind == ROOK:
        slides = [(0, -1), (0, 1), (-1, 0), (1, 0)]
    out = []
    for df, dr in steps:
        x, y = file + df, rank + dr
        if 1 <= x <= 9 and 1 <= y <= 9:
            out.append(square(x, y))
    for df, dr in slides:
        x, y = file + df, rank + dr
        while 1 <= x <= 9 and 1 <= y <= 9:
            out.append(square(x, y))
            if pieces[square(x, y)] != EMPTY:
                break
            x, y = x + df, y + dr
    return out


@dataclass
class Ctx:
    """条件が見る材料。相手 = 直前の手を指した側。"""
    settings: dict[str, int]
    me: int                    # 自分の色 (cshogi.BLACK / cshogi.WHITE)
    opp: int                   # 相手の色
    before: list[int]          # 相手が指す前の盤 (81マス)
    after: list[int]           # 現局面の盤 (81マス)
    opp_hand: list[int]        # 相手の持ち駒 (現局面。歩香桂銀金角飛の枚数)
    usi: str                   # 相手の直前の手 (USI)
    is_drop: bool
    kind: int                  # 打った駒の種類、または動かした駒の動かした後の種類
    frm: tuple[int, int] | None  # 動かした元の (筋, 段)。駒打ちは None
    to: tuple[int, int]        # 着地点の (筋, 段)
    captured: bool             # 相手の直前の手が駒を取ったか


# --- 条件 (当たれば理由、外れれば None) ---------------------------------------

def rule_quiet_drop(c: Ctx) -> str | None:
    if not c.is_drop:
        return None
    if c.kind == PAWN and not c.settings["QuietDropPawn"]:
        return None
    if not in_camp(c.me, c.to[1], c.settings["CampRanks"]):
        return None      # こちらの陣地 (相手から見た敵陣) への駒打ちだけ
    for sq in drop_attacks(c.after, c.opp, c.kind, *c.to):
        piece = c.after[sq]
        if piece != EMPTY and color_of(piece) == c.me:
            return None
    return f"相手がこちらの陣地に、駒に利かない{PIECE_NAMES[c.kind]}を打った"


def rule_camp_gold_silver_drop(c: Ctx) -> str | None:
    if (c.is_drop and c.kind in (GOLD, SILVER)
            and in_camp(c.opp, c.to[1], c.settings["CampRanks"])):
        return f"相手が自陣に{PIECE_NAMES[c.kind]}を打った"
    return None


def rule_camp_horse(c: Ctx) -> str | None:
    """陣地の外にいた角・馬が、馬として相手自身の陣地に入った。
    もとから陣地にいた馬が陣地の中で動いただけなら当たらない。"""
    ranks = c.settings["CampRanks"]
    if (not c.is_drop and c.kind == HORSE
            and in_camp(c.opp, c.to[1], ranks)
            and not in_camp(c.opp, c.frm[1], ranks)):
        return "相手が自陣に馬を入れた"
    return None


def rule_last_hand_piece(c: Ctx) -> str | None:
    if c.is_drop and not any(c.opp_hand):
        return "相手が最後の持ち駒を打った"
    return None


def rule_rook_swing(c: Ctx) -> str | None:
    """最下段の飛車 (竜は対象外) が 1〜4筋 から 6〜9筋 へ、またはその逆へ動いた。"""
    if c.is_drop or c.kind != ROOK:
        return None
    bottom = bottom_rank(c.opp)
    if c.frm[1] != bottom or c.to[1] != bottom:
        return None
    a, b = c.frm[0], c.to[0]
    if (a <= 4 and b >= 6) or (a >= 6 and b <= 4):
        return "相手が最下段の飛車を大きく振った"
    return None


#: (設定キー, 条件)。上から順に見て、最初に当たったものを理由にする。
RULES = (
    ("CampGoldSilverDrop", rule_camp_gold_silver_drop),
    ("CampHorse", rule_camp_horse),
    ("RookSwing", rule_rook_swing),
    ("LastHandPiece", rule_last_hand_piece),
    ("QuietDrop", rule_quiet_drop),
)


def exchange_in_progress(c: Ctx, bestmove: str) -> bool:
    """駒の取り合いの途中か: 相手が直前に駒を取った、またはこちらの最善手が駒を取る。"""
    if c.captured:
        return True
    if len(bestmove) >= 4 and bestmove[1] != "*":
        return c.after[square(*parse_square(bestmove[2:4]))] != EMPTY
    return False


def build_ctx(settings: dict[str, int], position_cmd: str, board) -> Ctx | None:
    """position コマンド (ラッパーが検証済みのもの) と現局面から材料を作る。
    手が1つも無い局面 (相手の直前の手が無い) は None。"""
    parts = position_cmd.split()
    if "moves" not in parts:
        return None
    idx = parts.index("moves")
    moves = parts[idx + 1:]
    if not moves:
        return None
    prev = cshogi.Board()
    if len(parts) > 1 and parts[1] == "sfen":
        prev.set_sfen(" ".join(parts[2:idx]))
    for token in moves[:-1]:
        prev.push(prev.move_from_usi(token))
    usi = moves[-1]
    me = board.turn
    opp = 1 - me
    after = list(board.pieces)
    to = parse_square(usi[2:4])
    is_drop = usi[1] == "*"
    if is_drop:
        kind, frm = DROP_LETTERS[usi[0]], None
    else:
        kind, frm = type_of(after[square(*to)]), parse_square(usi[0:2])
    before = list(prev.pieces)
    return Ctx(settings=settings, me=me, opp=opp, before=before, after=after,
               opp_hand=list(board.pieces_in_hand[opp]), usi=usi,
               is_drop=is_drop, kind=kind, frm=frm, to=to,
               captured=before[square(*to)] != EMPTY)


# --- ラッパーから呼ぶ窓口 -----------------------------------------------------

class ResignJudge:
    def __init__(self, log=lambda msg: None):
        self.log = log
        self.settings = dict(KEYS)
        self._path = ""
        self._active = False     # 今の探索が対局の go か
        self._ponder = False     # ponder 中 (ponderhit 前) か
        self._score: int | None = None
        # --- Scheme 2 (1局ぶんの状態。load = 起動時と usinewgame で作り直す) ---
        self._info = None        # 今の探索の multipv 1 の info 行を読んだもの (届いた順)
        self._judges: dict[str, resign2.Judge] = {}   # 先頭が実際に使う設定、残りは比較用
        self._built_for: dict | None = None
        self._reported: set[str] = set()   # 「参考」を出し終えた比較用の設定
        self._clean_turns = 0    # 汚れ止め (S・K) の判定まで進んだ手番の数
        self._short_pv = 0       # そのうち読み筋が足りず、捨て駒か判定できなかった数

    @property
    def enabled(self) -> bool:
        return bool(self.settings["Enabled"])

    @property
    def scheme(self) -> int:
        return self.settings.get("Scheme", 1)

    def load(self, path: str) -> None:
        """設定を読み直す (起動時と usinewgame)。path が空なら無効。"""
        old = (self._path, self.settings)
        if not path:
            self._path, self.settings = "", dict(KEYS)
        else:
            try:
                with open(path, encoding="utf-8-sig") as f:
                    new = parse_settings(f.read())
            except (OSError, ValueError) as e:
                self.log(f"[Resign] 設定を読めません (前の内容のまま): {path}: {e}")
                return
            self._path, self.settings = path, new
        self._new_game()
        if (self._path, self.settings) != old:
            if self.enabled and self.scheme == 2:
                self.log("[Resign] 有効 (Scheme 2 区切りで投了): " + describe_settings2(self.settings)
                         + (" / 記録のみ" if self.settings["LogOnly"] else ""))
            elif self.enabled:
                on = [key for key, _fn in RULES if self.settings[key]]
                self.log(f"[Resign] 有効: 許可 -{self.settings['Permit']} / "
                         f"強制 -{self.settings['Force']} / "
                         f"取り合い中は続行={self.settings['HoldOnExchange']} / "
                         f"条件={','.join(on) or 'なし'}"
                         + (" / 記録のみ" if self.settings["LogOnly"] else ""))
            else:
                self.log("[Resign] 無効")

    def _new_game(self) -> None:
        self._judges, self._built_for = {}, None
        self._reported = set()
        self._clean_turns = self._short_pv = 0
        self._info = None

    def start_search(self, game_go: bool, ponder: bool) -> None:
        self._active = game_go
        self._ponder = ponder
        self._score = None
        self._info = None

    def ponderhit(self) -> None:
        self._ponder = False

    def observe(self, info_line: str) -> None:
        """info 行から最新の評価値を覚える (Scheme 1 は multipv 1 の確定値、Scheme 2 は範囲つきの行も)。"""
        if not self.enabled or " score " not in info_line:
            return
        if self.scheme == 2:
            parsed = resign2.parse_info(info_line)
            if parsed is not None:
                self._info = resign2.merge_info(self._info, parsed)
            return
        parts = info_line.split()
        if len(parts) > 1 and parts[1] == "string":
            return
        if "multipv" in parts:
            i = parts.index("multipv")
            if i + 1 < len(parts) and parts[i + 1] != "1":
                return
        parsed = parse_score(info_line)
        if parsed is not None:
            self._score = parsed[0]

    def decide(self, bestmove_line: str, position_cmd: str | None, board) -> str | None:
        """投了するなら理由を返す。しないなら None。"""
        if (not self.enabled or not self._active or self._ponder
                or board is None or not position_cmd):
            return None
        parts = bestmove_line.split()
        if len(parts) < 2 or parts[1] in ("resign", "win"):
            return None
        if self.scheme == 2:
            return self._decide2(parts[1], position_cmd)
        if self._score is None:
            return None
        s, score = self.settings, self._score
        reason = None
        if score <= -s["Force"]:
            reason = f"評価値 {score} が強制の水準 -{s['Force']} 以下"
        elif score <= -s["Permit"]:
            ctx = build_ctx(s, position_cmd, board)
            if ctx is not None:
                hit = next((r for key, fn in RULES if s[key]
                            for r in [fn(ctx)] if r), None)
                if hit and s["HoldOnExchange"] and exchange_in_progress(ctx, parts[1]):
                    self.log(f"[Resign] 続行 (駒の取り合い中): {hit} "
                             f"({ctx.usi} / 評価値 {score})")
                elif hit:
                    reason = f"{hit} ({ctx.usi} / 評価値 {score})"
        if reason is None:
            return None
        if s["LogOnly"]:
            self.log(f"[Resign] 記録のみ・投了していた: {reason} / 実際は {parts[1]}")
            return None
        return reason

    # --- Scheme 2 -------------------------------------------------------------

    def _ensure_judges(self) -> None:
        """実際に使う設定の Judge と、比較用 (Compare) の Judge を用意する。
        設定が変わっていたら作り直す (評価値の履歴も消える)。"""
        if self._built_for == self.settings and self._judges:
            return
        s = self.settings
        judges = {"": resign2.Judge(s)}
        if s.get("Compare"):
            mine = {key: s[key] for key in resign2.BASE}
            for name, preset in resign2.PRESETS.items():
                other = dict(mine, **resign2.scaled(preset, s.get("Scale", 1.0)))
                if other != mine:
                    judges[name] = resign2.Judge(other)
        for judge in judges.values():
            judge.new_game()
        self._judges, self._built_for = judges, dict(s)
        self._reported = set()

    def _decide2(self, best: str, position_cmd: str) -> str | None:
        s = self.settings
        self._ensure_judges()
        info = self._info
        sit = resign2.read_situation(position_cmd, best, info[1], s) if info else None
        active = None
        for name, judge in self._judges.items():
            judge.start_search()
            if info is not None:
                judge.feed(*info)
            hit = judge.decide(best, position_cmd, sit)
            if name == "":
                active = (hit, judge.last)
            elif hit and name not in self._reported:
                self._reported.add(name)
                self.log(f"[Resign] 参考: 「{name}」ならここで投了: "
                         f"{describe_hit2(hit, judge.last)}")
        hit, last = active
        if last is None:              # 評価値が無い (info 行が1つも来なかった) か、position を読めない
            return None
        if last["clean_zone"]:
            self._clean_turns += 1
        if last["short_pv"]:
            self._short_pv += 1
            self.log(f"[Resign] 読み筋が足りず、最善手が捨て駒か判定できない "
                     f"(読み筋 {len(info[1])}手 {' '.join(info[1][:3])} / 最善 {best} / "
                     f"評価値 {last['value']}。この対局で {self._short_pv}回目、"
                     f"汚れ止めの判定をした手番 {self._clean_turns}回中)")
        if hit is None:
            if last["zone"]:
                self.log(f"[Resign] 続行 (圏内): {resign2.STAY[last['stay']]} "
                         f"({describe_turn2(last)})")
            return None
        reason = f"{describe_hit2(hit, last)} / 設定「{s['Preset']}」"
        if s["LogOnly"]:
            self.log(f"[Resign] 記録のみ・投了していた: {reason} / 実際は {best}")
            return None
        return reason


def describe_settings2(s: dict) -> str:
    def line(key):
        return f"-{s[key]}" if s[key] else "なし"
    return (f"設定「{s['Preset']}」×{s['Scale']:g} / 圏内 {line('Permit')} / 受けの手 {line('EarlyUke')} / "
            f"静かな手 {line('Quiet')} / 王手 {line('CheckValue')} / 大差 {line('Force')} / "
            f"上限 {str(s['MaxLostTurns']) + '手' if s['MaxLostTurns'] else 'なし'} / "
            f"汚れ止め {line('CleanAt')} (捨て駒={s['NoThrowaway']} 王手={s['NoCheck']}"
            + (" 圏内の歩=1" if s["NoPawnThrowaway"] else "") + ") / "
            f"詰み={s['MateResign']} / 劣等局面の値 {line('InferiorCp')} / "
            f"取り返しは続行={s['HoldRecapture']} / "
            + (f"入玉の点数 -{s['PointsValue']} (不足 {s['PointsShort']}点以上) / " if s["PointsValue"] else "")
            + f"比較={s['Compare']}")


def describe_turn2(last: dict) -> str:
    value = (f"{last['value']}" + (" (詰み)" if last["mate"] else "")
             + ({"lower": " 以上", "upper": " 以下"}.get(last.get("bound"), "")))
    prev = "なし" if last["prev"] is None else str(last["prev"])
    kind = resign2.KIND_NAMES.get(last["kind"], "?")
    return (f"評価値 {value}, 前の手番 {prev} / 相手 {last['last']} ({kind}) / "
            f"最善 {last['best']}")


def describe_hit2(hit, last: dict) -> str:
    code, text = hit
    return f"{code} {text} ({describe_turn2(last)})"
