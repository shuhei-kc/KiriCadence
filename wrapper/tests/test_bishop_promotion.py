"""角成と角不成が同じ value なら、不成は最初に除く (depth の加点・足切り・deep より先)。"""
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
import cshogi
from book_repo import bishop_unpromoted_moves, board_sfen_main
from flip import flipped_move, flipped_sfen_main
from selector import make_tie_breaker
from test_units import make_wrapper, write_db, StubEngine

BLACK_ROUTE = '7g7f 3c3d'            # 先手番: ▲2二角成 (8h2b+) と ▲2二角不成 (8h2b) が指せる
WHITE_ROUTE = '7g7f 3c3d 2g2f'       # 後手番: △8八角成 (2b8h+) と △8八角不成 (2b8h) が指せる


class BishopPromotionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.w = make_wrapper(str(self.root), StubEngine())

    def track(self, route):
        self.w._track_position(('position startpos moves ' + route).split())
        self.assertTrue(self.w.tracking_ok)

    def book(self, rows, name='000_x_test.db', flipped=False):
        key = board_sfen_main(self.w.board)
        if flipped:
            key = flipped_sfen_main(key)
            rows = [' '.join([flipped_move(r.split()[0])] + r.split()[1:]) for r in rows]
        write_db(str(self.root / 'book' / name), {key: rows})
        self.w.repo.refresh(str(self.root / 'book'))

    def choose(self):
        decision = self.w._book_decision()
        return decision[1] if decision else None

    def test_helper_lists_only_bishop_moves_that_could_promote(self):
        self.track(BLACK_ROUTE)
        legal = {cshogi.move_to_usi(m) for m in self.w.board.legal_moves}
        moves = bishop_unpromoted_moves(self.w.board, legal)
        self.assertEqual(moves, {'8h2b', '8h3c'})          # 敵陣に入る角の手だけ。7七などは成れないので入らない

    def test_equal_value_drops_unpromoted_even_if_it_is_deeper(self):
        self.track(BLACK_ROUTE)
        self.book(['8h2b none 100 40', '8h2b+ none 100 3'])
        for name in ('deep2', 'deep', 'first', 'random'):
            self.w.tie_breaker = make_tie_breaker(name)
            self.assertEqual(self.choose(), '8h2b+', name)

    def test_before_depth_bonus_in_a_bad_position(self):
        # 不利な局面では value + a*depth で選ぶが、不成はその前に外れる
        self.track(BLACK_ROUTE)
        self.book(['8h2b none -50 40', '8h2b+ none -50 1', '6i7h none -90 2'])
        self.w.config = replace(self.w.config, book_depth_bonus=1)
        self.assertEqual(self.choose(), '8h2b+')

    def test_different_value_is_left_alone(self):
        self.track(BLACK_ROUTE)
        self.book(['8h2b none 101 5', '8h2b+ none 100 5'])
        self.assertEqual(self.choose(), '8h2b')

    def test_dropped_first_so_depth_gate_then_applies_to_the_promotion(self):
        # 成が depth 不足なら、不成に戻さずエンジンへ渡す (最初に除く、の帰結)
        self.track(BLACK_ROUTE)
        self.book(['8h2b none 100 10', '8h2b+ none 100 0'])
        self.w.config = replace(self.w.config, book_min_depth=1)
        self.assertIsNone(self.choose())

    def test_white_side_and_flipped_record(self):
        self.track(WHITE_ROUTE)
        self.book(['2b8h none 30 40', '2b8h+ none 30 2'])
        self.assertEqual(self.choose(), '2b8h+')
        self.book(['2b8h none 30 40', '2b8h+ none 30 2'], flipped=True)
        self.assertEqual(self.choose(), '2b8h+')

    def test_other_moves_tied_with_the_promotion_still_go_to_the_tie_break(self):
        # 不成だけを外す。成と別の手の同点は、従来どおり後段で決める
        self.track(BLACK_ROUTE)
        self.book(['8h2b none 100 5', '8h2b+ none 100 5', '2g2f none 100 5'])
        self.w.tie_breaker = make_tie_breaker('first')
        self.assertIn(self.choose(), ('8h2b+', '2g2f'))
        self.assertNotEqual(self.choose(), '8h2b')


if __name__ == '__main__':
    unittest.main()
