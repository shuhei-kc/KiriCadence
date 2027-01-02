# KiriCadence

定跡USIラッパー。将棋GUI / floodgate クライアントからは1つのエンジンに見え、
優先度順に定跡を引いて、無ければ本体エンジンに渡す。対局中に定跡を外れた局面を
BookMiner GUI の受付箱へ送る連携も持つ（任意）。

設計は [DESIGN.md](DESIGN.md)。

**含まないもの**: 定跡・エンジン・評価関数・棋譜、そして **BookMiner 本体**
（採掘エンジン・GUI・ペタショック化）。このリポジトリにあるのは、
既に動いている BookMiner GUI へ局面を「投入する側」のコードだけ。

## 構成

```
KiriCadence/
  run.bat                  将棋GUIにエンジンとして登録する
  config.txt               設定（config-sample.txt を複製して作る）
  book-ignore.txt          使わない定跡ファイル（任意）
  book-side.txt            定跡の採用手番の読み替え（任意）
  book-stop.txt            到達したらその対局で定跡を使わない局面（任意）
  resign.txt               投了タイミングの条件（任意。既定は無効）
  bookminer-remote.json    定跡離脱の送り先（任意）
  wrapper/                 ラッパー本体
  book/                    定跡（共有フォルダを直接指してもよい）
  logs/                    wrapper.log / decisions.jsonl / bookminer-live/
```

`config.txt` と上の4つの任意ファイルは環境ごとの設定なので git 管理しない。
それぞれ `*-sample.*` を複製して作る。

## セットアップ

1. **Python 3.10 以上** と依存を入れる: `python -m pip install -r requirements.txt`（cshogi・numpy）。
   `run.bat` は `py -3.12` を呼ぶので、別のバージョンならそこを書き換える。
2. `config-sample.txt` を `config.txt` に複製し、`EnginePath` と `BookDir` を合わせる。
3. 将棋GUI / floodgate クライアントに `run.bat` をエンジンとして登録する。

定跡は別PCの共有フォルダをそのまま `BookDir` に指定できる。照会のたびに開いて閉じるので、
対局中に差し替えられても次の照会から反映される。ファイルの増減は次の対局開始から。

## よく変えるところ

どれもエンジン再起動は不要で、次の対局開始（usinewgame）から反映される。

| やりたいこと | 編集するもの |
|---|---|
| 使わない定跡を増減 | `book-ignore.txt`（ファイル名のglob、1行1つ）。`BookIgnoreFile` で指す |
| 定跡の採用手番を読み替え（共有定跡のファイル名は変えない） | `book-side.txt`（`<glob> <b/w/x>`）。`BookSideFile` で指す |
| ある局面に到達した対局では定跡を使わない | `book-stop.txt`（`<b/w/x> position …`）。`BookStopFile` で指す |
| 投了タイミングの有効・無効、各条件、数値 | `resign.txt`（`名前 値`）。`ResignFile` で指す |
| 採掘への送信を止める | `config.txt` の `BookMinerLive 0` |
| 採用ロジックの値 | `config.txt` の `BookMinDepth` / `TieBreak` / `BookDepthBonus` / `BookPVMaxPly` / `BookEdgePawnLast` / `BookPawn44Last` / `BookPawnSacLast` / `BookDepthTie` |

## エンジンの設定

KiriCadence はエンジンのオプションを持たない。スレッド数・ハッシュなどを将棋GUIの指定に
関係なく固定したいときは、やねうら王本来の仕組みである **`engine_options.txt`** を
**エンジンの実行ファイルと同じフォルダ**に置く。

```
Threads 12
USI_Hash 4096
ResignValue 1200
NetworkDelay 2000
NetworkDelay2 3000
```

- 書式は `名前 値`（`名前=値` や、`usi` 応答と同じ `option name ... default ...` の行でもよい）。
- **コメントは書けない**。`#` で始まる行も「そのような名前のオプションは無い」というエラーになる。
- 書いた値は将棋GUIからの setoption では変えられなくなる。
- エンジンは isready のたびにこのファイルを読むが、一度固定した値は書き換えても変わらない。
  **値の変更・削除はエンジンの再起動で反映**される（行の追加だけは次の isready から効く）。
- エンジンが固定した値と、名前の書き損じは `logs/wrapper.log` の `[Engine]` に残る。

やねうら王系のエンジンの機能なので、それ以外のエンジンでは効かない。
以前の `EngineThreads` / `EngineHash` / `EngineOptionsFile` は廃止した。
`config.txt` に残っていると、起動時に移し先つきの警告を出して無視する。

