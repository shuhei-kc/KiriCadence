"""投了タイミング Scheme 2: 判定 (resign2.py) と、設定・ログ・wrapper とのつなぎ (resign.py)。

エンジンは使わない。resign2_cases.json は実戦から拾った実例 (設定ごとに、投了の理由1つにつき
1件と、指し続ける場面)。history はその手番より前の自分の手番の評価値 (新しいものが最後)、
info はその手番の最後の info 行。
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
import cshogi
import resign2 as R2
from resign import KEYS, ResignJudge, parse_settings
from test_units import make_wrapper, StubEngine

HERE = Path(__file__).resolve().parent

# 平手から。後手 (自分) の手番は 3, 5, 7, 9 手目の後。
OPENING = ['7g7f', '3c3d', '2g2f', '8c8d', '2f2e', '8d8e', '6i7h', '4a3b', '3i3h', '8e8f']
# 相手の直前の手: 2g2f・2f2e は「その他」、6i7h・3i3h は「受けの手」(相手自身の陣地の手)
MY_MOVES = {3: '8c8d', 5: '8d8e', 7: '4a3b', 9: '8e8f'}


def pos(ply):
    return 'position startpos moves ' + ' '.join(OPENING[:ply])


def board_of(position):
    parts = position.split()
    board = cshogi.Board()
    idx = parts.index('moves') if 'moves' in parts else len(parts)
    if parts[1] == 'sfen':
        board.set_sfen(' '.join(parts[2:idx]))
    for token in parts[idx + 1:]:
        move = board.move_from_usi(token)
        assert move and board.is_legal(move), token
        board.push(move)
    return board


def info(score, pv):
    kind = score if isinstance(score, str) else f'cp {score}'
    return f'info depth 20 seldepth 30 multipv 1 score {kind} nodes 1000 pv {pv}'


def load_cases():
    with open(HERE / 'resign2_cases.json', encoding='utf-8') as f:
        return json.load(f)


class RealCases(unittest.TestCase):
    def run_case(self, case):
        judge = R2.Judge(R2.PRESETS[case['setting']])
        judge.new_game()
        ply = R2.ply_of(case['position'])
        for back, value in enumerate(reversed(case['history']), start=1):
            judge.history[ply - 2 * back] = value
        judge.start_search()
        judge.observe(case['info'])
        hit = judge.decide(case['bestmove'], case['position'])
        return hit[0] if hit else None

    def test_real_cases(self):
        cases = load_cases()
        self.assertGreaterEqual(len(cases), 30)
        for case in cases:
            with self.subTest(setting=case['setting'], what=case['what']):
                self.assertEqual(self.run_case(case), case['expect'])

    def test_every_reason_is_covered(self):
        for name in ('標準', '中間'):
            seen = {c['expect'] for c in load_cases() if c['setting'] == name}
            # P (入玉の点数負け) は既定では無効なので、PointsTests で見る
            self.assertEqual(seen - {None}, set(R2.REASONS) - {'P'}, name)


class ParseInfoTests(unittest.TestCase):
    def test_cp_and_pv(self):
        self.assertEqual(
            R2.parse_info('info depth 20 seldepth 30 score cp -1234 nodes 5 pv 7g7f 3c3d 2g2f'),
            (-1234, ['7g7f', '3c3d', '2g2f'], False, None))

    def test_mate_is_flagged(self):
        self.assertEqual(R2.parse_info('info depth 9 score mate -7 pv 5i4h'), (-R2.MATE, ['5i4h'], True, None))
        self.assertEqual(R2.parse_info('info depth 9 score mate 5 pv 5i4h')[::2], (R2.MATE, True))
        self.assertEqual(R2.parse_info('info depth 9 score mate - pv 5i4h')[::2], (-R2.MATE, True))

    def test_huge_cp_is_not_a_mate(self):
        self.assertEqual(R2.parse_info('info depth 9 score cp -35281 pv 5i4h'), (-35281, ['5i4h'], False, None))
        self.assertEqual(R2.parse_info('info depth 9 score cp -30000 pv 5i4h')[2], False)

    def test_bounds_are_reported(self):
        self.assertEqual(R2.parse_info('info depth 5 score cp -3000 lowerbound nodes 9 pv 7g7f'),
                         (-3000, ['7g7f'], False, 'lower'))
        self.assertEqual(R2.parse_info('info depth 5 multipv 1 score cp -3000 upperbound pv 7g7f')[3], 'upper')
        self.assertEqual(R2.parse_info('info depth 5 score mate -9 upperbound pv 7g7f')[2:], (True, 'upper'))

    def test_ignored_lines(self):
        for line in ('info string score cp -9999',
                     'info depth 5 multipv 2 score cp -3000 pv 7g7f',
                     'info depth 5 nodes 100', 'bestmove 7g7f'):
            self.assertIsNone(R2.parse_info(line), line)

    def test_merge_keeps_the_longer_pv_of_the_same_move(self):
        exact = R2.parse_info('info depth 9 score cp -2100 pv 7g7f 3c3d 2g2f')
        low = R2.parse_info('info depth 10 score cp -2300 upperbound pv 7g7f')
        self.assertEqual(R2.merge_info(exact, low), (-2300, ['7g7f', '3c3d', '2g2f'], False, 'upper'))
        other = R2.parse_info('info depth 10 score cp -1900 lowerbound pv 2g2f')
        self.assertEqual(R2.merge_info(exact, other), (-1900, ['2g2f'], False, 'lower'))
        self.assertEqual(R2.merge_info(None, low), (-2300, ['7g7f'], False, 'upper'))
        self.assertEqual(R2.merge_info(low, exact), exact)

    def test_multipv_1_is_used(self):
        self.assertEqual(R2.parse_info('info depth 5 multipv 1 score cp 12 pv 7g7f')[0], 12)

    def test_ply_of(self):
        self.assertEqual(R2.ply_of('position startpos'), 0)
        self.assertEqual(R2.ply_of(pos(5)), 5)
        self.assertEqual(R2.ply_of('position sfen 4k4/9/9/9/9/9/9/9/4K4 b - 1 moves 5i5h 5a5b'), 2)
        self.assertIsNone(R2.ply_of(''))


class JudgeTests(unittest.TestCase):
    def judge(self, name='標準', **changes):
        judge = R2.Judge(dict(R2.PRESETS[name], **changes))
        judge.new_game()
        return judge

    def turn(self, judge, ply, score, best=None, pv=None, position=None):
        best = best or MY_MOVES[ply]
        judge.start_search()
        if score is not None:
            judge.observe(info(score, pv or best))
        hit = judge.decide(best, position or pos(ply))
        return hit[0] if hit else None

    def test_mate_resigns_at_once(self):
        self.assertEqual(self.turn(self.judge('じっくり'), 3, 'mate -9'), 'M')
        self.assertIsNone(self.turn(self.judge('じっくり'), 3, 'mate 9'))
        self.assertIsNone(self.turn(self.judge('じっくり', MateResign=0), 3, 'mate -9'))

    def test_inferior_value_resigns_at_once_but_is_not_a_mate(self):
        judge = self.judge('じっくり')
        self.assertEqual(self.turn(judge, 3, -35281), 'I')
        self.assertFalse(judge.last['mate'])
        self.assertIsNone(self.turn(self.judge('じっくり'), 3, 35281))
        # 無効にすると普通の評価値: 1回では投げず、2回続けば大差 (F)
        judge = self.judge('じっくり', InferiorCp=0)
        self.assertIsNone(self.turn(judge, 3, -35281))
        self.assertEqual(self.turn(judge, 5, -35281), 'F')

    def test_mate_flag_and_inferior_value_are_separate(self):
        judge = self.judge('標準', InferiorCp=0)
        self.assertEqual(self.turn(judge, 3, 'mate -5'), 'M')
        self.assertTrue(judge.last['mate'])
        judge = self.judge('標準', MateResign=0)
        self.assertIsNone(self.turn(judge, 3, 'mate -5'))       # I にも当たらない

    def test_search_that_ends_on_a_lowerbound_does_not_resign(self):
        # もっと良い手が見つかった途中 (本当の値はこれ以上)。直前の確定値では投げない
        judge = self.judge('中間')
        self.assertIsNone(self.turn(judge, 3, -9000))
        judge.start_search()
        judge.observe(info(-9000, MY_MOVES[5]))
        judge.observe(info('cp -8800 lowerbound', MY_MOVES[5]))
        self.assertIsNone(judge.decide(MY_MOVES[5], pos(5)))
        self.assertEqual((judge.last['stay'], judge.last['bound'], judge.last['zone']), ('lower', 'lower', True))
        self.assertEqual(judge.history[5], -8800)                 # 値は残す
        self.assertEqual(self.turn(judge, 7, -9000), 'F')         # 次の手番の「前の手番」になる

    def test_lowerbound_mate_is_not_a_mate_read(self):
        judge = self.judge('中間')
        judge.start_search()
        judge.observe(info('mate -9', MY_MOVES[3]))
        judge.observe(info('mate -11 lowerbound', MY_MOVES[3]))
        self.assertIsNone(judge.decide(MY_MOVES[3], pos(3)))
        judge.start_search()
        judge.observe(info('cp -35281 lowerbound', MY_MOVES[5]))
        self.assertIsNone(judge.decide(MY_MOVES[5], pos(5)))

    def test_search_that_ends_on_an_upperbound_uses_that_value(self):
        # 本当の値はこれ以下。その値で判定する
        judge = self.judge('中間')
        self.assertIsNone(self.turn(judge, 3, -9000))
        judge.start_search()
        judge.observe(info(-3000, MY_MOVES[5]))
        judge.observe(info('cp -4200 upperbound', MY_MOVES[5]))
        hit = judge.decide(MY_MOVES[5], pos(5))
        self.assertEqual((hit[0], judge.last['value'], judge.last['bound']), ('F', -4200, 'upper'))
        judge = self.judge('中間')
        judge.start_search()
        judge.observe(info('mate -9 upperbound', MY_MOVES[3]))
        self.assertEqual(judge.decide(MY_MOVES[3], pos(3))[0], 'M')

    def test_exact_line_after_a_bound_wins(self):
        judge = self.judge('中間')
        self.assertIsNone(self.turn(judge, 3, -9000))
        judge.start_search()
        judge.observe(info('cp -8800 lowerbound', MY_MOVES[5]))
        judge.observe(info(-8700, MY_MOVES[5]))
        self.assertEqual(judge.decide(MY_MOVES[5], pos(5))[0], 'F')

    def test_needs_two_turns_in_a_row(self):
        judge = self.judge()
        self.assertIsNone(self.turn(judge, 3, -9000))            # 前の手番の評価値が無い
        self.assertEqual(self.turn(judge, 5, -9000), 'F')

    def test_turn_without_eval_breaks_the_chain(self):
        judge = self.judge('中間')     # 標準だと9手目の後は受けの手 (U) が先に当たる
        self.assertIsNone(self.turn(judge, 3, -9000))
        self.assertIsNone(self.turn(judge, 5, None))             # info 行が1つも来なかった手番
        self.assertIsNone(self.turn(judge, 7, -9000))
        self.assertEqual(judge.history, {3: -9000, 5: None, 7: -9000})
        self.assertEqual(self.turn(judge, 9, -9000), 'F')

    def test_turn_that_was_never_judged_breaks_the_chain(self):
        judge = self.judge('中間')     # 標準だと9手目の後は受けの手 (U) が先に当たる
        self.assertIsNone(self.turn(judge, 3, -9000))
        # 5手目の後は定跡手 (decide が呼ばれない)
        self.assertIsNone(self.turn(judge, 7, -9000))
        self.assertEqual(self.turn(judge, 9, -9000), 'F')

    def test_same_position_twice_is_one_turn(self):
        judge = self.judge()
        self.assertIsNone(self.turn(judge, 3, -9000))
        self.assertIsNone(self.turn(judge, 3, -9000))            # エンジン再起動後の送り直しなど

    def test_new_game_clears_history(self):
        judge = self.judge()
        self.turn(judge, 3, -9000)
        judge.new_game()
        self.assertEqual(judge.history, {})
        self.assertIsNone(self.turn(judge, 5, -9000))

    def test_good_position_never_resigns(self):
        judge = self.judge()
        for ply in (3, 5, 7, 9):
            self.assertIsNone(self.turn(judge, ply, -1400))

    def test_early_uke_only_in_standard(self):
        for name, want in (('標準', 'U'), ('中間', None), ('じっくり', None)):
            judge = self.judge(name)
            self.assertIsNone(self.turn(judge, 5, -1600))
            self.assertEqual(self.turn(judge, 7, -1600), want, name)   # 相手の直前の手 6i7h は受けの手

    def test_zone_logs_why_it_plays_on(self):
        judge = self.judge('じっくり')
        self.turn(judge, 3, -3500)
        self.assertIsNone(self.turn(judge, 5, -3500))            # その他の静かな手で Quiet (5000) より上
        self.assertTrue(judge.last['zone'])
        self.assertEqual(judge.last['stay'], 'other')

    def test_max_lost_turns(self):
        judge = self.judge('標準', Quiet=9000)                    # D を働かせない
        self.assertIsNone(self.turn(judge, 3, -2500))
        self.assertIsNone(self.turn(judge, 5, -2500))
        # 3手番続けて圏内 (3・5・7手目の後) だった次の手番で上限
        self.assertIsNone(self.turn(judge, 7, -2500, position=pos(6) + ' 2e2d'))
        self.assertEqual(self.turn(judge, 9, -2500, position=pos(6) + ' 2e2d 2c2d 2h2d'), 'W')

    def test_scaled(self):
        s = R2.scaled(R2.PRESETS['標準'], 0.8)
        self.assertEqual((s['Permit'], s['EarlyUke'], s['Quiet'], s['CheckValue'], s['Force'], s['CleanAt']),
                         (1600, 1200, 1600, 2400, 3200, 1200))
        self.assertEqual((s['MaxLostTurns'], s['InferiorCp']), (3, 30000))
        self.assertEqual(R2.scaled(R2.PRESETS['中間'], 0.8)['EarlyUke'], 0)

    def test_preset_names(self):
        self.assertEqual(R2.preset_name('middle'), '中間')
        self.assertEqual(R2.preset_name('Standard'), '標準')
        self.assertEqual(R2.preset_name('じっくり'), 'じっくり')
        self.assertIsNone(R2.preset_name('nazo'))


class SituationTests(unittest.TestCase):
    """相手の直前の手の種類と、自分の最善手の性質。自分=後手 (玉5一)、相手=先手 (玉5九)。"""

    def sit(self, sfen, last, best='5a5b', pv=None):
        cmd = f'position sfen {sfen} moves {last}'
        return R2.read_situation(cmd, best, pv if pv is not None else [best], R2.BASE)

    def test_kinds(self):
        self.assertEqual(self.sit('4k4/9/9/9/9/9/9/9/4K4 b G 1', 'G*5b', best='5a5b')['kind'], 'check')
        self.assertEqual(self.sit('4k4/9/9/9/9/9/9/9/4K4 b G 1', 'G*4c')['kind'], 'threat')
        self.assertEqual(self.sit('4k4/9/8p/8P/9/9/9/9/4K4 b - 1', '1d1c')['kind'], 'cap')
        self.assertEqual(self.sit('4k4/9/9/9/9/9/9/9/4K4 b G 1', 'G*5h')['kind'], 'uke')
        self.assertEqual(self.sit('4k4/9/9/9/9/9/9/9/4K4 b G 1', 'G*9e')['kind'], 'other')

    def test_promotion_far_from_my_king_is_promo(self):
        self.assertEqual(self.sit('4k4/9/P8/9/9/9/9/9/4K4 b - 1', '9c9b+')['kind'], 'promo')

    def test_promotion_next_to_my_king_counts_as_threat(self):
        # 駒を取らない成りが自玉から2マス以内: 成りより先に詰めろ (の代用) に数える
        self.assertEqual(self.sit('4k4/9/6P2/9/9/9/9/9/4K4 b - 1', '3c3b+')['kind'], 'threat')

    def test_capturing_promotion_is_a_capture(self):
        self.assertEqual(self.sit('4k4/6p2/6P2/9/9/9/9/9/4K4 b - 1', '3c3b+')['kind'], 'cap')

    def test_throwaway_needs_three_pv_moves(self):
        sfen, last = '4k4/9/9/9/9/9/9/9/4KG3 b r 1', '4i4h'
        best = 'R*5h'
        self.assertTrue(self.sit(sfen, last, best, [best, '5i5h', '5a5b'])['best_throwaway'])
        kept = self.sit(sfen, last, best, [best, '5i5h', '9a9b'])     # 形だけ。3手目が別の升なら捨て駒
        self.assertTrue(kept['best_throwaway'])
        not_taken = self.sit(sfen, last, best, [best, '5i4i', '5a5b'])
        self.assertFalse(not_taken['best_throwaway'])
        self.assertFalse(not_taken['short_pv'])
        for pv in ([best], [best, '5i5h'], [], ['5a5b', '5i5h', '5b5c']):
            short = self.sit(sfen, last, best, pv)
            self.assertFalse(short['best_throwaway'], pv)
            self.assertTrue(short['short_pv'], pv)

    def test_pawn_and_capture_are_never_throwaways(self):
        sfen, last = '4k4/9/9/9/9/9/9/9/4KG3 b p 1', '4i4h'
        pawn = self.sit(sfen, last, 'P*5h', ['P*5h'])
        self.assertFalse(pawn['best_throwaway'] or pawn['short_pv'])

    def test_best_move_flags(self):
        s = self.sit('4k4/9/9/9/9/9/9/9/4KG3 b r 1', '4i4h', 'R*5h', ['R*5h', '5i5h', '5a5b'])
        self.assertTrue(s['best_check'])
        self.assertFalse(s['best_capture'])
        s = self.sit('4k4/9/9/9/4r4/9/9/4P4/4K4 b - 1', '5h5g', '5e5g', ['5e5g'])
        self.assertTrue(s['best_capture'] and s['best_recapture'])


class CleanTests(unittest.TestCase):
    """汚れ止め (S・K)。自分=後手。相手の金が 4九→4八→4九 と動く間に2手番。"""
    SFEN = '4k4/9/9/9/9/9/9/9/4KG3 b r 1'

    def run_turns(self, name, pv2, **changes):
        judge = R2.Judge(dict(R2.PRESETS[name], **changes))
        judge.new_game()
        p1 = f'position sfen {self.SFEN} moves 4i4h'
        judge.start_search()
        judge.observe(info(-1600, '5a5b 4h4i'))
        self.assertIsNone(judge.decide('5a5b', p1))
        p2 = p1 + ' 5a5b 4h4i'
        judge.start_search()
        judge.observe(info(-1600, pv2))
        hit = judge.decide(pv2.split()[0], p2)
        return (hit[0] if hit else None), judge

    def test_throwaway(self):
        self.assertEqual(self.run_turns('中間', 'R*5h 5i5h 5b5c')[0], 'S')
        self.assertEqual(self.run_turns('中間', 'R*5h 5i5h 5b5c', NoThrowaway=0)[0], 'K')

    def test_check_without_capture(self):
        self.assertEqual(self.run_turns('中間', 'R*5h 5i4h 5b5c')[0], 'K')
        self.assertIsNone(self.run_turns('中間', 'R*5h 5i4h 5b5c', NoCheck=0)[0])
        self.assertIsNone(self.run_turns('じっくり', 'R*5h 5i4h 5b5c')[0])     # CleanAt 2000 より上

    def test_upperbound_line_keeps_the_pv_for_the_throwaway_check(self):
        judge = R2.Judge(R2.PRESETS['中間'])
        judge.new_game()
        p1 = f'position sfen {self.SFEN} moves 4i4h'
        judge.start_search()
        judge.observe(info(-1600, '5a5b 4h4i'))
        self.assertIsNone(judge.decide('5a5b', p1))
        judge.start_search()
        judge.observe(info(-1600, 'R*5h 5i5h 5b5c'))
        judge.observe(info('cp -1700 upperbound', 'R*5h'))
        self.assertEqual(judge.decide('R*5h', p1 + ' 5a5b 4h4i')[0], 'S')
        self.assertFalse(judge.last['short_pv'])

    def test_short_pv_is_recorded(self):
        code, judge = self.run_turns('中間', 'R*5h', NoCheck=0)
        self.assertIsNone(code)
        self.assertTrue(judge.last['clean_zone'] and judge.last['short_pv'])
        code, judge = self.run_turns('中間', 'R*5h 5i4h 5b5c', NoCheck=0)
        self.assertFalse(judge.last['short_pv'])


class PointsTests(unittest.TestCase):
    """入玉の点数負け (P)。既定は無効 (PointsValue 0)。

    自分=後手 (玉5九)、相手=先手。相手玉は後手の陣地の5一にいる (入玉)。
    相手の手 G*9e・G*8e は、自玉からも相手玉からも遠い「その他」の手。
    """
    ENTERED = '4K4/9/9/9/9/9/9/9/4k4'
    ON = dict(R2.PRESETS['中間'], PointsValue=900)

    def play(self, settings, board, hand, side='b', scores=(-1000, -1000), bests=('5i4i', '4i5i'),
             replies=('G*9e', 'G*8e')):
        """相手 → 自分 → 相手 の順に進め、自分の2回の手番の判定を返す。"""
        judge = R2.Judge(settings)
        judge.new_game()
        head = f'position sfen {board} {side} {hand} 1 moves '
        out = []
        for moves, score, best in ((replies[:1], scores[0], bests[0]),
                                   ((replies[0], bests[0], replies[1]), scores[1], bests[1])):
            cmd = head + ' '.join(moves)
            board_of(cmd)                       # 手が合法か
            judge.start_search()
            if score is not None:
                judge.observe(info(score, best))
            hit = judge.decide(best, cmd)
            out.append(hit[0] if hit else None)
        return out, judge

    def test_points(self):
        self.assertEqual(R2.points(cshogi.Board()), (27, 27))
        board = cshogi.Board()
        board.set_sfen('4K4/9/4+r4/9/9/9/4+B4/9/4k4 b RG2Pb3p 1')
        # 先手: 馬5 + 飛5 + 金1 + 歩2 = 13。後手: 竜5 + 角5 + 歩3 = 13。玉は数えない
        self.assertEqual(R2.points(board), (13, 13))

    def test_situation_reports_entering_and_points(self):
        cmd = f'position sfen {self.ENTERED} b 2G2r2b3p 1 moves G*9e'
        sit = R2.read_situation(cmd, '5i4i', ['5i4i'], R2.BASE)
        self.assertEqual((sit['opp_entered'], sit['my_points'], sit['need_points']), (True, 23, 27))
        cmd = 'position sfen 9/9/9/4K4/9/9/9/9/4k4 b 2G 1 moves G*9e'
        self.assertFalse(R2.read_situation(cmd, '5i4i', ['5i4i'], R2.BASE)['opp_entered'])

    def test_resigns_on_the_second_turn(self):
        out, judge = self.play(self.ON, self.ENTERED, '2G')
        self.assertEqual(out, [None, 'P'])
        self.assertEqual(judge.last['points'], (0, 27))
        self.assertTrue(judge.last['entered'] and judge.last['short_twice'])

    def test_off_by_default(self):
        for name in R2.PRESETS:
            self.assertEqual(R2.PRESETS[name]['PointsValue'], 0, name)
            self.assertEqual(self.play(R2.PRESETS[name], self.ENTERED, '2G')[0], [None, None], name)

    def test_needs_the_value_twice(self):
        self.assertEqual(self.play(self.ON, self.ENTERED, '2G', scores=(-800, -1000))[0], [None, None])
        self.assertEqual(self.play(self.ON, self.ENTERED, '2G', scores=(-1000, -800))[0], [None, None])
        self.assertEqual(self.play(self.ON, self.ENTERED, '2G', scores=(None, -1000))[0], [None, None])
        self.assertEqual(self.play(self.ON, self.ENTERED, '2G', scores=(-900, -900))[0], [None, 'P'])

    def test_needs_the_king_in_my_camp(self):
        # 相手玉が四段目: まだ入玉していない
        self.assertEqual(self.play(self.ON, '9/9/9/4K4/9/9/9/9/4k4', '2G')[0], [None, None])
        # 三段目なら入玉
        self.assertEqual(self.play(self.ON, '9/9/4K4/9/9/9/9/9/4k4', '2G')[0], [None, 'P'])

    def test_needs_the_board_condition_twice(self):
        # 1回目の手番では相手玉は四段目。2回目の手番の直前に三段目へ入った: まだ投げない
        out, judge = self.play(self.ON, '9/9/9/4K4/9/9/9/9/4k4', '2G', replies=('G*9e', '5d5c'))
        self.assertEqual(out, [None, None])
        self.assertEqual((judge.last['entered'], judge.last['short_twice']), (True, False))
        # 1回目は入っていて、2回目の直前に四段目へ出た
        out, judge = self.play(self.ON, '9/9/4K4/9/9/9/9/9/4k4', '2G', replies=('G*9e', '5c5d'))
        self.assertEqual(out, [None, None])
        # 点数: 1回目は 24点 (足りないのは3点)。相手に歩を取られて 23点になった直後: まだ投げない
        board = '4K4/9/9/9/8p/9/8L/9/4k4'
        out, _judge = self.play(self.ON, board, '2G2r2b3p', bests=('5i4i', '4i5i'), replies=('G*9e', '1g1e'))
        self.assertEqual(out, [None, None])
        # 評価値の無い手番 (定跡手など) をはさむと、盤面の条件も数え直す
        judge = R2.Judge(self.ON)
        judge.new_game()
        head = f'position sfen {self.ENTERED} b 3G 1 moves '
        seen = []
        for moves, score, best in (('G*9e', -1000, '5i4i'), ('G*9e 5i4i G*8e', None, '4i5i'),
                                   ('G*9e 5i4i G*8e 4i5i G*7e', -1000, '5i4i')):
            judge.start_search()
            if score is not None:
                judge.observe(info(score, best))
            seen.append(judge.decide(best, head + moves))
        self.assertEqual(seen, [None, None, None])

    def test_points_must_be_short_by_the_margin(self):
        # 後手は 27点が要る。PointsShort 4 なら 23点以下で投了、24点なら指す
        self.assertEqual(self.play(self.ON, self.ENTERED, '2G2r2b3p')[0], [None, 'P'])
        self.assertEqual(self.play(self.ON, self.ENTERED, '2G2r2b4p')[0], [None, None])
        wide = dict(self.ON, PointsShort=2)
        self.assertEqual(self.play(wide, self.ENTERED, '2G2r2b5p')[0], [None, 'P'])
        self.assertEqual(self.play(wide, self.ENTERED, '2G2r2b6p')[0], [None, None])

    def test_sente_needs_28(self):
        # 自分=先手 (玉5一)、相手=後手 (玉5九＝先手の陣地)。先手は 28点が要るので 24点以下で投了
        for hand, expect in (('2R2B4P2g', 'P'), ('2R2B5P2g', None)):
            out, _judge = self.play(self.ON, self.ENTERED, hand, side='w', bests=('5a4a', '4a5a'))
            self.assertEqual(out, [None, expect], hand)

    def test_recapture_is_played_first(self):
        # 相手が 6g5h で歩を取った直後。取り返す手 (5i5h) が最善なら指す。ほかの手が最善なら投了
        board = '4K4/9/8p/9/9/9/3S5/4p4/4k4'
        replies = ('G*9e', '6g5h')
        self.assertEqual(self.play(self.ON, board, 'G', bests=('1c1d', '5i5h'), replies=replies)[0], [None, None])
        self.assertEqual(self.play(self.ON, board, 'G', bests=('1c1d', '1d1e'), replies=replies)[0], [None, 'P'])

    def test_scale_applies_to_the_value(self):
        self.assertEqual(R2.scaled(dict(R2.BASE, PointsValue=1000), 0.8)['PointsValue'], 800)
        self.assertEqual(R2.scaled(R2.PRESETS['中間'], 1.2)['PointsValue'], 0)

    def test_real_game(self):
        # 12-29 の実戦 (後手、相入玉で 14点)。自分の評価値は 254手目 -1516、256手目 -1341、258手目 -1344 で、
        # 圏内 (-1900) に入らない。盤面の条件がそろうのは 256手目からなので、P は 258手目に出る
        case = next(c for c in load_cases() if c['what'].startswith('入玉の点数負け'))
        second = f"{case['position']} {case['bestmove']} 8c7b"
        for settings, expect in ((R2.scaled(R2.PRESETS['中間'], 0.95), None),
                                 (dict(R2.scaled(R2.PRESETS['中間'], 0.95), PointsValue=900), 'P')):
            judge = R2.Judge(settings)
            judge.new_game()
            judge.history[R2.ply_of(case['position']) - 2] = case['history'][-1]
            judge.start_search()
            judge.observe(case['info'])
            self.assertIsNone(judge.decide(case['bestmove'], case['position']))
            self.assertEqual((judge.last['points'], judge.last['short_twice']), ((14, 27), False))
            judge.start_search()
            judge.observe(info(-1344, 'G*4a'))
            hit = judge.decide('G*4a', second)
            self.assertEqual(hit[0] if hit else None, expect)
            self.assertEqual((judge.last['points'], judge.last['short_twice']), ((14, 27), True))
        self.assertEqual(hit[1], '入玉の点数負け (自分 14点、宣言に 27点)')

    def test_settings_file_and_log(self):
        s = parse_settings('Enabled 1\nScheme 2\n')
        self.assertEqual((s['PointsValue'], s['PointsShort']), (0, 4))
        s = parse_settings('Enabled 1\nScheme 2\nScale 1.2\nPointsValue 900\nPointsShort 5\n')
        self.assertEqual((s['PointsValue'], s['PointsShort']), (900, 5))     # 書いた値に Scale は掛けない
        with self.assertRaises(ValueError):
            parse_settings('Scheme 1\nPointsValue 900\n')
        with self.assertRaises(ValueError):
            parse_settings('Scheme 2\nPointsValue -1\n')
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / 'resign.txt'
        for text, shown in (('Enabled 1\nScheme 2\n', False),
                            ('Enabled 1\nScheme 2\nPointsValue 900\nPointsShort 5\n', True)):
            logs = []
            judge = ResignJudge(logs.append)
            path.write_text(text, encoding='utf-8')
            judge.load(str(path))
            self.assertEqual(any('入玉の点数 -900 (不足 5点以上)' in l for l in logs), shown, text)
            self.assertTrue(any('比較=1' in l for l in logs))

    def test_through_the_window(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / 'resign.txt'
        path.write_text('Enabled 1\nScheme 2\nCompare 0\nPointsValue 900\n', encoding='utf-8')
        logs = []
        judge = ResignJudge(logs.append)
        judge.load(str(path))
        head = f'position sfen {self.ENTERED} b 2G 1 moves '
        out = []
        for moves, best in (('G*9e', '5i4i'), ('G*9e 5i4i G*8e', '4i5i')):
            cmd = head + moves
            judge.start_search(True, False)
            judge.observe(info(-1000, best))
            out.append(judge.decide(f'bestmove {best}', cmd, board_of(cmd)))
        self.assertIsNone(out[0])
        self.assertIn('P 入玉の点数負け (自分 0点、宣言に 27点) (評価値 -1000, 前の手番 -1000', out[1])
        self.assertIn('設定「中間」', out[1])


class PawnThrowawayTests(unittest.TestCase):
    """圏内の歩の捨て駒 (NoPawnThrowaway)。既定は無効。

    自分=後手 (玉5一、9三に歩、持ち駒は歩)。相手=先手 (玉5九、金5八、持ち駒に金)。
    1回目の手番: 相手 G*9e のあと、P*5g と金の頭に歩を打つ (5h5g とただで取られる)。
    2回目の手番: 歩を取られた直後 (相手の手は駒取り)。ここでまた歩を捨てる手が最善。
    """
    HEAD = 'position sfen 4k4/9/p8/9/9/9/9/4G4/4K4 b G3p 1 moves '
    ON = dict(R2.PRESETS['中間'], NoPawnThrowaway=1)

    def play(self, settings, best2='P*5f', pv2='P*5f 5g5f 5a4a', scores=(-3000, -3000)):
        judge = R2.Judge(settings)
        judge.new_game()
        out = []
        for moves, score, best, pv in (('G*9e', scores[0], 'P*5g', 'P*5g 5h5g 5a4a'),
                                       ('G*9e P*5g 5h5g', scores[1], best2, pv2)):
            board_of(self.HEAD + moves)
            judge.start_search()
            judge.observe(info(score, pv))
            out.append(judge.decide(best, self.HEAD + moves))
        return out, judge

    def test_situation(self):
        cmd = self.HEAD + 'G*9e P*5g 5h5g'
        sit = R2.read_situation(cmd, 'P*5f', 'P*5f 5g5f 5a4a'.split(), R2.BASE)
        self.assertEqual((sit['kind'], sit['best_pawn_throwaway'], sit['best_throwaway'], sit['short_pv']),
                         ('cap', True, False, False))
        # 歩を突く手も同じ。取り返す読み筋・3手に足りない読み筋は捨て駒に数えない
        self.assertTrue(R2.read_situation(cmd, '9c9d', '9c9d 9e9d 5a4a'.split(), R2.BASE)['best_pawn_throwaway'])
        for pv in ('P*5f 5g5f 4e5f', 'P*5f 5g5f', 'P*5f 5g4g 5a4a', '5a4a 9e9d P*5f'):
            sit = R2.read_situation(cmd, 'P*5f', pv.split(), R2.BASE)
            self.assertEqual((sit['best_pawn_throwaway'], sit['short_pv']), (False, False), pv)

    def test_resigns_before_the_second_pawn(self):
        out, judge = self.play(self.ON)
        self.assertEqual(out, [None, ('S', '歩の捨て駒の前に投了')])
        self.assertEqual((judge.last['kind'], judge.last['zone']), ('cap', True))
        out, _judge = self.play(self.ON, best2='9c9d', pv2='9c9d 9e9d 5a4a')
        self.assertEqual(out[1], ('S', '歩の捨て駒の前に投了'))

    def test_off_by_default(self):
        for name in R2.PRESETS:
            self.assertEqual(R2.PRESETS[name]['NoPawnThrowaway'], 0, name)
        out, judge = self.play(R2.PRESETS['中間'])
        self.assertEqual(out, [None, None])
        self.assertEqual(judge.last['stay'], 'cap')        # 駒を取られた直後なので指す

    def test_only_inside_the_zone(self):
        # 汚れ止めの線 (-1500) より下でも、圏内 (-2000) に入るまでは歩の手筋として指す
        self.assertEqual(self.play(self.ON, scores=(-1700, -1700))[0], [None, None])
        self.assertEqual(self.play(self.ON, scores=(-1700, -3000))[0], [None, None])
        self.assertEqual(self.play(self.ON, scores=(-2000, -2000))[0][1][0], 'S')

    def test_not_a_throwaway(self):
        for pv in ('P*5f 5g5f 4e5f',     # 取り返す
                   'P*5f 5g5f',          # 読み筋が足りない
                   'P*5f 5g4g 5a4a'):    # 取られない
            self.assertEqual(self.play(self.ON, pv2=pv)[0], [None, None], pv)
        # 歩でない手は、これまでどおり
        self.assertEqual(self.play(self.ON, best2='5a4a', pv2='5a4a 9e9d 4a3a')[0], [None, None])

    def test_real_game(self):
        # 01-02 の実戦 (後手、238手目)。236手目 -2665・238手目 -3074 で圏内 (-2400)。
        # 相手が銀を取った直後で、最善手は P*6a (9a6a とただで取られる)。読み筋は実際の進行で代用
        case = next(c for c in load_cases() if c['what'].startswith('圏内の歩の捨て駒'))
        base = dict(R2.scaled(R2.PRESETS['中間'], 1.2), MaxLostTurns=8)
        for settings, expect in ((base, None), (dict(base, NoPawnThrowaway=1), ('S', '歩の捨て駒の前に投了'))):
            judge = R2.Judge(settings)
            judge.new_game()
            judge.history[R2.ply_of(case['position']) - 2] = case['history'][-1]
            judge.start_search()
            judge.observe(case['info'])
            self.assertEqual(judge.decide(case['bestmove'], case['position']), expect)
            self.assertEqual((judge.last['kind'], judge.last['zone']), ('cap', True))

    def test_settings_file_and_log(self):
        self.assertEqual(parse_settings('Enabled 1\nScheme 2\n')['NoPawnThrowaway'], 0)
        self.assertEqual(parse_settings('Enabled 1\nScheme 2\nNoPawnThrowaway 1\n')['NoPawnThrowaway'], 1)
        with self.assertRaises(ValueError):
            parse_settings('Scheme 1\nNoPawnThrowaway 1\n')
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / 'resign.txt'
        for text, shown in (('Enabled 1\nScheme 2\n', False), ('Enabled 1\nScheme 2\nNoPawnThrowaway 1\n', True)):
            logs = []
            judge = ResignJudge(logs.append)
            path.write_text(text, encoding='utf-8')
            judge.load(str(path))
            self.assertEqual(any('(捨て駒=1 王手=1 圏内の歩=1)' in l for l in logs), shown, text)
            self.assertEqual(any('(捨て駒=1 王手=1)' in l for l in logs), not shown, text)

    def test_through_the_window(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / 'resign.txt'
        path.write_text('Enabled 1\nScheme 2\nCompare 0\nNoPawnThrowaway 1\n', encoding='utf-8')
        judge = ResignJudge([].append)
        judge.load(str(path))
        out = []
        for moves, best, pv in (('G*9e', 'P*5g', 'P*5g 5h5g 5a4a'), ('G*9e P*5g 5h5g', 'P*5f', 'P*5f 5g5f 5a4a')):
            cmd = self.HEAD + moves
            judge.start_search(True, False)
            judge.observe(info(-3000, pv))
            out.append(judge.decide(f'bestmove {best}', cmd, board_of(cmd)))
        self.assertIsNone(out[0])
        self.assertIn('S 歩の捨て駒の前に投了 (評価値 -3000, 前の手番 -3000 / 相手 5h5g (駒取り) / 最善 P*5f)', out[1])


class SettingsTests(unittest.TestCase):
    def test_scheme_1_is_unchanged(self):
        self.assertEqual(parse_settings(''), KEYS)
        self.assertEqual(KEYS['Scheme'], 1)
        self.assertEqual(parse_settings('Scheme 1\nPermit 1500\n')['Permit'], 1500)

    def test_scheme_2_defaults(self):
        s = parse_settings('Enabled 1\nScheme 2\n')
        self.assertEqual((s['Enabled'], s['Scheme'], s['Preset'], s['Scale'], s['Compare']), (1, 2, '中間', 1.0, 1))
        for key, value in R2.PRESETS['中間'].items():
            self.assertEqual(s[key], value, key)

    def test_preset_and_scale(self):
        s = parse_settings('Scheme 2\nPreset standard\nScale 0.8\n')
        self.assertEqual((s['Preset'], s['Permit'], s['EarlyUke'], s['Force'], s['CleanAt']),
                         ('標準', 1600, 1200, 3200, 1200))
        self.assertEqual(parse_settings('Scheme 2\nPreset じっくり\n')['Force'], 8000)
        self.assertEqual(parse_settings('Scheme 2\nPreset SLOW\n')['Preset'], 'じっくり')

    def test_written_values_override_and_are_not_scaled(self):
        s = parse_settings('Scheme 2\nScale 0.5\nEarlyUke 1300\nNoCheck 0\nCompare 0\n')
        self.assertEqual((s['Permit'], s['EarlyUke'], s['NoCheck'], s['Compare']), (1000, 1300, 0, 0))

    def test_bad_lines(self):
        for text in ('Scheme 3', 'Scheme 2\nPreset nazo', 'Scheme 2\nScale 0', 'Scheme 2\nScale big',
                     'Scheme 2\nQuietDrop 1',          # Scheme 1 だけの名前
                     'Scheme 2\nHoldOnExchange 1',
                     'Preset middle',                  # Scheme 2 だけの名前
                     'Scheme 1\nEarlyUke 1500', 'Scale 0.8',
                     'Scheme 2\nPermit 0', 'Scheme 2\nPermit 5000', 'Scheme 2\nCleanAt -1',
                     'Scheme 2\nCampRanks 0', 'Scheme 2\nNear 9', 'Scheme 2\nMaxLostTurns x'):
            with self.assertRaises(ValueError, msg=text):
                parse_settings(text)


class WindowTests(unittest.TestCase):
    """resign.py の窓口 (ResignJudge) を Scheme 2 で使う。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'resign.txt'
        self.logs = []
        self.judge = ResignJudge(self.logs.append)

    def load(self, text='Enabled 1\nScheme 2\n'):
        self.path.write_text(text, encoding='utf-8')
        self.judge.load(str(self.path))

    def turn(self, ply, score, best=None, pv=None, game=True, ponder=False, hit=False):
        best = best or MY_MOVES[ply]
        cmd = pos(ply)
        self.judge.start_search(game, ponder)
        if score is not None:
            self.judge.observe(info(score, pv or best))
        if hit:
            self.judge.ponderhit()
        return self.judge.decide(f'bestmove {best}', cmd, board_of(cmd))

    def test_load_logs_the_values(self):
        self.load('Enabled 1\nScheme 2\nPreset slow\nScale 0.8\n')
        self.assertTrue(any('Scheme 2' in l and '「じっくり」×0.8' in l and '圏内 -2400' in l for l in self.logs))

    def test_resigns_on_the_second_turn(self):
        self.load()
        self.assertIsNone(self.turn(3, -9000))
        reason = self.turn(5, -9000)
        self.assertIn('F 大差', reason)
        self.assertIn('評価値 -9000, 前の手番 -9000', reason)
        self.assertIn('相手 2f2e (その他)', reason)
        self.assertIn('設定「中間」', reason)

    def test_mate_and_inferior_value_are_reported_differently(self):
        self.load()
        self.assertIn('M 詰みを読んだ', self.turn(3, 'mate -7'))
        self.load()
        reason = self.turn(3, -35281)
        self.assertIn('I 劣等局面の値', reason)
        self.assertNotIn('詰み', reason)

    def test_off_by_default_and_when_disabled(self):
        self.assertIsNone(self.turn(3, 'mate -7'))
        self.load('Enabled 0\nScheme 2\n')
        self.assertIsNone(self.turn(3, 'mate -7'))

    def test_log_only(self):
        self.load('Enabled 1\nScheme 2\nLogOnly 1\n')
        self.assertIsNone(self.turn(3, -9000))
        self.assertIsNone(self.turn(5, -9000))
        self.assertTrue(any('記録のみ・投了していた' in l and 'F 大差' in l for l in self.logs))

    def test_compare_logs_other_presets_once(self):
        self.load('Enabled 1\nScheme 2\nPreset slow\n')
        self.assertIsNone(self.turn(3, -2500))
        self.assertIsNone(self.turn(5, -2500))      # じっくりは続行。標準・中間ならその他の静かな手で投了
        self.assertIsNone(self.turn(7, -2500))
        refs = [l for l in self.logs if '参考' in l]
        self.assertEqual(len(refs), 2)
        self.assertTrue(any('「標準」ならここで投了: D 静かな手' in l for l in refs))
        self.assertTrue(any('「中間」ならここで投了: D 静かな手' in l for l in refs))
        self.logs.clear()
        self.load('Enabled 1\nScheme 2\nPreset slow\nCompare 0\n')
        self.turn(3, -2500)
        self.turn(5, -2500)
        self.assertFalse([l for l in self.logs if '参考' in l])

    def test_logs_why_it_plays_on_in_the_zone(self):
        self.load('Enabled 1\nScheme 2\nPreset slow\nCompare 0\n')
        self.turn(3, -3500)
        self.assertIsNone(self.turn(5, -3500))
        self.assertTrue(any('続行 (圏内)' in l and 'Quiet' in l for l in self.logs))

    def test_usinewgame_clears_the_history(self):
        self.load()
        self.assertIsNone(self.turn(3, -9000))
        self.judge.load(str(self.path))             # usinewgame (設定は同じ)
        self.assertIsNone(self.turn(5, -9000))
        self.assertIn('F 大差', self.turn(7, -9000))

    def test_analysis_and_ponder_are_untouched(self):
        self.load()
        self.assertIsNone(self.turn(3, -9000))
        self.assertIsNone(self.turn(5, -9000, game=False))           # 検討
        self.assertIsNone(self.turn(5, -9000, ponder=True))          # 外れた先読みの bestmove
        self.assertIn('F 大差', self.turn(5, -9000, ponder=True, hit=True))

    def test_bound_lines_through_the_window(self):
        self.load()
        self.assertIsNone(self.turn(3, -9000))
        cmd = pos(5)
        self.judge.start_search(True, False)
        self.judge.observe(info(-9000, MY_MOVES[5]))
        self.judge.observe(info('cp -8800 lowerbound', MY_MOVES[5]))
        self.assertIsNone(self.judge.decide(f'bestmove {MY_MOVES[5]}', cmd, board_of(cmd)))
        self.assertTrue(any('続行 (圏内)' in l and 'lowerbound' in l and '-8800 以上' in l for l in self.logs))
        cmd = pos(7)
        self.judge.start_search(True, False)
        self.judge.observe(info(-9000, MY_MOVES[7]))
        self.judge.observe(info('cp -9500 upperbound', MY_MOVES[7]))
        reason = self.judge.decide(f'bestmove {MY_MOVES[7]}', cmd, board_of(cmd))
        self.assertIn('F 大差', reason)
        self.assertIn('評価値 -9500 以下, 前の手番 -8800', reason)

    def test_turn_without_info_is_no_decision(self):
        self.load()
        self.assertIsNone(self.turn(3, -9000))
        self.assertIsNone(self.turn(5, None))
        self.assertIsNone(self.turn(7, -9000))

    def test_engine_resign_and_win_pass_through(self):
        self.load()
        self.turn(3, -9000)
        self.assertIsNone(self.turn(5, -9000, best='resign'))
        self.assertIsNone(self.turn(5, 9000, best='win'))

    def test_short_pv_is_logged(self):
        self.load('Enabled 1\nScheme 2\nNoCheck 0\n')
        sfen = '4k4/9/9/9/9/9/9/9/4KG3 b r 1'
        p1 = f'position sfen {sfen} moves 4i4h'
        p2 = p1 + ' 5a5b 4h4i'
        for cmd, best, pv in ((p1, '5a5b', '5a5b 4h4i'), (p2, 'R*5h', 'R*5h')):
            self.judge.start_search(True, False)
            self.judge.observe(info(-1600, pv))
            self.assertIsNone(self.judge.decide(f'bestmove {best}', cmd, board_of(cmd)))
        self.assertTrue(any('読み筋が足りず' in l and '1回目' in l for l in self.logs))

    def test_broken_file_keeps_previous(self):
        self.load()
        self.load('Enabled 1\nScheme 2\nQuietDrop 1\n')
        self.assertEqual(self.judge.settings['Scheme'], 2)
        self.assertTrue(any('前の内容のまま' in l for l in self.logs))

    def test_switching_back_to_scheme_1(self):
        self.load()
        self.load('Enabled 1\n')
        self.assertEqual(self.judge.scheme, 1)
        self.assertIsNone(self.turn(3, -9000))      # Scheme 1 の Force は 9999


