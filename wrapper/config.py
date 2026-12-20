"""config.txt (やねうら王 Option 系の `名前 値` 形式) の読み込み (DESIGN.md §7)。

- 空行と `#` 始まりの行は無視。最初の空白までがキー、残り全体が値。
  キー・値とも前後の空白はトリム。BOM 耐性あり。
- 相対パスは config ファイルのあるディレクトリ基準で解決する。
- 起動時の不正値は ConfigError (起動失敗)。`usinewgame` 再読込では
  reload_book_settings() が前の値を維持して警告のみ返す (無人運用で落ちない)。
"""

from __future__ import annotations

import os
import re
import math
from dataclasses import dataclass, replace

CONFIG_ENV = "KIRICADENCE_CONFIG"

#: 代表的な TieBreak の値。deep{n} (n は1以上の整数。deep1 = deep) も受け付ける。
TIE_BREAK_CHOICES = ("deep2", "deep", "random", "first")
_DEEP_N = re.compile(r"deep([1-9][0-9]*)")

#: 既定値 (EnginePath のみ必須)
DEFAULTS = {
    "EnginePath": "",
    "EngineEncoding": "utf-8",
    "LogDir": "logs",
    "BookDir": "book",
    "BookMinDepth": "1",
    "TieBreak": "deep2",
    "BookDepthBonus": "0",  # 不利局面だけの選択用 value + a*depth。出力valueは不変。
    "BookPVMaxPly": "8",    # 採用手を含む定跡読み筋の最大手数。
    # 1 なら、角換わり (持ち駒が互いに角1枚だけ) の先手番で、同率最善の中に
    # 自分から突く端歩 (後手の歩が1三のときの▲1六歩、9三のときの▲9六歩) 以外の手があれば
    # そちらを優先する。既定は 0 (無効)。
    "BookEdgePawnLast": "0",
    # 1 なら、角換わり (同上) の後手番で、同率最善の中に△4四歩以外の手があればそちらを優先する。
    "BookPawn44Last": "0",
    "BookPawnSacLast": "0",
    "BookDepthTie": "0",
    "BookMinerLive": "0",
    "BookMinerWork": "YOSC/runtime/gui",
    "BookMinerRemoteConfig": "",
    # 照会しない定跡ファイル名のglobを1行1つ書いたファイル。空なら無効。
    # usinewgameごとに読み直すので、対局を止めずに編集できる。
    "BookIgnoreFile": "",
    # ファイル名の b/w/x を読み替える指定 (`<glob> <b/w/x>` を1行1つ)。空なら無効。
    # usinewgameごとに読み直す。
    "BookSideFile": "",
    # 定跡停止局面 (`<b/w/x> position ...` を1行1つ)。空なら無効。
    # 対局中に一度でも到達したら、その対局では以後定跡を使わない。usinewgameごとに読み直す。
    "BookStopFile": "",
    # 投了タイミングの設定ファイル (wrapper/resign.py)。空なら無効。usinewgameごとに読み直す。
    "ResignFile": "",
    # 定跡修正システムへの連携 (空なら無効)。対局中に自分の評価値が
    # TaskEvalThreshold を超えたら、その時点の棋譜をタスクとして書き出す。
    "TaskDir": "",
    "TaskEvalThreshold": "1000",
    # loss = 自分が負け側のときだけ投入 (既定)。win / both も指定可。
    "TaskEmitOn": "loss",
}

#: 廃止したキー。エンジンの設定はやねうら王本来の engine_options.txt
#: (エンジンの実行ファイルと同じフォルダ) に書く。古い config に残っていたら
#: 黙って無視せず、移し先を警告する。
REMOVED_KEYS = {
    "EngineThreads": "Threads <値>",
    "EngineHash": "USI_Hash <値>",
    "EngineOptionsFile": "<名前> <値> (そのファイルの各行)",
}