## 定跡の読み筋

`BookPVMaxPly 8` で、採用手を含む最大８手をUSIの`info ... pv ...`へ送る。各手で手番に合う全定跡を優先順から照会し直し、a・deep2・depth条件を通常と同じように適用する。途中で上位定跡へ合流すればそちらを使う。

`1`なら１手表示。定跡外れ・終端・循環・先手の千日手回避で終了し、長く指定した場合も延長照会は約200msを目安に打ち切る。表示用の盤面・出現回数・乱数を分け、採用手・生の出力評価値・実対局の記録やBookMiner投入は変えない。延長照会の失敗でも採用手はそのまま返す。

## BookMiner 連携（任意）

`BookMinerLive 1` にすると、自戦中に次の局面を BookMiner GUI の受付箱へ送る。
既定は `0` で、BookMiner が無くても対局できる。

- **定跡離脱**: 自分の実際の手番で定跡を外れた最初の局面。全USI手順をそのまま渡し、６手延長・eval_limit 2000・200手上限。
  定跡外のまま続く各手は送らない。定跡へ戻ってから再び外れたら、その離脱も送る。
- **depth0候補**: 定跡を使った手番で、実際の選択手の**生のvalue−30以上**にある合法なdepth0候補を、
  valueが高い順（同値はUSI文字順）に最大３手。候補を１手指した後のSFEN単体から同じ条件で送る。
  選択した定跡ファイルの候補だけが対象で、この判定に `BookDepthBonus` は加えない。
- 件数制限はない。同じ投入先局面は固定ID（`kc-live-<局面のsha>`）で二重投入しない。
  複数のPCが同じ受付箱へ送っても重複しない。
- 対象は usinewgame から gameover までの、時計付き対局goと実際のponderhitだけ。
  検討・予測ponderだけ・千日手回避・定跡OFF・読込障害は送らない。
- 対局スレッドは送信を待たない。失敗しても対局は続く。

### 送り先

`bookminer-remote-sample.json` を `bookminer-remote.json` に複製し、
`config.txt` の `BookMinerRemoteConfig` で指す。

| `transport` | 経路 | 実装 |
|---|---|---|
| `shared_inbox` | BookMiner GUI の作業フォルダ（`work`）を共有フォルダ越しに見て、その `control/` 受付箱へ直接書く | `wrapper/shared_bookminer.py` |
| 指定なし | `ssh_command`（固定の引数配列）へJSONをstdinで送る | `wrapper/remote_bookminer.py` |

`shared_inbox` では、GUIの生存を `gui-status.json` の心拍で判定する。心拍が止まっていれば投入しない。
停止中のGUIを起動することはなく、送信済みかもしれない入力を別IDで送り直すこともない。
`remote_root` / `share_root` は、GUI側のローカルパスで返ってくる受理記録を共有パスへ読み替えるための対応。

受付側に必要なのは、`gui-status.json` と `control/` の受付・結果確認に対応した BookMiner GUI。
素の BookMiner 実行ファイルへ直接つなぐ方式ではなく、GUIのソースや採掘本体はこのリポジトリに含まれない。

`BookMinerRemoteConfig` を指定しない場合、`wrapper/bookminer_live.py` は同じPCの
`YOSC/tools/`（BookMiner GUI 側のツール。**このリポジトリには含まれない**）を使って投入しようとする。
BookMiner GUI を動かしているPC自身のための経路。

### 記録

受付記録は `logs/bookminer-live/kc-live-*.json`、実入力は同名 `.txt`、通常ログは `logs/wrapper.log` の `[BookMinerLive]`。
`accepted` は受理であって、探索完了や定跡への反映とは別。保存・ペタショック化・定跡への反映は BookMiner GUI 側の仕事。

## 定跡修正タスクの書き出し（任意）

`TaskDir` を指定すると、対局中に自分の評価値が `TaskEvalThreshold`（既定1000）に達した時点の棋譜を
タスクとして書き出す（1対局1回、既定は負け側のときだけ）。書き出したタスクを処理する側はこのリポジトリに含まれない。

## book/ の命名規約

```
<3桁優先度>_<採用手番(b/w/x)>_<名前>.<db|ybb>
例: 000_b_absolute.db  100_x_book.db  900_b_peta1501plus.db
```

- 数値が小さいほど高優先。優先度の高い順に照会し、採用手が無ければ次へ。
- `b`=先手番の局面のみ / `w`=後手番のみ / `x`=両方。
  同じ優先度では b/w を x より先に見る。