class WrapperTests(unittest.TestCase):
    """ラッパー経由: 2回続けて大差なら bestmove が投了に差し替わる。"""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.w = make_wrapper(self.temp.name, StubEngine())
        path = Path(self.temp.name) / 'resign.txt'
        path.write_text('Enabled 1\nScheme 2\n', encoding='utf-8')
        self.w.resign.load(str(path))

    def play(self, ply, score, go='go btime 60000 wtime 60000 byoyomi 1000'):
        w = self.w
        w.gui_lines.clear()
        cmd = pos(ply)
        w._handle_gui_command('position', cmd.split(), cmd)
        w._handle_gui_command('go', go.split(), go)
        w._handle_engine_line(info(score, MY_MOVES[ply]))
        w._handle_engine_line(f'bestmove {MY_MOVES[ply]}')
        return [line for line in w.gui_lines if line.startswith('bestmove')]

    def test_two_lost_turns_in_a_row(self):
        self.assertEqual(self.play(3, -9000), ['bestmove 8c8d'])
        self.assertEqual(self.play(5, -9000), ['bestmove resign'])

    def test_recovery_between_turns(self):
        self.assertEqual(self.play(3, -9000), ['bestmove 8c8d'])
        self.assertEqual(self.play(5, -500), ['bestmove 8d8e'])
        self.assertEqual(self.play(7, -9000), ['bestmove 4a3b'])

    def test_analysis_is_untouched(self):
        self.assertEqual(self.play(3, -9000), ['bestmove 8c8d'])
        self.assertEqual(self.play(5, -9000, go='go infinite'), ['bestmove 8d8e'])


if __name__ == '__main__':
    unittest.main()
