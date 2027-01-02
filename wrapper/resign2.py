"""投了タイミングの第2方式 (resign.txt の `Scheme 2`)。

負けが決まったと見たら、棋譜を汚す手 (歩以外の捨て駒・駒を取らない王手) を指す前に、
区切りのいい所で投了する。勝率ではなく、棋譜を汚さないことが目的。

このファイルは判定だけを持つ (設定ファイル・ログ・wrapper とのつなぎは resign.py)。
入力は wrapper が持っている材料 (エンジンの info 行、bestmove、position コマンド) だけ。

判定の順番 (自分の手番でエンジンが読み終えたとき。「2回続けて」= 前の自分の手番の
評価値も同じ線以下。評価値の無い手番 (定跡手など) があると、そこで切れる):

  M     エンジンが自玉の詰みを読んだ (score mate -N)                  → 投了
  I     評価値 (cp) が -InferiorCp 以下 (劣等局面の値)                 → 投了
  保留  相手が駒を取り、自分の最善手がその升で取り返す手              → 下の判定をしない (指す)
  P     2回続けて -PointsValue 以下で、その2回とも、相手玉が入玉していて、
        自分の点数が宣言に必要な点数より PointsShort 以上少ない        → 投了 (既定は無効)
  U     2回続けて -EarlyUke 以下で、相手の直前の手が受けの手           → 投了
  S     2回続けて -CleanAt 以下で、最善手が歩以外の捨て駒              → 指さずに投了
  K     2回続けて -CleanAt 以下で、最善手が駒を取らない王手            → 指さずに投了
  圏内  2回続けて -Permit 以下。圏外ならここで終わり (指す)
  F     -Force 以下                                                   → 投了
  T     相手の直前の手が詰めろ                                        → 投了
  U     相手の直前の手が受けの手                                      → 投了
  D     相手の直前の手がその他の静かな手で、-Quiet 以下                → 投了
  C     王手を掛けられていて、-CheckValue 以下                         → 投了
  W     圏内の手番が MaxLostTurns 回続いた                             → 投了

相手の直前の手の種類は、上から順に見て最初に当たったもの:

  王手 → 詰めろ → 駒取り → 成り → 受けの手 → その他

- 詰めろは探索せず、「駒を取らない手が自玉から Near マス以内に着いた」で代用する。
  駒を取らない成りも、自玉から Near マス以内なら詰めろに数える (成りより先に見る)。
- 受けの手は「相手自身の陣地か、相手玉から2マス以内に着いた手」。
- 駒取り・成りの直後は、F・W のどちらかに当たらない限り投げない。

詰み (M) は `score mate` のときだけ。大きな負の cp は詰みに数えない (Judge.last["mate"])。

それとは別に、やねうら王系のエンジンは `score cp -35281` を出すことがある。これは劣等局面
(同じ盤面に持ち駒だけ減らして戻る局面) の値 VALUE_SUPERIOR = 31753 を cp に直したもので、
詰みのスコアではない。優等・劣等は root より前へは遡らずに判定される。root の評価値は最善手の
値なので、手番の側でこれが出るのは、ほかの手がすべて詰みで、残る手も root 以降の同じ盤面へ
持ち駒を減らして戻されるときだけ。指し続ける意味が無いので、M と同じく1回で投了する (I)。
InferiorCp 0 で無効 (そのときは普通の評価値として、F など「2回続けて」の判定に回る)。
※ 優勢な側の +35281 や、探索の途中の枝の値は、終局の手前でなくても出る。ここで見るのは
   自分の手番の root の値だけ。

入玉の点数負け (P) は、評価値ではなく盤面で見る。相手玉がこちらの陣地 (3段) に入っていて、
自分の点数 (飛・角・竜・馬 5点、玉以外のほかの駒 1点。盤上の全部と持ち駒。合計は 54点) が、
宣言に必要な点数 (27点法: 先手 28点、後手 27点) より PointsShort 点以上少ないとき。
自分からは宣言できず、相手は点数が足りている。エンジンによっては、こういう局面の評価値が
浅いまま動かず、圏内に入らないまま数十手指し続けることがあるので、浅い線 (PointsValue) で見る。
評価値と同じく、盤面の条件も自分の手番で2回続けて見る (相手玉が一度入ってすぐ出た、
駒を取られた直後で次に取り返す、という手番で投げないため)。
PointsValue 0 (既定) で無効。相手が宣言しないエンジンだと、最大手数の引き分けを捨てることになる。

捨て駒 (S) は読み筋の先頭3手で見る (最善手を指す → その升で取られる → 取り返さない)。
読み筋が3手に足りない・先頭が最善手と違うときは判定できないので、S は働かない
(Judge.last["short_pv"] に残る。resign.py が wrapper.log に出す)。

歩の捨て駒は、叩きの歩などの手筋があるので S に数えない。ただし NoPawnThrowaway 1 なら、
圏内 (2回続けて -Permit 以下) に入ってからの歩の捨て駒 (打つ手も突く手も。見方は上と同じ) は
指さずに投了する (記号は S、説明は「歩の捨て駒の前に投了」)。駒を取られた直後・成られた直後・
王手を掛けられている手番でも働く: 捨てた歩を取られた直後は「駒を取られた直後」になって
投げられず、歩を捨てては取られる手番が続くのを止めるため。既定は 0 (無効)。
"""