- **.db は SFEN 文字列順ソート必須** (二分探索の前提)。非ソートを実行時に
  検出したファイルは次の usinewgame までスキップされ、ログに残る。
  `replay.py --check-book` で事前検証できる。
- **手書き定跡は depth 列 (4列目) を忘れずに**。省略すると depth 0 となり
  既定の `BookMinDepth 1` では一切採用されない。
- どのファイルも直接検索→先後反転 (flip) 検索の順で必ず両方引く。
- 対局の合間 (usinewgame) にファイルの追加・削除・差し替えが反映される。
  照会の都度 open/close するため、対局中でも外部からの差し替えは安全。

## 主な仕様

- `BookDepthBonus a` で、不利局面（合法候補の元の最善valueが負）だけ
  **選択用スコア `value + a * depth` が最大の手**を選ぶ。同率なら従来のdeep2で
  決める。0・正の局面ではdepth加算なし。deep2が比べる応手列にも、その応手局面が
  不利なら同じ補正を使う。**USI出力・決定ログ・修正タスク判定は選んだ手の元value**。
  定跡ファイルの評価値・depthは書き換えない。0以上の有限の小数も指定可。
  既定0（無効）。小数の比較でも同点判定を保つ。
  .dbとdepth付き.ybbに対応し、depth無し.ybbではdepth=0として扱う。
- **角成と角不成が同じ value なら、角不成は最初に除く。** depth の加点・depth の足切り・
  採用回数・deep 系のタイブレークのどれよりも先に外す。value が違うときは何もしない。
  角成のほうが depth 不足で採用できない場合も、角不成には戻さずエンジンへ渡す。
- depth < `BookMinDepth` (既定1) の最善手は指さず、局面ごと次のファイル→
  エンジンへ渡す (ペタショック定跡の未伝播の葉を弾く)。
- value 同値は `TieBreak deep2` (既定): 相手の応手列を突き合わせ、
  差が2順位連続で同じ向きについた所で、相手の有力な選択肢が少ない側を選ぶ
  (DESIGN.md §6.2)。従来の `deep` (最初の差で決める) / `random` / `first` も選択可。
- **千日手**: 先手番で同一局面2回目以降は定跡をフル無視してエンジンに
  打開させる。初出局面でも、通常選択した先手定跡手の着手後が棋譜内の既出局面なら
  その手を不採用にして直接エンジンへ渡す（同点手・別ファイルへの選び直しはしない）。
  この回避をBookMinerへの定跡離脱・depth0投入には数えず、定跡PVも直前で止める。
  後手番では、現局面が定跡に登録されていれば、全合法手から
  この対局の既出局面へ1手で戻れる手を最優先する（未登録手も対象）。
  盤面・手番・持駒を一致判定し、手数は無視する。戻れなければ通常の定跡選択。
  ただし**自分の連続王手で戻る手**（同じ局面が直前に現れてから自分の手がすべて王手）は、
  繰り返すと反則負けになるので合流に使わない。通常の定跡選択がその手を選んだときも
  不採用にしてエンジンへ渡す（決定ログは miss/reason=perpetual_check_guard）。先後とも。
- **searchmoves つきの go** は定跡を引かずに本体へ渡す（指定された手以外を定跡が返さないように）。
- **定跡停止局面** (`BookStopFile`): 書いた局面に一度でも到達した対局では、以後の自分の手番で
  定跡を使わずエンジンに任せる。次の対局で元に戻る。行頭の `b`/`w`/`x` は、自分が先手番・後手番・
  どちらの対局に効かせるか。到達は盤面・手番・持駒の一致で見て、手順が違っても同じ局面なら到達。
  その局面が相手の手番でもよい。意図して外すので、BookMinerへの定跡離脱・depth0投入には数えない。
  書き損じのあるファイルは丸ごと前の内容を維持する（止めたい局面が黙って外れないように）。
- **端歩の後回し** (`BookEdgePawnLast 1`。既定は 0 = 無効): 角換わり（持ち駒が互いに角1枚だけ）の先手番で、
  同率最善の中に「自分から突く端歩」以外の手があれば、端歩を候補から外す。端歩しか無ければそのまま指す。
  対象は、後手の歩が1三にいるときの▲1六歩と、9三にいるときの▲9六歩。後手が先に△1四歩・△9四歩と
  突いているなら受ける手なので対象外。value が違う手には何もしない。depth の足切りの後、
  採用回数・deep 系タイブレークの前に働く。定跡の読み筋の表示と、タイブレークが比べる先の応手は変えない。
