"""BookDepthTie: 負の局面で、ペタショック化が depth の違いで 1 引いただけの手も同率最善にする。"""
import random
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
import cshogi
import config as config_mod
from book_repo import board_sfen_main
from flip import flipped_move, flipped_sfen_main
from selector import make_tie_breaker
from test_units import make_wrapper, write_db, StubEngine

ROOT = '7g7f'            # 後手番の局面
A, B, C, D = '3c3d', '8c8d', '1c1d', '9c9d'


def after(route):
    board = cshogi.Board()
    for token in route.split():
        board.push_usi(token)
    return board_sfen_main(board)


class DepthTieTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.w = make_wrapper(str(self.root), StubEngine())
        self.w._track_position(('position startpos moves ' + ROOT).split())
        self.assertTrue(self.w.tracking_ok)

    def book(self, rows, replies, flipped=False):
        """rows: 現局面の指し手行。replies: {手: [相手の応手行]} (指した先の局面)。"""
        blocks = {after(ROOT): rows}
        for move, lines in replies.items():
            blocks[after(f'{ROOT} {move}')] = lines
        if flipped:
            blocks = {flipped_sfen_main(key): [' '.join([flipped_move(r.split()[0])] + r.split()[1:])
                                               for r in lines]
                      for key, lines in blocks.items()}
        write_db(str(self.root / 'book' / '000_x_test.db'), blocks)
        self.w.repo.refresh(str(self.root / 'book'))

    def probe(self, on=True, tie='first', min_depth=0, bonus=0.1):
        hit, _ = self.w.repo.probe(self.w.board, min_depth, make_tie_breaker(tie),
                                   random.Random(0), depth_bonus=bonus, depth_tie=on)
        return hit

    def logged(self):
        return [l for l in Path(self.w.log_path).read_text(encoding='utf-8').splitlines()
                if 'depth差の同値' in l]

    # 最善 A は -68 (depth 40)。B は -69 だが指した先の最善応手が +68 = 本当は -68。
    # C は -69 で指した先の最善応手が +69 = 本当に 1 悪い。
    ROWS = [f'{A} none -68 40', f'{B} none -69 10', f'{C} none -69 12']
    REPLIES = {A: ['2g2f none 68 39'], B: ['2g2f none 68 9', '6i7h none 60 3'],
               C: ['2g2f none 69 11']}

    def test_off_by_default(self):
        self.assertFalse(self.w.config.book_depth_tie)
        self.book(self.ROWS, self.REPLIES)
        hit = self.probe(on=False)
        self.assertEqual((hit.usi, hit.candidates), (A, (A,)))
        self.assertEqual(self.logged(), [])

    def test_restores_only_the_true_tie(self):
        self.book(self.ROWS, self.REPLIES)
        hit = self.probe()
        self.assertEqual(hit.candidates, (A, B))
        self.assertEqual(len(self.logged()), 1)
        self.assertIn(B, self.logged()[0])
        self.assertNotIn(C, self.logged()[0])

    def test_tie_breaker_decides_and_raw_value_is_kept(self):
        # deep: 相手の2番手が悪い側。A は応手1本、B は2本 → 本数の少ない A。
        self.book(self.ROWS, self.REPLIES)
        self.assertEqual(self.probe(tie='deep2').usi, A)
        # B の応手を1本にし、A に2番手を足すと B が選ばれる。値は定跡のまま -69。
        replies = dict(self.REPLIES)
        replies[A] = ['2g2f none 68 39', '6i7h none 67 3']
        replies[B] = ['2g2f none 68 9']
        self.book(self.ROWS, replies)
        hit = self.probe(tie='deep2')
        self.assertEqual((hit.usi, hit.value, hit.depth), (B, -69, 10))

    def test_leaf_move_is_not_restored(self):
        replies = dict(self.REPLIES)
        del replies[B]                       # 指した先が定跡に無い
        self.book(self.ROWS, replies)
        self.assertEqual(self.probe().candidates, (A,))

    def test_same_depth_is_not_restored(self):
        # depth が最善手と同じなのに 1 引かれている手 (循環を避けた局面) は戻さない
        rows = [f'{A} none -68 40', f'{B} none -69 40']
        self.book(rows, {A: ['2g2f none 68 39'], B: ['2g2f none 68 39']})
        self.assertEqual(self.probe().candidates, (A,))

    def test_only_when_best_value_is_negative(self):
        for top in (0, 30):
            rows = [f'{A} none {top} 5', f'{B} none {top - 1} 20']
            self.book(rows, {A: [f'2g2f none {-top} 4'], B: [f'2g2f none {-top} 19']})
            self.assertEqual(self.probe().candidates, (A,), top)

    def test_before_depth_gate(self):
        # 戻した手にも depth の足切りがかかる。最善が足切りで落ちても、戻した手は残る。
        rows = [f'{A} none -68 0', f'{B} none -69 10']
        self.book(rows, {B: ['2g2f none 68 9']})
        self.assertIsNone(self.probe(on=False, min_depth=1, bonus=0))
        self.assertEqual(self.probe(min_depth=1, bonus=0).candidates, (B,))

    def test_base_chosen_by_depth_bonus(self):
        # depth の加点で D (-70, depth 60) が選ばれるとき、同じ本当の値の手だけを足す。
        rows = [f'{A} none -68 2', f'{B} none -69 1', f'{D} none -70 60', f'{C} none -70 20']
        self.book(rows, {A: ['2g2f none 68 1'], B: ['2g2f none 68 1'],
                         D: ['2g2f none 70 59'], C: ['2g2f none 70 19']})
        self.assertEqual(self.probe(on=False).candidates, (D,))
        self.assertEqual(self.probe().candidates, (D, C))

    def test_flipped_record(self):
        self.book(self.ROWS, self.REPLIES, flipped=True)
        hit = self.probe()
        self.assertTrue(hit.flipped)
        self.assertEqual(hit.candidates, (A, B))

    def test_wrapper_passes_the_setting(self):
        self.book(self.ROWS, self.REPLIES)
        self.w.tie_breaker = make_tie_breaker('first')
        self.assertEqual(self.w._book_decision()[1], A)
        self.assertEqual(self.logged(), [])
        self.w.config = replace(self.w.config, book_depth_tie=True)
        self.w._book_decision()
        self.assertEqual(len(self.logged()), 1)


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'config.txt'

    def load(self, text):
        self.path.write_text(text, encoding='utf-8')
        return config_mod.load_config(str(self.path))[0]

    def test_default_and_values(self):
        self.assertFalse(self.load('').book_depth_tie)
        self.assertTrue(self.load('BookDepthTie 1\n').book_depth_tie)
        self.assertFalse(self.load('BookDepthTie 0\n').book_depth_tie)
        with self.assertRaises(config_mod.ConfigError):
            self.load('BookDepthTie yes\n')

    def test_reload(self):
        cfg = self.load('BookDepthTie 0\n')
        self.path.write_text('BookDepthTie 1\n', encoding='utf-8')
        cfg, warnings = config_mod.reload_book_settings(cfg)
        self.assertTrue(cfg.book_depth_tie)
        self.path.write_text('BookDepthTie maybe\n', encoding='utf-8')
        cfg, warnings = config_mod.reload_book_settings(cfg)
        self.assertTrue(cfg.book_depth_tie)
        self.assertTrue(any('BookDepthTie' in w for w in warnings))


if __name__ == '__main__':
    unittest.main()