#: usinewgame ごとに再読込するキー (それ以外は起動時のみ)
RELOADABLE_KEYS = ("BookDir", "BookMinDepth", "TieBreak", "BookDepthBonus", "BookPVMaxPly", "BookEdgePawnLast", "BookPawn44Last", "BookPawnSacLast", "BookDepthTie", "BookMinerLive", "BookMinerWork", "BookMinerRemoteConfig", "BookIgnoreFile", "BookSideFile", "BookStopFile", "ResignFile")


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    config_path: str
    base_dir: str          # 相対パス解決の基準 (config ファイルの場所)
    engine_path: str       # 空なら定跡専用モード
    engine_encoding: str
    log_dir: str
    book_dir: str
    book_min_depth: int
    tie_break: str
    task_dir: str
    task_eval_threshold: int
    task_emit_on: str
    book_depth_bonus: float = 0
    bookminer_live: bool = False
    bookminer_work: str = ""
    book_pv_max_ply: int = 8
    bookminer_remote_config: str = ""
    book_ignore_file: str = ""
    book_side_file: str = ""
    book_stop_file: str = ""
    resign_file: str = ""
    book_edge_pawn_last: bool = False
    book_depth_tie: bool = False
    book_pawn_44_last: bool = False
    book_pawn_sac_last: bool = False


def parse_option_text(text: str) -> tuple[dict[str, str], list[str]]:
    """`名前 値` 形式のテキストを {キー: 値} にする。(値, 警告リスト)。"""
    values: dict[str, str] = {}
    warnings: list[str] = []
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.lstrip("﻿").strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        key = parts[0].strip()
        value = _unquote(parts[1].strip()) if len(parts) > 1 else ""
        if key in REMOVED_KEYS:
            warnings.append(
                f"{key} は廃止 (無視)。エンジンと同じフォルダの engine_options.txt に "
                f"`{REMOVED_KEYS[key]}` と書く (line {lineno})")
            continue
        if key not in DEFAULTS:
            warnings.append(f"未知の設定キーを無視: {key} (line {lineno})")
            continue
        if key in values:
            warnings.append(f"設定キーが重複 (後の値を採用): {key} "
                            f"(line {lineno})")
        values[key] = value
    return values, warnings


def _unquote(value: str) -> str:
    """囲み引用符を外す (Windows でパスを "..." で書きがちなため)。"""
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        return value[1:-1].strip()
    return value


def _resolve(base_dir: str, path: str) -> str:
    if not path:
        return path
    return path if os.path.isabs(path) else os.path.join(base_dir, path)


def _validate_book_min_depth(raw: str) -> int:
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"BookMinDepth は整数が必要: {raw!r}")
    if value < 0:
        raise ConfigError(f"BookMinDepth は 0 以上が必要: {value}")
    return value


def _validate_threshold(raw: str) -> int:
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"TaskEvalThreshold は整数が必要: {raw!r}")
    if value < 0:
        raise ConfigError(f"TaskEvalThreshold は 0 以上が必要: {value}")
    return value


def _validate_depth_bonus(raw: str) -> float:
    try:
        value = float(raw)
    except ValueError:
        raise ConfigError(f"BookDepthBonus は0以上の有限の数値が必要: {raw!r}")
    if not math.isfinite(value) or value < 0:
        raise ConfigError(f"BookDepthBonus は0以上の有限の数値が必要: {raw!r}")
    return value


def _validate_live(raw: str) -> bool:
    if raw.lower() not in ('0', '1', 'false', 'true'):
        raise ConfigError(f'BookMinerLive は0/1またはfalse/trueが必要: {raw!r}')
    return raw.lower() in ('1', 'true')


def _validate_flag(key: str, raw: str) -> bool:
    if raw.lower() not in ('0', '1', 'false', 'true'):
        raise ConfigError(f'{key} は0/1またはfalse/trueが必要: {raw!r}')
    return raw.lower() in ('1', 'true')


def _validate_book_pv_max_ply(raw: str) -> int:
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f'BookPVMaxPly は1以上の整数が必要: {raw!r}')
    if value < 1:
        raise ConfigError(f'BookPVMaxPly は1以上の整数が必要: {raw!r}')
    return value


