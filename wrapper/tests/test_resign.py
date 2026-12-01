"""投了タイミング (ResignFile): 許可・強制・取り合い中の続行・相手の手を見る各条件。"""
import sys
import tempfile
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
import cshogi
import config as config_mod
from resign import KEYS, ResignJudge, parse_settings
from test_units import make_wrapper, StubEngine

# 自分=先手 (玉5九)、相手=後手 (玉5一)。相手の陣地は一〜三段目。
EMPTY_W = '4k4/9/9/9/9/9/9/9/4K4 w {hand} 1'


def board_of(position: str):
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


class JudgeCase(unittest.TestCase):
    def setUp(self):
        self.logs = []
        self.judge = ResignJudge(self.logs.append)
        self.set()

    def set(self, **changes):
        self.judge.settings = {**KEYS, 'Enabled': 1, **changes}

    def decide(self, position, score=-1200, bestmove='5i5h', game=True, ponder=False):
        """position は 'sfen ... moves ...'。評価値を見せてから bestmove を判定する。"""
        cmd = 'position ' + position
        self.judge.start_search(game, ponder)
        if isinstance(score, int):
            self.judge.observe(f'info depth 20 score cp {score} multipv 1 pv {bestmove}')
        elif score:
            self.judge.observe(f'info depth 20 score {score} pv {bestmove}')
        return self.judge.decide(f'bestmove {bestmove}', cmd, board_of(cmd))

    def pos(self, move, hand='2g2s2p', sfen=EMPTY_W):
        return f"sfen {sfen.format(hand=hand)} moves {move}"


class ThresholdTests(JudgeCase):
    def test_off_by_default(self):
        self.judge.settings = dict(KEYS)
        self.assertIsNone(self.decide(self.pos('G*4b'), score=-20000))

    def test_permit(self):
        self.assertIsNone(self.decide(self.pos('G*4b'), score=-999))
        self.assertIn('自陣に金', self.decide(self.pos('G*4b'), score=-1000))
        self.set(Permit=1500)
        self.assertIsNone(self.decide(self.pos('G*4b'), score=-1200))

    def test_no_trigger_no_resign(self):
        # 王手の金打ち (自陣でも最後の1枚でもない) はどの条件にも当たらない
        self.assertIsNone(self.decide(self.pos('G*5h'), score=-5000, bestmove='5i5h'))

    def test_force(self):
        self.assertIn('強制', self.decide(self.pos('G*5h'), score=-9999))
        self.assertIsNone(self.decide(self.pos('G*5h'), score=-9998))
        self.assertIn('強制', self.decide(self.pos('G*5h'), score='mate -5'))
        self.assertIsNone(self.decide(self.pos('G*4b'), score='mate 5'))

    def test_force_ignores_exchange(self):
        self.assertIn('強制', self.decide(self.pos('G*5h'), score=-9999, bestmove='5i5h'))

    def test_no_score_no_resign(self):
        self.assertIsNone(self.decide(self.pos('G*4b'), score=None))

    def test_bound_and_other_pv_are_ignored(self):
        cmd = 'position ' + self.pos('G*4b')
        self.judge.start_search(True, False)
        self.judge.observe('info depth 9 score cp -3000 upperbound pv 5i5h')
        self.judge.observe('info depth 9 score cp -3000 multipv 2 pv 5i4h')
        self.judge.observe('info string score cp -3000')
        self.assertIsNone(self.judge.decide('bestmove 5i5h', cmd, board_of(cmd)))

    def test_only_game_search_and_not_while_pondering(self):
        self.assertIsNone(self.decide(self.pos('G*4b'), game=False))
        self.assertIsNone(self.decide(self.pos('G*4b'), ponder=True))
        self.judge.ponderhit()
        cmd = 'position ' + self.pos('G*4b')
        self.assertIsNotNone(self.judge.decide('bestmove 5i5h', cmd, board_of(cmd)))

    def test_engine_resign_and_win_pass_through(self):
        self.assertIsNone(self.decide(self.pos('G*4b'), bestmove='resign'))
        self.assertIsNone(self.decide(self.pos('G*4b'), bestmove='win'))

    def test_log_only(self):
        self.set(LogOnly=1)
        self.assertIsNone(self.decide(self.pos('G*4b')))
        self.assertTrue(any('記録のみ' in line for line in self.logs))

    def test_no_moves(self):
        self.assertIsNone(self.decide('sfen 4k4/9/9/9/9/9/9/9/4K4 b - 1'))
        self.assertIn('強制', self.decide('sfen 4k4/9/9/9/9/9/9/9/4K4 b - 1', score=-9999))