from __future__ import annotations

import cshogi  # type: ignore

#: 詰みを読んだときに評価値として持つ値 (符号だけ使う)
MATE = 30000

#: 値は解析用エンジン (水匠12light) の物差し。評価値の線で 0 は「無効」。
BASE = {
    "Permit": 2000,        # 圏内: 2回続けてこの値以下
    "EarlyUke": 1500,      # 受けの手を見たときだけ使う浅い線
    "Quiet": 2000,         # その他の静かな手
    "CheckValue": 3000,    # 王手を掛けられている間
    "Force": 4000,         # 駒を取られた直後でも投了する線
    "MaxLostTurns": 3,     # 圏内で指す手数の上限
    "HoldRecapture": 1,    # 取り返しが最善なら投了しない
    "CleanAt": 1500,       # 2回続けてこの値以下なら、捨て駒・王手は指さずに投了
    "NoThrowaway": 1,      # 歩以外の捨て駒 (S)
    "NoCheck": 1,          # 駒を取らない王手 (K)
    "NoPawnThrowaway": 0,  # 圏内で、最善手が歩の捨て駒 (S)。0 で無効
    "MateResign": 1,       # 詰みを読んだら投了 (M)。score mate のときだけ
    "InferiorCp": 30000,   # cp がこの値以下なら1回で投了 (I)。劣等局面の値 -35281 用。0 で無効
    "PointsValue": 0,      # 入玉の点数負け (P): 2回続けてこの値以下。0 で無効
    "PointsShort": 4,      # P: 自分の点数が、宣言に必要な点数よりこの点数以上少ない
    "CampRanks": 3,        # 「陣地」の段数
    "Near": 2,             # 詰めろの代用: 自玉からこのマス数以内
}
PRESETS = {
    "標準": dict(BASE),
    "中間": dict(BASE, EarlyUke=0),
    "じっくり": dict(BASE, Permit=3000, EarlyUke=0, Quiet=5000, CheckValue=4000,
                 Force=8000, MaxLostTurns=0, CleanAt=2000),
}
#: 設定ファイルで使える別名 (英字)
PRESET_ALIASES = {"standard": "標準", "middle": "中間", "slow": "じっくり"}
#: 評価値の線 (Scale を掛ける項目)
THRESHOLDS = ("Permit", "EarlyUke", "Quiet", "CheckValue", "Force", "CleanAt", "PointsValue")
REASONS = {
    "M": "詰みを読んだ", "I": "劣等局面の値", "U": "受けの手", "S": "捨て駒の前に投了", "K": "王手の前に投了",
    "F": "大差", "T": "詰めろ", "D": "静かな手", "C": "王手", "W": "手数の上限",
    "P": "入玉の点数負け",
}
#: 入玉宣言 (27点法) に必要な点数
DECLARE_POINTS = {cshogi.BLACK: 28, cshogi.WHITE: 27}
#: 入玉 (相手玉がこちらの陣地にいる) と見る段数。宣言の決まりと同じ 3段
ENTER_RANKS = 3
#: 圏内で指し続けるときの理由 (Judge.last["stay"])
STAY = {
    "hold": "取り返しが最善", "cap": "駒を取られた直後", "promo": "成られた直後",
    "check": "王手を掛けられているが CheckValue より上", "other": "静かな手だが Quiet より上",
    "lower": "探索が lowerbound で終わった (本当の評価値はこれ以上)",
}
KIND_NAMES = {"check": "王手", "threat": "詰めろ", "cap": "駒取り", "promo": "成り",
              "uke": "受けの手", "other": "その他"}


