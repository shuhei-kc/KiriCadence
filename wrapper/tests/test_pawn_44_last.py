"""BookPawn44Last: 角換わりの後手番で、△4四歩は同率最善の中の最終手段にする。"""
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
import cshogi
import config as config_mod
from book_repo import board_sfen_main, pawn_44_push
from flip import flipped_move, flipped_sfen_main
from selector import make_tie_breaker
from test_units import make_wrapper, write_db, StubEngine

KAKUGAWARI = '7g7f 3c3d 8h2b+ 3a2b 2g2f'        # 後手番。持ち駒は互いに角1枚
BLACK_TO_MOVE = '7g7f 3c3d 8h2b+ 3a2b'


def board_after(route):
    board = cshogi.Board()
    for token in route.split():
        board.push_usi(token)
    return board


class HelperTests(unittest.TestCase):
    def test_white_kakugawari(self):
        self.assertEqual(pawn_44_push(board_after(KAKUGAWARI)), {'4c4d'})

    def test_only_white_to_move(self):
        self.assertEqual(pawn_44_push(board_after(BLACK_TO_MOVE)), frozenset())

    def test_already_pushed(self):
        self.assertEqual(pawn_44_push(board_after(KAKUGAWARI + ' 4c4d 2f2e')), frozenset())

    def test_hands_and_capture(self):
        base = 'lnsgkg1nl/1r5s1/pppppp1pp/{}/9/2P4P1/PP1PPPP1P/7R1/LNSGKGSNL w {} 6'
        for rank4, hands, expected in (
                ('6p2', 'Bb', {'4c4d'}), ('6p2', '-', frozenset()), ('6p2', 'BPb', frozenset()),
                ('6p2', 'Bbp', frozenset()), ('6p2', 'b', frozenset()), ('6p2', 'B', frozenset()),
                ('5Sp2', 'Bb', frozenset()),      # 4四の駒を取る手
                ('5sp2', 'Bb', frozenset())):     # 自分の駒で塞がっている
            board = cshogi.Board()
            board.set_sfen(base.format(rank4, hands))
            self.assertEqual(pawn_44_push(board), expected, (rank4, hands))


class ChoiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.w = make_wrapper(str(self.root), StubEngine())
        self.w.tie_breaker = make_tie_breaker('first')
        self.set(book_pawn_44_last=True)

    def set(self, **values):
        self.w.config = replace(self.w.config, **values)

    def track(self, route):
        self.w._track_position(('position startpos moves ' + route).split())
        self.assertTrue(self.w.tracking_ok)

    def book(self, rows, flipped=False, replies=None):
        blocks = {board_sfen_main(self.w.board): rows}
        for move, lines in (replies or {}).items():
            board = self.w.board.copy()
            board.push_usi(move)
            blocks[board_sfen_main(board)] = lines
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
        self.assertFalse(make_wrapper(str(self.root), StubEngine()).config.book_pawn_44_last)
        self.set(book_pawn_44_last=False)
        self.track(KAKUGAWARI)
        self.book(['4c4d none -100 5', '8c8d none -100 5'])
        self.assertEqual(self.choose(), '4c4d')
        self.assertEqual(self.logged(), [])

    def test_other_equal_move_is_preferred(self):
        self.track(KAKUGAWARI)
        for value in (-100, 0, 100):
            self.book([f'4c4d none {value} 5', f'8c8d none {value} 5'])
            for name in ('deep2', 'deep', 'first', 'random'):
                self.w.tie_breaker = make_tie_breaker(name)
                self.assertEqual(self.choose(), '8c8d', (value, name))
        self.assertTrue(all('△4四歩を後回し: 4c4d' in l for l in self.logged()))
        self.assertTrue(self.logged())

    def test_played_when_it_is_the_only_best(self):
        self.track(KAKUGAWARI)
        self.book(['4c4d none -100 5', '8c8d none -101 5'])
        self.assertEqual(self.choose(), '4c4d')
        self.assertEqual(self.logged(), [])

    def test_move_restored_by_depth_tie_counts_as_equal(self):
        # △8四歩は depth 差で 1 引かれているだけ (指した先の最善応手が +100)
        self.track(KAKUGAWARI)
        self.book(['4c4d none -100 20', '8c8d none -101 5'],
                  replies={'4c4d': ['2f2e none 100 19'], '8c8d': ['2f2e none 100 4']})
        self.assertEqual(self.choose(), '4c4d')
        self.set(book_depth_tie=True)
        self.assertEqual(self.choose(), '8c8d')

    def test_after_depth_gate_and_before_count(self):
        self.track(KAKUGAWARI)
        self.book(['4c4d none -100 5 9', '8c8d none -100 5 1'])
        self.assertEqual(self.choose(), '8c8d')
        self.book(['4c4d none -100 5', '8c8d none -100 0'])
        self.set(book_min_depth=1)
        self.assertEqual(self.choose(), '4c4d')

    def test_not_kakugawari_is_untouched(self):
        self.track('2g2f 3c3d 7g7f')
        self.book(['4c4d none -100 5', '8c8d none -100 5'])
        self.assertEqual(self.choose(), '4c4d')

    def test_black_edge_rule_is_independent(self):
        self.set(book_edge_pawn_last=True)
        self.track(BLACK_TO_MOVE)
        self.book(['1g1f none 100 5', '2g2f none 100 5'])
        self.assertEqual(self.choose(), '2g2f')
        self.assertTrue(any('端歩を後回し' in l for l in self.logged()))

    def test_flipped_record(self):
        self.track(KAKUGAWARI)
        self.book(['4c4d none -100 5', '8c8d none -100 5'], flipped=True)
        self.assertEqual(self.choose(), '8c8d')


class ConfigTests(unittest.TestCase):
    def test_load_and_reload(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'config.txt'

            def write(text):
                path.write_text(text, encoding='utf-8')

            write('')
            cfg = config_mod.load_config(str(path))[0]
            self.assertFalse(cfg.book_pawn_44_last)
            write('BookPawn44Last 1\n')
            self.assertTrue(config_mod.load_config(str(path))[0].book_pawn_44_last)
            cfg, _ = config_mod.reload_book_settings(cfg)
            self.assertTrue(cfg.book_pawn_44_last)
            write('BookPawn44Last maybe\n')
            cfg, warnings = config_mod.reload_book_settings(cfg)
            self.assertTrue(cfg.book_pawn_44_last)
            self.assertTrue(any('BookPawn44Last' in w for w in warnings))
            with self.assertRaises(config_mod.ConfigError):
                config_mod.load_config(str(path))


if __name__ == '__main__':
    unittest.main()
