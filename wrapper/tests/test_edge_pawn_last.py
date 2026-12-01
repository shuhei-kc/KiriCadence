"""BookEdgePawnLast: 角換わりの先手番で、自分から突く端歩は同率最善の中の最終手段にする。"""
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
import cshogi
import config as config_mod
from book_repo import board_sfen_main, edge_pawn_pushes
from flip import flipped_move, flipped_sfen_main
from selector import make_tie_breaker
from test_units import make_wrapper, write_db, StubEngine

KAKUGAWARI = '7g7f 3c3d 8h2b+ 3a2b'                 # 先手番。持ち駒は互いに角1枚
WHITE_PUSHED_1 = '7g7f 1c1d 2g2f 3c3d 8h2b+ 3a2b'   # 後手が先に△1四歩
WHITE_TO_MOVE = '7g7f 3c3d 8h2b+ 3a2b 2g2f'         # 後手番


def board_after(route):
    board = cshogi.Board()
    for token in route.split():
        board.push_usi(token)
    return board


class HelperTests(unittest.TestCase):
    def test_both_edges_when_white_has_not_pushed(self):
        self.assertEqual(edge_pawn_pushes(board_after(KAKUGAWARI)), {'1g1f', '9g9f'})

    def test_answering_whites_push_is_not_deferred(self):
        self.assertEqual(edge_pawn_pushes(board_after(WHITE_PUSHED_1)), {'9g9f'})

    def test_own_pawn_already_pushed(self):
        self.assertEqual(edge_pawn_pushes(board_after('1g1f 3c3d 7g7f 4a3b 8h2b+ 3a2b')), {'9g9f'})

    def test_only_black_to_move(self):
        self.assertEqual(edge_pawn_pushes(board_after(WHITE_TO_MOVE)), frozenset())

    def test_only_when_both_hands_are_exactly_one_bishop(self):
        self.assertEqual(edge_pawn_pushes(cshogi.Board()), frozenset())     # 持ち駒なし
        base = 'lnsgkg1nl/1r5s1/pppppp1pp/6p2/9/2P6/PP1PPPPPP/7R1/LNSGKGSNL b {} 5'
        for hands, expected in (('Bb', {'1g1f', '9g9f'}), ('BPb', frozenset()),
                                ('Bbp', frozenset()), ('B', frozenset()),
                                ('2B', frozenset()), ('b', frozenset())):
            board = cshogi.Board()
            board.set_sfen(base.format(hands))
            self.assertEqual(edge_pawn_pushes(board), expected, hands)


class ChoiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.w = make_wrapper(str(self.root), StubEngine())
        self.w.tie_breaker = make_tie_breaker('first')
        self.on()

    def on(self, value=True):
        self.w.config = replace(self.w.config, book_edge_pawn_last=value)

    def track(self, route):
        self.w._track_position(('position startpos moves ' + route).split())
        self.assertTrue(self.w.tracking_ok)

    def book(self, rows, flipped=False):
        key = board_sfen_main(self.w.board)
        if flipped:
            key = flipped_sfen_main(key)
            rows = [' '.join([flipped_move(r.split()[0])] + r.split()[1:]) for r in rows]
        write_db(str(self.root / 'book' / '000_x_test.db'), {key: rows})
        self.w.repo.refresh(str(self.root / 'book'))

    def choose(self):
        decision = self.w._book_decision()
        return decision[1] if decision else None

    def logged(self):
        return [l for l in Path(self.w.log_path).read_text(encoding='utf-8').splitlines()
                if '端歩を後回し' in l]

    def test_off_by_default(self):
        self.assertFalse(make_wrapper(str(self.root), StubEngine()).config.book_edge_pawn_last)
        self.on(False)
        self.track(KAKUGAWARI)
        self.book(['1g1f none 100 5', '2g2f none 100 5'])
        self.assertEqual(self.choose(), '1g1f')
        self.assertEqual(self.logged(), [])

    def test_other_equal_move_is_preferred(self):
        self.track(KAKUGAWARI)
        self.book(['1g1f none 100 5', '9g9f none 100 5', '2g2f none 100 5', '6i7h none 90 5'])
        self.assertEqual(self.choose(), '2g2f')
        self.assertTrue(any('1g1f 9g9f' in l and '残り 1 手' in l for l in self.logged()))

    def test_every_tie_breaker(self):
        self.track(KAKUGAWARI)
        self.book(['1g1f none 100 40', '2g2f none 100 3'])
        for name in ('deep2', 'deep', 'first', 'random'):
            self.w.tie_breaker = make_tie_breaker(name)
            self.assertEqual(self.choose(), '2g2f', name)

    def test_edge_pushes_are_played_when_nothing_else_ties(self):
        self.track(KAKUGAWARI)
        self.book(['1g1f none 100 5', '9g9f none 100 5', '2g2f none 99 5'])
        self.assertEqual(self.choose(), '1g1f')
        self.assertEqual(self.logged(), [])

    def test_better_value_edge_push_is_left_alone(self):
        self.track(KAKUGAWARI)
        self.book(['1g1f none 101 5', '2g2f none 100 5'])
        self.assertEqual(self.choose(), '1g1f')

    def test_before_count(self):
        # 採用回数が多くても、同じ value の別の手があれば端歩は後回し
        self.track(KAKUGAWARI)
        self.book(['1g1f none 100 5 9', '2g2f none 100 5 1'])
        self.assertEqual(self.choose(), '2g2f')

    def test_after_depth_gate(self):
        # depth 不足の手は「別の手」に数えない
        self.track(KAKUGAWARI)
        self.book(['1g1f none 100 5', '2g2f none 100 0'])
        self.w.config = replace(self.w.config, book_min_depth=1)
        self.assertEqual(self.choose(), '1g1f')

    def test_answering_push_competes_normally(self):
        self.track(WHITE_PUSHED_1)
        self.book(['1g1f none 100 5', '6i7h none 100 5'])
        self.assertEqual(self.choose(), '1g1f')
        self.book(['9g9f none 100 5', '1g1f none 100 5'])
        self.assertEqual(self.choose(), '1g1f')          # 9六歩だけが後回し

    def test_white_side_is_untouched(self):
        self.track(WHITE_TO_MOVE)
        self.book(['1c1d none 100 5', '8c8d none 100 5'])
        self.assertEqual(self.choose(), '1c1d')

    def test_not_kakugawari_is_untouched(self):
        self.track('7g7f 3c3d')
        self.book(['1g1f none 100 5', '2g2f none 100 5'])
        self.assertEqual(self.choose(), '1g1f')

    def test_flipped_record(self):
        self.track(KAKUGAWARI)
        self.book(['1g1f none 100 5', '2g2f none 100 5'], flipped=True)
        self.assertEqual(self.choose(), '2g2f')


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'config.txt'

    def load(self, text):
        self.path.write_text(text, encoding='utf-8')
        return config_mod.load_config(str(self.path))[0]

    def test_default_and_values(self):
        self.assertFalse(self.load('').book_edge_pawn_last)
        self.assertTrue(self.load('BookEdgePawnLast 1\n').book_edge_pawn_last)
        self.assertFalse(self.load('BookEdgePawnLast 0\n').book_edge_pawn_last)
        with self.assertRaises(config_mod.ConfigError):
            self.load('BookEdgePawnLast yes\n')

    def test_reload(self):
        cfg = self.load('BookEdgePawnLast 0\n')
        self.path.write_text('BookEdgePawnLast 1\n', encoding='utf-8')
        cfg, warnings = config_mod.reload_book_settings(cfg)
        self.assertTrue(cfg.book_edge_pawn_last)
        self.path.write_text('BookEdgePawnLast maybe\n', encoding='utf-8')
        cfg, warnings = config_mod.reload_book_settings(cfg)
        self.assertTrue(cfg.book_edge_pawn_last)
        self.assertTrue(any('BookEdgePawnLast' in w for w in warnings))


if __name__ == '__main__':
    unittest.main()