def preset_name(name: str) -> str | None:
    """設定名 (日本語でも英字でも) を PRESETS のキーにする。知らない名前は None。"""
    if name in PRESETS:
        return name
    return PRESET_ALIASES.get(name.lower())


def scaled(settings: dict[str, int], factor: float) -> dict[str, int]:
    """評価値の線だけを factor 倍にした設定 (エンジンの物差しに合わせる)。"""
    out = dict(settings)
    for key in THRESHOLDS:
        out[key] = int(round(out[key] * factor))
    return out


def _sq(text: str) -> int:
    return (int(text[0]) - 1) * 9 + (ord(text[1]) - ord("a"))


def _rank(sq: int) -> int:
    return sq % 9 + 1


def _dist(a: int, b: int) -> int:
    return max(abs(a // 9 - b // 9), abs(a % 9 - b % 9))


def _in_camp(color: int, rank: int, ranks: int) -> bool:
    """rank が color 側の陣地か。先手は七〜九段、後手は一〜三段 (ranks=3 のとき)。"""
    return rank > 9 - ranks if color == cshogi.BLACK else rank <= ranks


def points(board) -> tuple[int, int]:
    """(先手, 後手) の点数。飛・角・竜・馬は 5点、玉以外のほかの駒は 1点。盤上の全部と持ち駒を数える。

    宣言で数えるのは敵陣の駒と持ち駒だけなので、これは駒を取らない限りこれ以上にならない上限。
    2つの合計はいつも 54点。
    """
    total = [0, 0]
    for piece in board.pieces:
        kind = piece & 15
        if piece and kind != 8:
            total[piece >> 4] += 5 if kind in (5, 6, 13, 14) else 1
    for color in (0, 1):
        hand = board.pieces_in_hand[color]
        total[color] += sum(hand[:5]) + 5 * (hand[5] + hand[6])
    return total[0], total[1]


def parse_info(line: str):
    """info 行から (評価値, 読み筋, 詰みか, 範囲) を取る。multipv 1 の行だけ。それ以外は None。

    詰みは `score mate` のときだけ True (評価値は符号つきの MATE にする)。
    大きな cp (やねうら王系の劣等局面の値 -35281 など) は詰みに数えず、数値のまま返す。
    範囲は None (確定した値)、"lower" (lowerbound: 本当の値はこれ以上)、
    "upper" (upperbound: 本当の値はこれ以下)。
    """
    parts = line.split()
    if len(parts) < 2 or parts[0] != "info" or parts[1] == "string" or "score" not in parts:
        return None
    if "multipv" in parts:
        i = parts.index("multipv")
        if i + 1 < len(parts) and parts[i + 1] != "1":
            return None
    bound = "lower" if "lowerbound" in parts else "upper" if "upperbound" in parts else None
    i = parts.index("score")
    if i + 2 >= len(parts):
        return None
    kind, text = parts[i + 1], parts[i + 2]
    mate = False
    if kind == "cp":
        try:
            value = int(text)
        except ValueError:
            return None
    elif kind == "mate":
        value = -MATE if text.startswith("-") else MATE
        mate = True
    else:
        return None
    pv = parts[parts.index("pv") + 1:] if "pv" in parts else []
    return value, pv, mate, bound


def merge_info(before, parsed):
    """同じ探索の、前の行までの結果 before (無ければ None) に、新しい行 parsed を重ねる。

    範囲つき (lowerbound / upperbound) の行は読み筋が短い。3手未満で先頭の手が同じなら、
    読み筋だけ前の行のものを使い続ける。
    """
    value, pv, mate, bound = parsed
    if bound and before is not None and len(pv) < 3 and before[1][:1] == list(pv)[:1]:
        pv = before[1]
    return value, list(pv), mate, bound


def ply_of(position_cmd: str) -> int | None:
    """position コマンドの手数 (moves の数)。読めなければ None。"""
    parts = (position_cmd or "").split()
    if len(parts) < 2 or parts[0] != "position":
        return None
    if "moves" not in parts:
        return 0
    return len(parts) - parts.index("moves") - 1


def read_situation(position_cmd: str, bestmove: str, pv: list[str], settings: dict[str, int]):
    """相手の直前の手の種類と、自分の最善手の性質。手が1つも無い局面は None。"""
    parts = position_cmd.split()
    if len(parts) < 2 or "moves" not in parts:
        return None
    idx = parts.index("moves")
    moves = parts[idx + 1:]
    if not moves:
        return None
    board = cshogi.Board()
    if parts[1] == "sfen":
        board.set_sfen(" ".join(parts[2:idx]))
    for usi in moves[:-1]:
        board.push_usi(usi)
    last = moves[-1]
    to = _sq(last[2:4])
    captured = last[1] != "*" and board.piece(to) != 0
    promoted = last.endswith("+")
    board.push_usi(last)
    me = board.turn
    opp = 1 - me

    if board.is_check():
        kind = "check"
    elif not captured and _dist(to, board.king_square(me)) <= settings["Near"]:
        kind = "threat"          # 駒を取らない成りも、自玉のそばならここ
    elif captured:
        kind = "cap"
    elif promoted:
        kind = "promo"
    elif (_in_camp(opp, _rank(to), settings["CampRanks"])
          or _dist(to, board.king_square(opp)) <= 2):
        kind = "uke"
    else:
        kind = "other"

    my_points = points(board)[me]
    opp_entered = _in_camp(me, _rank(board.king_square(opp)), ENTER_RANKS)

    best_capture = best_recapture = best_check = best_throwaway = short_pv = False
    best_pawn_throwaway = False
    if bestmove and bestmove not in ("resign", "win") and len(bestmove) >= 4:
        try:
            move = board.move_from_usi(bestmove)
            drop = cshogi.move_is_drop(move)
            best_capture = (not drop) and board.piece(cshogi.move_to(move)) != 0
            best_recapture = best_capture and last[2:4] == bestmove[2:4]
            piece = (cshogi.move_drop_hand_piece(move) + 1) if drop \
                else (board.piece(cshogi.move_from(move)) & 15)
            board.push(move)
            best_check = bool(board.is_check())
            board.pop()
            if not best_capture:
                if len(pv) >= 3 and pv[0] == bestmove:
                    thrown = (pv[1][2:4] == bestmove[2:4]
                              and pv[2][2:4] != bestmove[2:4])
                    if piece == 1:
                        best_pawn_throwaway = thrown
                    else:
                        best_throwaway = thrown
                elif piece != 1:
                    short_pv = True      # 捨て駒かどうかを読み筋で確かめられない
        except Exception:
            pass
    return {
        "kind": kind, "captured": captured, "last": last,
        "best_capture": best_capture, "best_recapture": best_recapture,
        "best_check": best_check, "best_throwaway": best_throwaway,
        "best_pawn_throwaway": best_pawn_throwaway,
        "short_pv": short_pv,
        "opp_entered": opp_entered, "my_points": my_points, "need_points": DECLARE_POINTS[me],
    }


class Judge:
    """1局ぶんの判定。使い方:

        judge = Judge(PRESETS["中間"])          # 物差しが違うエンジンなら scaled(..., 0.8) など
        judge.new_game()                         # usinewgame
        # 自分の手番ごとに:
        judge.start_search()                     # go
        judge.observe(info_line)                 # エンジンの info 行を全部渡す
        hit = judge.decide(bestmove, position_cmd)   # bestmove を受け取ったとき
        # hit は None (指す) か (記号, 説明)。例: ("U", "受けの手")

    評価値は position コマンドの手数ごとに覚える。「前の自分の手番」は手数が2つ前の局面で、
    そこで decide が呼ばれていない (定跡手など) か、評価値が無ければ「2回続けて」は成り立たない。

    探索が lowerbound / upperbound の行で終わったとき (その探索で最後の multipv 1 の行):
    - upperbound (本当の値はこれ以下): その値で判定する。実際より良く見ているので、早すぎる投了にはならない。
    - lowerbound (本当の値はこれ以上。もっと良い手が見つかった途中): その手番では投了しない。
      値は履歴に残す (次の手番の「前の手番」になる)。直前の確定値を使うと、助かる手を見つけた
      その手番に、見つける前の値で投げることがあるため。
    読み筋は、範囲つきの行が3手未満で先頭が同じなら、直前の行のものを使い続ける。
    """

    def __init__(self, settings: dict[str, int]):
        self.settings = dict(settings)
        self.history: dict[int, int | None] = {}   # 手数 → その手番の評価値 (無ければ None)
        self.last: dict | None = None               # 直近の decide の材料 (ログ用)
        self.short: dict[int, bool] = {}            # 手数 → 入玉の点数負け (P) の盤面の条件がそろっていたか
        self._value: int | None = None
        self._pv: list[str] = []
        self._mate = False
        self._bound: str | None = None

    def new_game(self) -> None:
        self.history = {}
        self.short = {}
        self.last = None
        self.start_search()

    def start_search(self) -> None:
        self._value = None
        self._pv = []
        self._mate = False
        self._bound = None

    def observe(self, info_line: str) -> None:
        parsed = parse_info(info_line)
        if parsed is not None:
            self.feed(*parsed)

    def feed(self, value: int | None, pv: list[str], mate: bool, bound: str | None = None) -> None:
        """parse_info の結果を、届いた順に渡す (複数の Judge で同じ行を読み直さないため)。"""
        before = None if self._value is None else (self._value, self._pv, self._mate, self._bound)
        self._value, self._pv, self._mate, self._bound = merge_info(before, (value, pv, bool(mate), bound))

    def decide(self, bestmove: str, position_cmd: str, sit=False):
        """投了するなら (記号, 説明)。指すなら None。評価値を手数ごとの履歴へ書く。
        sit は read_situation の結果 (渡さなければここで作る)。"""
        s = self.settings
        self.last = None
        ply = ply_of(position_cmd)
        if ply is None:
            return None
        value = self._value
        prev = self.history.get(ply - 2)
        lost = 0                       # 直前まで続いている「-Permit 以下」の手番の数
        k = ply - 2
        while k >= 0:
            old = self.history.get(k)
            if old is None or old > -s["Permit"]:
                break
            lost += 1
            k -= 2
        self.history[ply] = value
        if value is None:
            return None
        if sit is False:
            sit = read_situation(position_cmd, bestmove, self._pv, s)
        info = {"ply": ply, "value": value, "prev": prev, "mate": self._mate, "lost": lost,
                "kind": sit["kind"] if sit else None, "hold": False, "zone": False, "clean_zone": False,
                "short_pv": False, "stay": None, "code": None, "bound": self._bound,
                "last": sit["last"] if sit else None, "best": bestmove,
                "points": (sit["my_points"], sit["need_points"]) if sit else None,
                "entered": bool(sit["opp_entered"]) if sit else False}
        self.short[ply] = bool(sit and sit["opp_entered"]
                               and sit["my_points"] <= sit["need_points"] - s["PointsShort"])
        info["short_twice"] = self.short[ply] and self.short.get(ply - 2, False)
        self.last = info
        if self._bound == "lower":
            # 本当の値はこれ以上。この手番では投了しない (値は履歴に残した)
            info["zone"] = bool(value <= -s["Permit"] and prev is not None and prev <= -s["Permit"])
            info["stay"] = "lower"
            return None
        code = self._code(value, prev, lost, sit, info)
        info["code"] = code
        if code == "P":
            return code, f"{REASONS[code]} (自分 {sit['my_points']}点、宣言に {sit['need_points']}点)"
        if code == "S" and info.get("pawn"):
            return code, "歩の捨て駒の前に投了"
        return (code, REASONS[code]) if code else None

    def _code(self, v, prev, lost, sit, info):
        s = self.settings
        if s["MateResign"] and self._mate and v < 0:
            return "M"
        if s["InferiorCp"] and not self._mate and v <= -s["InferiorCp"]:
            return "I"
        if sit is None:
            return None
        hold = bool(s["HoldRecapture"] and sit["captured"] and sit["best_recapture"])
        kind = sit["kind"]
        info["kind"], info["hold"] = kind, hold

        def twice(limit: int) -> bool:
            return bool(limit) and v <= -limit and prev is not None and prev <= -limit

        if twice(s["PointsValue"]) and not hold and info["short_twice"]:
            return "P"
        if twice(s["EarlyUke"]) and kind == "uke" and not hold:
            return "U"
        if twice(s["CleanAt"]) and not hold:
            info["clean_zone"] = True
            if s["NoThrowaway"]:
                if sit["best_throwaway"]:
                    return "S"
                info["short_pv"] = bool(sit["short_pv"])
            if s["NoCheck"] and sit["best_check"] and not sit["best_capture"]:
                return "K"
        if not twice(s["Permit"]):
            return None
        info["zone"] = True
        if hold:
            info["stay"] = "hold"
            return None
        if v <= -s["Force"]:
            return "F"
        if s["NoPawnThrowaway"] and sit["best_pawn_throwaway"]:
            info["pawn"] = True
            return "S"
        if kind == "threat":
            return "T"
        if kind == "uke":
            return "U"
        if kind == "other" and v <= -s["Quiet"]:
            return "D"
        if kind == "check" and v <= -s["CheckValue"]:
            return "C"
        if s["MaxLostTurns"] and lost >= s["MaxLostTurns"]:
            return "W"
        info["stay"] = kind if kind in STAY else "other"
        return None