def _validate_emit_on(raw: str) -> str:
    value = raw.lower()
    if value not in ("loss", "win", "both"):
        raise ConfigError(f"TaskEmitOn は loss/win/both のいずれか: {raw!r}")
    return value


def _validate_tie_break(raw: str) -> str:
    value = raw.lower()
    match = _DEEP_N.fullmatch(value)
    if match:
        return "deep" if match.group(1) == "1" else value
    if value not in TIE_BREAK_CHOICES:
        raise ConfigError(
            f"TieBreak は {'/'.join(TIE_BREAK_CHOICES)} または deep{{n}} "
            f"(n は1以上の整数) のいずれか: {raw!r}")
    return value


def default_config_path() -> str:
    """既定は wrapper/ の1つ上 (KiriCadence ルート) の config.txt。"""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.environ.get(CONFIG_ENV) or os.path.join(root, "config.txt")


def load_config(path: str | None = None) -> tuple[Config, list[str]]:
    """起動時読み込み。読めない・不正値は ConfigError (起動失敗)。"""
    path = path or default_config_path()
    try:
        with open(path, encoding="utf-8-sig") as f:
            text = f.read()
    except OSError as e:
        raise ConfigError(f"config を読めません: {path}: {e}")

    raw, warnings = parse_option_text(text)
    values = dict(DEFAULTS)
    values.update(raw)

    if not values["EnginePath"]:
        warnings.append("EnginePath が未設定 (定跡専用モードで動作)")

    base_dir = os.path.dirname(os.path.abspath(path))
    config = Config(
        config_path=os.path.abspath(path),
        base_dir=base_dir,
        engine_path=_resolve(base_dir, values["EnginePath"]),
        engine_encoding=values["EngineEncoding"] or "utf-8",
        log_dir=_resolve(base_dir, values["LogDir"] or DEFAULTS["LogDir"]),
        book_dir=_resolve(base_dir, values["BookDir"] or DEFAULTS["BookDir"]),
        book_min_depth=_validate_book_min_depth(values["BookMinDepth"]),
        tie_break=_validate_tie_break(values["TieBreak"]),
        task_dir=_resolve(base_dir, values["TaskDir"]),
        task_eval_threshold=_validate_threshold(values["TaskEvalThreshold"]),
        task_emit_on=_validate_emit_on(values["TaskEmitOn"]),
        book_depth_bonus=_validate_depth_bonus(values["BookDepthBonus"]),
        bookminer_live=_validate_live(values["BookMinerLive"]),
        bookminer_work=_resolve(base_dir, values["BookMinerWork"]),
        book_pv_max_ply=_validate_book_pv_max_ply(values["BookPVMaxPly"]),
        bookminer_remote_config=_resolve(base_dir,values['BookMinerRemoteConfig']),
        book_ignore_file=_resolve(base_dir, values['BookIgnoreFile']),
        book_side_file=_resolve(base_dir, values['BookSideFile']),
        book_stop_file=_resolve(base_dir, values['BookStopFile']),
        resign_file=_resolve(base_dir, values['ResignFile']),
        book_edge_pawn_last=_validate_flag('BookEdgePawnLast', values['BookEdgePawnLast']),
        book_depth_tie=_validate_flag('BookDepthTie', values['BookDepthTie']),
        book_pawn_44_last=_validate_flag('BookPawn44Last', values['BookPawn44Last']),
        book_pawn_sac_last=_validate_flag('BookPawnSacLast', values['BookPawnSacLast']),
    )
    return config, warnings