class RuleTests(JudgeCase):
    def only(self, key, **more):
        off = {k: 0 for k in ('QuietDrop', 'CampGoldSilverDrop', 'CampHorse',
                              'LastHandPiece', 'RookSwing')}
        self.set(**{**off, key: 1, **more})

    def test_camp_gold_silver_drop(self):
        self.only('CampGoldSilverDrop')
        self.assertIn('自陣に金', self.decide(self.pos('G*4b')))
        self.assertIn('自陣に銀', self.decide(self.pos('S*9c')))
        self.assertIsNone(self.decide(self.pos('G*4d')))       # 四段目は陣地の外
        self.assertIsNone(self.decide(self.pos('P*4b')))       # 歩は対象外
        self.only('CampGoldSilverDrop', CampRanks=4)
        self.assertIn('自陣に金', self.decide(self.pos('G*4d')))

    def test_camp_drop_for_black_opponent(self):
        # 自分=後手。相手 (先手) の陣地は七〜九段目。
        self.only('CampGoldSilverDrop')
        sfen = '4k4/9/9/9/9/9/9/9/4K4 b GS 1'
        self.assertIn('自陣に金', self.decide(f'sfen {sfen} moves G*4h', bestmove='5a5b'))
        self.assertIsNone(self.decide(f'sfen {sfen} moves G*4f', bestmove='5a5b'))

    def test_quiet_drop(self):
        self.only('QuietDrop')
        self.assertIn('利かない金', self.decide(self.pos('G*1g')))
        self.assertIsNone(self.decide(self.pos('G*5e')))       # こちらの陣地の外
        self.assertIsNone(self.decide(self.pos('G*1f')))       # 六段目も陣地の外
        self.assertIsNone(self.decide(self.pos('G*5h')))       # 王手は利いている
        # こちらの歩 (5七) に利く金打ちは対象外、利かない銀打ち (銀は横に利かない) は対象
        sfen = '4k4/9/9/9/9/9/4P4/9/3K5 w {hand} 1'
        self.assertIsNone(self.decide(self.pos('G*4g', sfen=sfen), bestmove='6i7i'))
        self.assertIn('利かない銀', self.decide(self.pos('S*4g', sfen=sfen), bestmove='6i7i'))
        self.only('QuietDrop', CampRanks=4)
        self.assertIn('利かない金', self.decide(self.pos('G*1f')))

    def test_quiet_drop_for_black_opponent(self):
        # 自分=後手。こちらの陣地は一〜三段目。
        self.only('QuietDrop')
        sfen = '4k4/9/9/9/9/9/9/9/4K4 b GS 1'
        self.assertIn('利かない金', self.decide(f'sfen {sfen} moves G*9c', bestmove='5a5b'))
        self.assertIsNone(self.decide(f'sfen {sfen} moves G*9d', bestmove='5a5b'))

    def test_quiet_drop_sliders_stop_at_blockers(self):
        self.only('QuietDrop')
        # 1七に飛車。こちらの歩が5七。間 (3七) に相手の歩があれば利かない
        open_rank = '4k4/9/9/9/9/9/4P4/9/3K5 w {hand} 1'
        blocked = '4k4/9/9/9/9/9/4P1p2/9/3K5 w {hand} 1'
        self.assertIsNone(self.decide(self.pos('R*1g', hand='rg', sfen=open_rank), bestmove='6i7i'))
        self.assertIn('利かない飛', self.decide(self.pos('R*1g', hand='rg', sfen=blocked), bestmove='6i7i'))

    def test_quiet_drop_pawn_is_optional(self):
        self.only('QuietDrop')
        self.assertIn('利かない歩', self.decide(self.pos('P*1g')))
        self.assertIsNone(self.decide(self.pos('P*5e')))       # こちらの陣地の外
        self.assertIsNone(self.decide(self.pos('P*5h')))       # 玉に利く歩 (王手)
        self.only('QuietDrop', QuietDropPawn=0)
        self.assertIsNone(self.decide(self.pos('P*1g')))

    def test_last_hand_piece(self):
        self.only('LastHandPiece')
        self.assertIn('最後の持ち駒', self.decide(self.pos('G*5h', hand='g'), bestmove='5i4i'))
        self.assertIsNone(self.decide(self.pos('G*5h', hand='2g'), bestmove='5i4i'))
        self.assertIsNone(self.decide(self.pos('G*5h', hand='gp'), bestmove='5i4i'))
        # 打たれた金を取り返す手が最善なら、取り合いの途中として続行
        self.assertIsNone(self.decide(self.pos('G*5h', hand='g'), bestmove='5i5h'))

    def test_camp_horse(self):
        self.only('CampHorse')
        far_bishop = '4k4/9/9/9/9/9/9/7b1/4K4 w - 1'      # 相手の角が2八
        self.assertIn('馬を入れた', self.decide(f'sfen {far_bishop} moves 2h7c+'))
        self.assertIsNone(self.decide(f'sfen {far_bishop} moves 2h5e+'))   # 陣地の外で成った
        horse_mid = '4k4/9/9/9/4+b4/9/9/9/3K5 w - 1'      # 相手の馬が5五
        self.assertIn('馬を入れた', self.decide(f'sfen {horse_mid} moves 5e7c', bestmove='6i6h'))
        horse_home = '4k4/9/2+b6/9/9/9/9/9/4K4 w - 1'     # もとから陣地にいる馬
        self.assertIsNone(self.decide(f'sfen {horse_home} moves 7c8b'))
        bishop_mid = '4k4/9/9/9/4b4/9/9/9/3K5 w - 1'      # 成っていない角
        self.assertIsNone(self.decide(f'sfen {bishop_mid} moves 5e7c', bestmove='6i6h'))

    def test_rook_swing(self):
        self.only('RookSwing')
        rook = '7r1/4k4/9/9/9/9/9/9/4K4 w - 1'            # 相手の飛車が2一
        self.assertIn('飛車を大きく振った', self.decide(f'sfen {rook} moves 2a8a'))
        self.assertIn('飛車を大きく振った', self.decide(f'sfen {rook} moves 2a6a'))
        self.assertIsNone(self.decide(f'sfen {rook} moves 2a5a'))
        self.assertIsNone(self.decide(f'sfen {rook} moves 2a4a'))
        left = '1r7/4k4/9/9/9/9/9/9/4K4 w - 1'            # 8一から
        self.assertIn('飛車を大きく振った', self.decide(f'sfen {left} moves 8a3a'))
        second = '9/4k2r1/9/9/9/9/9/9/4K4 w - 1'          # 二段目の飛車は対象外
        self.assertIsNone(self.decide(f'sfen {second} moves 2b1b'))
        dragon = '7+r1/4k4/9/9/9/9/9/9/4K4 w - 1'         # 竜は対象外
        self.assertIsNone(self.decide(f'sfen {dragon} moves 2a8a'))

    def test_every_rule_can_be_switched_off(self):
        self.set(QuietDrop=0, CampGoldSilverDrop=0, CampHorse=0, LastHandPiece=0, RookSwing=0)
        self.assertIsNone(self.decide(self.pos('G*4b', hand='g')))


