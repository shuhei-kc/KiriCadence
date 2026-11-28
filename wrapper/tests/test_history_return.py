"""History-based white choices with actual book lookup and legal replay."""
import json
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
import cshogi
from book_repo import board_sfen_main
from flip import flipped_sfen_main
from main import history_return_move, black_book_return_target, SEARCH
from test_units import make_wrapper, write_db, StubEngine

ROUTE = '2h3h 8b7b 3h2h'


class HistoryReturnTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.w = make_wrapper(str(self.root), StubEngine())
        self.track(ROUTE)

    def track(self, route):
        command = 'position startpos' + (' moves ' + route if route else '')
        self.w._track_position(command.split())
        self.assertTrue(self.w.tracking_ok)

    def book(self, rows=None, name='000_w_test.db', flipped=False):
        key = board_sfen_main(self.w.board)
        if flipped:
            key = flipped_sfen_main(key)
        write_db(str(self.root / 'book' / name),
                 {key: rows if rows is not None else ['3c3d none 500 10']})
        self.w.repo.refresh(str(self.root / 'book'))

    def test_unregistered_return_overrides_higher_book_value(self):
        self.book()
        before = self.w.board.sfen(), self.w.position_counts.copy()
        lines, move = self.w._book_decision()
        self.assertEqual(move, '7b8b')
        self.assertIn('Book_History_Return', lines[0])
        self.assertNotIn('score cp', lines[0])
        self.assertEqual(before, (self.w.board.sfen(), self.w.position_counts))
        self.assertEqual(self.w._book_probe_state, 'hit')
        self.assertIsNone(self.w._book_probe_hit)
        records = [json.loads(s) for s in (self.root / 'logs/decisions.jsonl')
                   .read_text(encoding='utf-8').splitlines()]
        self.assertEqual(records[-1]['event'], 'history_return')
        self.assertEqual(records[-1]['previous_occurrences'], 1)
        self.assertNotIn('value', records[-1])

    def test_low_value_depth_zero_return_also_wins(self):
        self.book(['3c3d none 500 10', '7b8b none -2000 0'])
        self.w.config = replace(self.w.config, book_depth_bonus=100)
        self.assertEqual(self.w._book_decision()[1], '7b8b')

    def test_membership_with_only_depth_zero_still_qualifies(self):
        self.book(['3c3d none 500 0'])
        self.assertEqual(self.w._book_decision()[1], '7b8b')

    def test_flipped_book_membership(self):
        self.book(['7g7f none 500 10'], flipped=True)
        self.assertEqual(self.w._book_decision()[1], '7b8b')

    def test_no_book_and_wrong_side_book_do_not_qualify(self):
        self.assertIsNone(self.w._book_decision())
        self.book(name='000_b_test.db')
        self.assertIsNone(self.w._book_decision())

    def test_disabled_book_does_not_return(self):
        self.book()
        self.w.book_enabled = False
        self.assertIsNone(self.w._book_decision())

    def test_no_matching_history_keeps_normal_choice(self):
        self.book()
        self.w.position_counts.clear()
        self.assertEqual(self.w._book_decision()[1], '3c3d')

    def test_match_includes_hands_side_and_orientation(self):
        self.book()
        child = self.w.board.copy()
        child.push_usi('7b8b')
        key = board_sfen_main(child)
        parts = key.split()
        for other in (' '.join([parts[0], 'w', parts[2]]),
                      ' '.join([parts[0], parts[1], 'P']),
                      flipped_sfen_main(key)):
            self.w.position_counts.clear()
            self.w.position_counts[other] = 1
            self.assertEqual(self.w._book_decision()[1], '3c3d')

    def test_black_selected_return_is_rejected(self):
        self.track('2h3h 8b7b')
        self.book(['3h2h none 100 10'], name='000_b_test.db')
        child = self.w.board.copy()
        child.push_usi('3h2h')
        self.w.position_counts[board_sfen_main(child)] = 1
        self.assertIsNone(history_return_move(self.w.board,
                          self.w.position_counts, object(), {}))
        before = self.w.board.sfen(), self.w.position_counts.copy()
        self.assertIsNone(self.w._book_decision())
        self.assertEqual(before, (self.w.board.sfen(), self.w.position_counts))
        self.assertEqual(self.w._book_probe_state, 'skip')
        self.assertIsNone(self.w._book_probe_hit)
        self.w.position_counts[board_sfen_main(self.w.board)] = 2
        self.assertIsNone(self.w._book_decision())

    def black_return_book(self):
        self.track('2h3h 8b7b 3h4h 7b8b')
        self.book(['4h3h none 100 10', '4h5h none 50 10'], name='000_b_test.db')
        self.assertEqual(self.w.position_counts[board_sfen_main(self.w.board)], 1)

    def test_black_normal_go_falls_to_engine_without_trying_other_book_moves(self):
        self.black_return_book()
        command = 'go btime 10000 wtime 10000'
        self.w._handle_go(command.split(), command)
        self.assertIn(command, self.w.engine.sent)
        self.assertFalse(any(s.startswith('bestmove ') for s in self.w.gui_lines))
        records = [json.loads(s) for s in (self.root / 'logs/decisions.jsonl')
                   .read_text(encoding='utf-8').splitlines()]
        self.assertEqual(records[-1]['reason'], 'book_history_return_guard')
        self.assertEqual(records[-1]['rejected_move'], '4h3h')
        self.assertEqual(records[-1]['previous_occurrences'], 1)

    def test_black_ponderhit_keeps_engine_search(self):
        self.black_return_book()
        self.w.state = SEARCH
        self.w._handle_ponderhit()
        self.assertIn('ponderhit', self.w.engine.sent)
        self.assertNotIn('stop', self.w.engine.sent)
        self.assertFalse(any(s.startswith('bestmove ') for s in self.w.gui_lines))

    def test_real_20261126_2330_move47_returns_to_move39_position(self):
        self.track('2g2f 9c9d 2f2e 4a3b 7g7f 8c8d 9g9f 8d8e 8h7g 3c3d '
                   '7i6h 6c6d 6i7h 2b7g+ 6h7g 3a2b 1g1f 1c1d 3i4h 2b3c '
                   '4g4f 6a5b 4h4g 7c7d 3g3f 5a6b 5i6h 7a7b 2i3g 7b6c '
                   '6g6f 8a7c 6h7i 8b8a 4i4h 6b5a 4g5f 5a6b 7i8h 6b7b '
                   '4h5h 5b6b 5h4h 6b5b 7h6h 7b6b')
        self.assertEqual(self.w.position_counts[board_sfen_main(self.w.board)], 1)
        self.book(['6h7h none 116 17'], name='478_x_test.db')
        target = black_book_return_target(self.w.board, self.w.position_counts, '6h7h')
        self.assertIsNotNone(target)
        self.assertEqual(self.w.position_counts[target], 1)
        self.assertIsNone(self.w._book_decision())

    def test_black_match_requires_hands_side_and_orientation(self):
        self.black_return_book()
        child = self.w.board.copy(); child.push_usi('4h3h')
        target = board_sfen_main(child)
        parts = target.split()
        for other in (' '.join([parts[0], 'b', parts[2]]),
                      ' '.join([parts[0], parts[1], 'P']), flipped_sfen_main(target)):
            self.w.position_counts.clear(); self.w.position_counts[other] = 1
            self.assertIsNone(black_book_return_target(self.w.board, self.w.position_counts, '4h3h'))
            self.assertEqual(self.w._book_decision()[1], '4h3h')

    def test_pv_stops_before_future_black_return(self):
        self.track('2h3h 8b7b')
        b = self.w.board.copy(); k1 = board_sfen_main(b)
        b.push_usi('3h4h'); k2 = board_sfen_main(b)
        b.push_usi('7b8b'); k3 = board_sfen_main(b)
        write_db(str(self.root / 'book/000_x_test.db'),
                 {k1: ['3h4h none 100 10'], k2: ['7b8b none 100 10'],
                  k3: ['4h3h none 100 10']})
        self.w.repo.refresh(str(self.root / 'book'))
        self.assertEqual(self.w._book_pv('3h4h'), ['3h4h', '7b8b'])

    def test_ponderhit_uses_return_and_stops_search(self):
        self.book()
        self.w.state = SEARCH
        self.w._handle_ponderhit()
        self.assertEqual(self.w.gui_lines[-1], 'bestmove 7b8b')
        self.assertIn('stop', self.w.engine.sent)

    def test_pv_uses_return_on_future_white_turn(self):
        self.track('2h3h 8b7b')
        key = board_sfen_main(self.w.board)
        child = self.w.board.copy()
        child.push_usi('3h2h')
        write_db(str(self.root / 'book/000_x_test.db'),
                 {key: ['3h2h none 100 10'],
                  board_sfen_main(child): ['3c3d none 500 10']})
        self.w.repo.refresh(str(self.root / 'book'))
        self.assertEqual(self.w._book_pv('3h2h'), ['3h2h', '7b8b'])


if __name__ == '__main__':
    unittest.main()