- **△4四歩の後回し** (`BookPawn44Last 1`。既定は 0 = 無効): 角換わり（持ち駒が互いに角1枚だけ）の後手番で、
  同率最善の中に△4四歩以外の手があれば、△4四歩を候補から外す。それしか無ければそのまま指す。
  対象は4三の歩を空いている4四へ突く手だけで、4四の駒を取る△同歩は対象外。value が違う手には何もしない。
  働く順番は端歩の後回しと同じで、`BookDepthTie` で加わった手も「ほかの同率最善」に数える。
- **突き捨ての後回し** (`BookPawnSacLast 1`。既定は 0 = 無効): 同率最善の中に歩の突き捨て以外の手があれば、
  突き捨てを候補から外す。突き捨てしか無ければそのまま指す。先手番・後手番とも、戦型や持ち駒は問わない。
  突き捨て = 自分の歩を空いているマスへ1つ進める手で、進んだ先に相手の歩が利いているもの
  （進んだ先のもう1つ前に相手の歩がいる）。駒を取る手・歩を打つ手・成る手は対象外。
  value が違う手には何もしない。働く順番は端歩の後回しと同じ。
- **depth差の同値を最善扱い** (`BookDepthTie 1`。既定は 0 = 無効): 元の最善 value が負の局面で、
  選ばれた手と「本当の value が同じ」手を同率最善に加え、タイブレーク (deep2 など) に渡す。
  ペタショック化は value を末端まで正確に伝えたうえで、書き出すときだけ「最善と同じ value だが
  depth が違う手」を 1 引く。そこで定跡上の最善が v のとき、value が v-1 の手を指した先を同じ定跡
  ファイルで引き、相手の最善応手が -v ならその手は本当は v と数える。指した先が定跡に無い手と、
  depth が最善手と同じなのに 1 引かれている手（同値として残すと循環する局面のもの）は戻さない。
  加えた手の間では `BookDepthBonus` の depth 加点は使わない。depth の足切りより前に働く。
  加えたときは wrapper.log に `depth差の同値を最善扱い` と出る。