class ExchangeTests(JudgeCase):
    def test_hold_when_opponent_just_captured(self):
        sfen = '4k4/9/2P6/9/9/9/9/7b1/4K4 w - 1'          # 7三にこちらの歩
        self.assertIsNone(self.decide(f'sfen {sfen} moves 2h7c+'))
        self.assertTrue(any('取り合い中' in line for line in self.logs))
        self.set(HoldOnExchange=0)
        self.assertIn('馬を入れた', self.decide(f'sfen {sfen} moves 2h7c+'))

    def test_hold_when_my_best_move_captures(self):
        sfen = '4k4/9/9/9/9/9/9/9/3RK4 w {hand} 1'        # こちらの飛車が6九
        pos = self.pos('G*6b', sfen=sfen)
        self.assertIsNone(self.decide(pos, bestmove='6i6b+'))
        self.assertIn('自陣に金', self.decide(pos, bestmove='5i5h'))
        self.assertIn('自陣に金', self.decide(pos, bestmove='P*5e'))


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'resign.txt'
        self.logs = []
        self.judge = ResignJudge(self.logs.append)

    def write(self, text):
        self.path.write_text(text, encoding='utf-8')
        return str(self.path)

    def test_defaults(self):
        self.assertEqual(parse_settings(''), KEYS)
        self.assertEqual(KEYS['Enabled'], 0)
        self.assertEqual((KEYS['Permit'], KEYS['Force']), (1000, 9999))

    def test_parse(self):
        values = parse_settings('# 見出し\nEnabled 1   # 入れる\n\nPermit 1500\nRookSwing 0\n')
        self.assertEqual((values['Enabled'], values['Permit'], values['RookSwing']), (1, 1500, 0))

    def test_bad_lines(self):
        for text in ('Enabled', 'Enabled yes', 'Nazo 1', 'Permit 0',
                     'Permit 2000\nForce 1500', 'CampRanks 0', 'Enabled 1 2'):
            with self.assertRaises(ValueError, msg=text):
                parse_settings(text)

    def test_no_file_means_off(self):
        self.judge.load('')
        self.assertFalse(self.judge.enabled)

    def test_broken_file_keeps_previous(self):
        self.judge.load(self.write('Enabled 1\nPermit 1500\n'))
        self.assertTrue(self.judge.enabled)
        self.judge.load(self.write('Enabled 1\nPermit sen\n'))
        self.assertEqual(self.judge.settings['Permit'], 1500)
        self.assertTrue(any('前の内容のまま' in line for line in self.logs))
        self.judge.load(str(self.path) + '.none')
        self.assertTrue(self.judge.enabled)

    def test_config_key(self):
        path = Path(self.temp.name) / 'config.txt'
        path.write_text('ResignFile resign.txt\n', encoding='utf-8')
        cfg, warnings = config_mod.load_config(str(path))
        self.assertEqual(Path(cfg.resign_file), self.path)
        self.assertFalse([w for w in warnings if 'Resign' in w])
        path.write_text('ResignFile other.txt\n', encoding='utf-8')
        cfg, _ = config_mod.reload_book_settings(cfg)
        self.assertEqual(Path(cfg.resign_file).name, 'other.txt')
        self.assertEqual(config_mod.load_config.__module__, 'config')


