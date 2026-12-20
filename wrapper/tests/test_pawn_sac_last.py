"""BookPawnSacLast: 歩の突き捨ては同率最善の中の最終手段にする。"""
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
import cshogi
import config as config_mod
from book_repo import board_sfen_main, pawn_sacrifice_pushes
from flip import flipped_move, flipped_sfen_main
from selector import make_tie_breaker
from test_units import make_wrapper, write_db, StubEngine

BLACK = '2g2f 3c3d 2f2e 4c4d'             # 先手番。▲2四歩だけが突き捨て
WHITE = '7g7f 8c8d 6g6f 8d8e 7i6h'        # 後手番。△8六歩だけが突き捨て


def board_after(route):
    board = cshogi.Board()
    for token in route.split():
        board.push_usi(token)
    return board


def board_from(sfen):
    board = cshogi.Board()
    board.set_sfen(sfen)
    return board


class HelperTests(unittest.TestCase):
    def test_startpos_has_none(self):
        self.assertEqual(pawn_sacrifice_pushes(cshogi.Board()), frozenset())
        self.assertEqual(pawn_sacrifice_pushes(board_after('7g7f')), frozenset())

    def test_both_sides(self):
        self.assertEqual(pawn_sacrifice_pushes(board_after(BLACK)), {'2e2d'})
        self.assertEqual(pawn_sacrifice_pushes(board_after(WHITE)), {'8e8f'})

    def test_several(self):
        # 相手の歩にぶつける手 (▲8六歩・△2四歩) も、定義どおり対象
        board = board_after('2g2f 8c8d 2f2e 8d8e 1g1f 1c1d 1f1e')   # 後手番
        self.assertEqual(pawn_sacrifice_pushes(board), {'8e8f', '2c2d'})
        board = board_after('2g2f 8c8d 2f2e 8d8e 1g1f 1c1d')        # 先手番
        self.assertEqual(pawn_sacrifice_pushes(board), {'2e2d', '1f1e', '8g8f'})

    def test_capture_drop_and_blocked_are_not_included(self):
        # ▲1五歩に△同歩と取る手 (1四の歩が1五の駒を取る) は突き捨てではない
        board = board_after('2g2f 8c8d 1g1f 1c1d 1f1e')
        self.assertNotIn('1d1e', pawn_sacrifice_pushes(board))
        # 進んだ先のもう1つ前が相手の歩以外 (銀) なら対象外
        board = board_from('lnsgkgsnl/1r5b1/pppppp1pp/6s2/9/6P2/PPPPPP1PP/1B5R1/LNSGKGSNL b - 1')
        self.assertEqual(pawn_sacrifice_pushes(board), frozenset())
        # 進む先が塞がっている
        board = board_from('lnsgkgsnl/1r5b1/pppppp1pp/9/6p2/6P2/PPPPPP1PP/1B5R1/LNSGKGSNL b - 1')
        self.assertEqual(pawn_sacrifice_pushes(board), frozenset())

    def test_edge_ranks(self):
        # 2段目の歩 (先手) は「もう1つ前」が盤の外。例外にならず対象外
        board = board_from('4k4/7P1/9/9/9/9/9/9/4K4 b - 1')
        self.assertEqual(pawn_sacrifice_pushes(board), frozenset())
        board = board_from('4k4/9/9/9/9/9/9/1p7/4K4 w - 1')
        self.assertEqual(pawn_sacrifice_pushes(board), frozenset())
        # 3段目の歩が2段目へ進み、1段目に相手の歩はいない
        board = board_from('4k4/9/7P1/9/9/9/9/9/4K4 b - 1')
        self.assertEqual(pawn_sacrifice_pushes(board), frozenset())


class ChoiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.w = make_wrapper(str(self.root), StubEngine())
        self.w.tie_breaker = make_tie_breaker('first')
        self.set(book_pawn_sac_last=True)

    def set(self, **values):
        self.w.config = replace(self.w.config, **values)

    def track(self, route):
        self.w._track_position(('position startpos moves ' + route).split())
        self.assertTrue(self.w.tracking_ok)

    def book(self, rows, flipped=False):
        blocks = {board_sfen_main(self.w.board): rows}
        if flipped:
            blocks = {flipped_sfen_main(k): [' '.join([flipped_move(r.split()[0])] + r.split()[1:])
                                             for r in v] for k, v in blocks.items()}
        write_db(str(self.root / 'book' / '000_x_test.db'), blocks)
        self.w.repo.refresh(str(self.root / 'book'))

    def choose(self):
        decision = self.w._book_decision()
        return decision[1] if decision else None

    def logged(self):
        return [l for l in Path(self.w.log_path).read_text(encoding='utf-8').splitlines()
                if 'を後回し' in l]

    def test_off_by_default(self):
        self.assertFalse(make_wrapper(str(self.root), StubEngine()).config.book_pawn_sac_last)
        self.assertEqual(config_mod.DEFAULTS['BookPawnSacLast'], '0')
        self.set(book_pawn_sac_last=False)
        self.track(BLACK)
        self.book(['2e2d none 50 5', '7g7f none 50 5'])
        self.assertEqual(self.choose(), '2e2d')
        self.assertEqual(self.logged(), [])

    def test_other_equal_move_is_preferred_black(self):
        self.track(BLACK)
        for value in (-100, 0, 100):
            self.book([f'2e2d none {value} 5', f'7g7f none {value} 5'])
            for name in ('deep2', 'deep', 'first', 'random'):
                self.w.tie_breaker = make_tie_breaker(name)
                self.assertEqual(self.choose(), '7g7f', (value, name))
        self.assertTrue(self.logged())
        self.assertTrue(all('突き捨てを後回し: 2e2d' in l for l in self.logged()))

    def test_other_equal_move_is_preferred_white(self):
        self.track(WHITE)
        self.book(['8e8f none -50 5', '4a3b none -50 5'])
        self.assertEqual(self.choose(), '4a3b')
        self.book(['8e8f none -50 5', '4a3b none -50 5'], flipped=True)
        self.assertEqual(self.choose(), '4a3b')

    def test_played_when_it_is_the_only_best(self):
        self.track(BLACK)
        self.book(['2e2d none 50 5', '7g7f none 49 5'])
        self.assertEqual(self.choose(), '2e2d')
        self.assertEqual(self.logged(), [])

    def test_only_sacrifices_tied(self):
        self.track('2g2f 3c3d 2f2e 4c4d 1g1f 1c1d')
        self.book(['2e2d none 50 5', '1f1e none 50 5'])
        self.assertEqual(self.choose(), '2e2d')
        self.assertEqual(self.logged(), [])

    def test_after_depth_gate_and_before_count(self):
        self.track(BLACK)
        self.book(['2e2d none 50 5 9', '7g7f none 50 5 1'])
        self.assertEqual(self.choose(), '7g7f')
        self.book(['2e2d none 50 5', '7g7f none 50 0'])
        self.set(book_min_depth=1)
        self.assertEqual(self.choose(), '2e2d')

    def test_plain_push_is_untouched(self):
        self.track('2g2f 8c8d')
        self.book(['2f2e none 50 5', '7g7f none 50 5'])
        self.assertEqual(self.choose(), '2f2e')


if __name__ == '__main__':
    unittest.main()