- **投了タイミング** (`ResignFile`。既定は無効): 設定ファイルで `Enabled 1` にすると、エンジンの bestmove を
  条件がそろった手番だけ `bestmove resign` に差し替える。指し手の選び方は変えない。
  定跡手・検討（go infinite / go mate / 時計の無い go）・ponder 中は対象外。
  1. 評価値が `-Force`（既定 9999。自玉の詰みを含む）以下なら、何があっても投了。
  2. 評価値が `-Permit`（既定 1000）より上なら投了しない。
  3. 駒の取り合い中（相手が直前に駒を取った／こちらの最善手が駒を取る）は続行（`HoldOnExchange`）。
  4. 相手の直前の手が次のどれかなら投了：こちらの陣地への、こちらの駒に利かない駒打ち（歩を含む）／
     相手自身の陣地への金銀打ち／陣地の外から相手自身の陣地へ入った馬／最後の1枚の持ち駒を打った／
     最下段の飛車を 1〜4筋 ⇔ 6〜9筋 へ振った。

  各条件の有効・無効と数値は設定ファイルで変えられ、usinewgame ごとに読み直す。`LogOnly 1` なら投了せず
  「ここで投了していた」を `logs/wrapper.log` の `[Resign]` に書くだけ。条件そのものの書き換え・追加は
  `wrapper/resign.py` の `rule_*` と `RULES`。エンジン側の `ResignValue` が先に働くと、ここへ来る前に
  エンジンが投了するので、`Permit` より深い値にしておく。

  **Scheme 2（区切りで投了）**: 設定ファイルに `Scheme 2` と書くと、上の 1〜4 の代わりに次の順で見る
  （`wrapper/resign2.py`。書かなければ上の Scheme 1 のまま）。狙いは、負けが決まった後の王手・捨て駒を
  指さずに、区切りのいい所（詰めろを掛けられた・相手が手を戻した）で投げること。評価値は「自分の手番で
  2回続けて」閾値以下のときだけ使い、定跡手や評価値の無い手番をはさむと数え直す。
  1. 自玉の詰みを読んだ（`score mate`）→ 投了 (M)。やねうら王系の劣等局面の値（`cp -35281`）→ 投了 (I)。
  2. 相手が駒を取り、こちらの最善手がその升で取り返す手なら、以下では投了しない（交換の途中で投げない）。
     `PointsValue` を書いたときだけ：2回続けて `-PointsValue` 以下で、相手玉がこちらの陣地（3段）に入っていて、
     こちらの点数（大駒5点・小駒1点。盤上の全部と持ち駒）が宣言に必要な点数（先手28・後手27）より
     `PointsShort`（既定 4）以上少ない → 投了 (P)。相入玉で点数が足りない局面は、エンジンによって評価値が
     浅いまま動かず、圏内に入らないまま数十手続くことがあるため。相手が宣言しないと最大手数の引き分けに
     なる対局も投げることになる。
  3. 2回続けて `-EarlyUke` 以下で、相手の直前の手が受けの手（相手自身の陣か玉のそばに手を入れた）→ 投了 (U)。
  4. 2回続けて `-CleanAt` 以下で、こちらの最善手が歩以外の捨て駒（読み筋で次に取られ、取り返さない）→ 投了 (S)、
     最善手が駒を取らない王手 → 投了 (K)。
  5. 2回続けて `-Permit` 以下（圏内）でなければ指す。
  6. 圏内で、`-Force` 以下 → 投了 (F)。相手の直前の手が、こちらの玉から2マス以内への駒を取らない手
     （詰めろの代用）→ 投了 (T)、受けの手 → 投了 (U)、その他の静かな手で `-Quiet` 以下 → 投了 (D)、
     王手で `-CheckValue` 以下 → 投了 (C)。圏内の手番が `MaxLostTurns` 回続いた次の手番 → 投了 (W)。
     駒を取られた直後・成られた直後は、F と W でしか投げない。
     `NoPawnThrowaway 1` と書いたときだけ：圏内で、こちらの最善手が歩の捨て駒（打つ手も突く手も。読み筋で
     次に取られ、取り返さない）→ 投了 (S)。駒を取られた直後などでも働く。捨てた歩を取られた直後は
     「駒を取られた直後」になり、歩を捨てては取られる手番が続くのを止める。圏外の歩の手筋はそのまま指す。

  閾値は `Preset`（`standard`／`middle`／`slow`）と `Scale`（評価値の倍率。エンジンの物差しに合わせる）で決め、
  個別の項目を書けばその値が優先される（一覧は `resign-sample.txt`）。値は Suisho12light の評価値が基準。
  `Compare 1` なら、ほかの `Preset` が投了を出した最初の手番を `[Resign] 参考:` として wrapper.log に書く。
  投了の理由（記号・評価値・相手の直前の手・最善手）と、圏内で指し続けた理由も `[Resign]` に出る。
  探索が `lowerbound` の行で終わった手番では投了せず、`upperbound` で終わったときはその値で判定する。
  Scheme 2 では、エンジン側の `ResignValue` は `Force` より深い値にする（先に働くと理由が記録に残らない）。
- 非合法手・終端手 (none/resign/win/null) は採用前に除外。
- 判定は毎go行うため、定跡を外れても合流すれば復帰する。
- 全判定を `logs/decisions.jsonl` (game_id付きJSONL) に記録
  → 定跡修正の入力に使える。

## 検証・テスト

```bash
py -3.12 wrapper\replay.py "startpos moves 7g7f 3c3d"
```

```bash
py -3.12 wrapper\replay.py --check-book
```

```bash
py -3.12 -m unittest discover -s wrapper\tests
```

依存: Python 3.10 以上 + cshogi + numpy。定跡読み書きは
`wrapper/yaneuraou_book_lib.py` (YaneuraOu-ScriptCollection CommonLib の
vendor コピー、[wrapper/VENDOR.md](wrapper/VENDOR.md) 参照) を使用。

## ライセンス

MIT License ([LICENSE](LICENSE))。ただし `wrapper/yaneuraou_book_lib.py` は
YaneuraOu-ScriptCollection からの vendor コピーで、こちらも MIT
(Copyright (c) 2025 yaneurao) —
[wrapper/LICENSE.YaneuraOu-ScriptCollection.txt](wrapper/LICENSE.YaneuraOu-ScriptCollection.txt)
を参照。

## 参考

- **[YaneuraOu-ScriptCollection](https://github.com/yaneurao/YaneuraOu-ScriptCollection)**
  (yaneurao 氏, MIT) — `wrapper/yaneuraou_book_lib.py` は同リポジトリ CommonLib の
  **無改変コピー** ([wrapper/VENDOR.md](wrapper/VENDOR.md))。