def reload_book_settings(config: Config) -> tuple[Config, list[str]]:
    """usinewgame 用の再読込。RELOADABLE_KEYS だけ更新する。

    読めない・不正値のキーは**前の値を維持**して警告を返し、決して例外を
    投げない (無人運用中の config 書き損じで落ちない。DESIGN.md §7)。
    """
    try:
        with open(config.config_path, encoding="utf-8-sig") as f:
            text = f.read()
    except OSError as e:
        return config, [f"config 再読込失敗 (前の値で続行): {e}"]

    raw, warnings = parse_option_text(text)
    updated = config
    if 'BookMinerRemoteConfig' in raw:
        updated=replace(updated,bookminer_remote_config=_resolve(config.base_dir,raw['BookMinerRemoteConfig']))
    if "BookMinerLive" in raw:
        try: updated = replace(updated, bookminer_live=_validate_live(raw["BookMinerLive"]))
        except ConfigError as e: warnings.append(f'{e} (前の値を維持)')
    if "BookIgnoreFile" in raw:
        updated = replace(updated, book_ignore_file=_resolve(config.base_dir, raw["BookIgnoreFile"]))
    if "BookSideFile" in raw:
        updated = replace(updated, book_side_file=_resolve(config.base_dir, raw["BookSideFile"]))
    if "BookStopFile" in raw:
        updated = replace(updated, book_stop_file=_resolve(config.base_dir, raw["BookStopFile"]))
    if "ResignFile" in raw:
        updated = replace(updated, resign_file=_resolve(config.base_dir, raw["ResignFile"]))
    if raw.get("BookMinerWork"):
        updated = replace(updated, bookminer_work=_resolve(config.base_dir, raw["BookMinerWork"]))

    if "BookDir" in raw and raw["BookDir"]:
        updated = replace(updated,
                          book_dir=_resolve(config.base_dir, raw["BookDir"]))
    if "BookMinDepth" in raw:
        try:
            updated = replace(
                updated,
                book_min_depth=_validate_book_min_depth(raw["BookMinDepth"]))
        except ConfigError as e:
            warnings.append(f"{e} (前の値 {config.book_min_depth} を維持)")
    if "TieBreak" in raw:
        try:
            updated = replace(updated,
                              tie_break=_validate_tie_break(raw["TieBreak"]))
        except ConfigError as e:
            warnings.append(f"{e} (前の値 {config.tie_break!r} を維持)")
    if "BookDepthBonus" in raw:
        try:
            updated = replace(updated, book_depth_bonus=_validate_depth_bonus(raw["BookDepthBonus"]))
        except ConfigError as e:
            warnings.append(f"{e} (前の値 {config.book_depth_bonus} を維持)")
    if "BookEdgePawnLast" in raw:
        try:
            updated = replace(updated, book_edge_pawn_last=_validate_flag(
                'BookEdgePawnLast', raw['BookEdgePawnLast']))
        except ConfigError as e:
            warnings.append(f'{e} (前の値 {int(config.book_edge_pawn_last)} を維持)')
    if "BookPawn44Last" in raw:
        try:
            updated = replace(updated, book_pawn_44_last=_validate_flag(
                'BookPawn44Last', raw['BookPawn44Last']))
        except ConfigError as e:
            warnings.append(f'{e} (前の値 {int(config.book_pawn_44_last)} を維持)')
    if "BookPawnSacLast" in raw:
        try:
            updated = replace(updated, book_pawn_sac_last=_validate_flag(
                'BookPawnSacLast', raw['BookPawnSacLast']))
        except ConfigError as e:
            warnings.append(f'{e} (前の値 {int(config.book_pawn_sac_last)} を維持)')
    if "BookDepthTie" in raw:
        try:
            updated = replace(updated, book_depth_tie=_validate_flag(
                'BookDepthTie', raw['BookDepthTie']))
        except ConfigError as e:
            warnings.append(f'{e} (前の値 {int(config.book_depth_tie)} を維持)')
    if "BookPVMaxPly" in raw:
        try:
            updated = replace(updated, book_pv_max_ply=_validate_book_pv_max_ply(raw['BookPVMaxPly']))
        except ConfigError as e:
            warnings.append(f'{e} (前の値 {config.book_pv_max_ply} を維持)')
    return updated, warnings