class WrapperTests(unittest.TestCase):
    """ラッパー経由: エンジンの bestmove が投了に差し替わること・無効なら素通しなこと。"""

    POSITION = 'position sfen 4k4/9/9/9/9/9/9/9/4K4 w 2g 1 moves G*4b'

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.w = make_wrapper(self.temp.name, StubEngine())
        self.path = Path(self.temp.name) / 'resign.txt'

    def play(self, go='go btime 60000 wtime 60000 byoyomi 1000', score=-1500):
        w = self.w
        w.gui_lines.clear()
        w._handle_gui_command('position', self.POSITION.split(), self.POSITION)
        w._handle_gui_command('go', go.split(), go)
        w._handle_engine_line(f'info depth 20 score cp {score} multipv 1 pv 5i5h')
        w._handle_engine_line('bestmove 5i5h ponder 5a5b')
        return [line for line in w.gui_lines if line.startswith('bestmove')]

    def test_off_without_file(self):
        self.assertEqual(self.play(), ['bestmove 5i5h ponder 5a5b'])

    def test_resigns_when_enabled(self):
        self.path.write_text('Enabled 1\n', encoding='utf-8')
        self.w.resign.load(str(self.path))
        self.assertEqual(self.play(), ['bestmove resign'])
        self.assertEqual(self.play(score=-500), ['bestmove 5i5h ponder 5a5b'])

    def test_analysis_is_untouched(self):
        self.path.write_text('Enabled 1\n', encoding='utf-8')
        self.w.resign.load(str(self.path))
        self.assertEqual(self.play(go='go infinite'), ['bestmove 5i5h ponder 5a5b'])

    def test_ponder_then_hit(self):
        self.path.write_text('Enabled 1\n', encoding='utf-8')
        w = self.w
        w.resign.load(str(self.path))
        go = 'go ponder btime 60000 wtime 60000 byoyomi 1000'
        w._handle_gui_command('position', self.POSITION.split(), self.POSITION)
        w._handle_gui_command('go', go.split(), go)
        w._handle_engine_line('info depth 20 score cp -1500 multipv 1 pv 5i5h')
        w._handle_gui_command('ponderhit', ['ponderhit'], 'ponderhit')
        w._handle_engine_line('bestmove 5i5h')
        self.assertEqual([l for l in w.gui_lines if l.startswith('bestmove')], ['bestmove resign'])

    def test_ponder_miss_bestmove_is_not_replaced(self):
        self.path.write_text('Enabled 1\n', encoding='utf-8')
        w = self.w
        w.resign.load(str(self.path))
        go = 'go ponder btime 60000 wtime 60000 byoyomi 1000'
        w._handle_gui_command('position', self.POSITION.split(), self.POSITION)
        w._handle_gui_command('go', go.split(), go)
        w._handle_engine_line('info depth 20 score cp -1500 multipv 1 pv 5i5h')
        w._handle_gui_command('stop', ['stop'], 'stop')
        w._handle_engine_line('bestmove 5i5h')
        self.assertEqual([l for l in w.gui_lines if l.startswith('bestmove')], ['bestmove 5i5h'])


if __name__ == '__main__':
    unittest.main()
