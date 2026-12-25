"""連続王手の合流・再起動後の go の送り直し・searchmoves。"""
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
import cshogi
import main as main_mod
from book_repo import board_sfen_main
from main import (history_return_move, perpetual_check_return,
                  resend_go_line, IDLE, SEARCH, RECOVERY)
from test_units import make_wrapper, write_db, StubEngine

# 後手の飛車が ▲5九玉 に王手を掛け続ける。▲4九玉 と ▲5九玉 を往復。
PERPETUAL = '4k4/9/9/9/9/9/9/3r5/4K4 w - 1'
CHECKS = '6h5h 5i4i 5h4h 4i5i'          # この後 △5八飛 で1手目の直後の局面へ戻る


class PerpetualCheckTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.w = make_wrapper(str(self.root), StubEngine())

    def track(self, sfen, route):
        command = f'position sfen {sfen}' + (' moves ' + route if route else '')
        self.w._track_position(command.split())
        self.assertTrue(self.w.tracking_ok)

    def book(self, rows, name='000_w_test.db'):
        write_db(str(self.root / 'book' / name),
                 {board_sfen_main(self.w.board): rows})
        self.w.repo.refresh(str(self.root / 'book'))

    def test_all_checks_cycle_is_detected(self):
        self.track(PERPETUAL, CHECKS)
        self.assertTrue(perpetual_check_return(self.w.board, '4h5h'))
        # 元の盤は変えない
        self.assertEqual(len(self.w.board.history), 4)

    def test_cycle_with_a_quiet_move_is_ordinary_repetition(self):
        # 後手の2手目が王手でない (△6八飛と戻る) なら普通の千日手。
        self.track(PERPETUAL, '6h5h 5i4i 5h6h 4i5i')
        self.assertFalse(perpetual_check_return(self.w.board, '6h5h'))
        counts = self.w.position_counts
        self.assertEqual(history_return_move(self.w.board, counts, None,
                                             {'x': 'depth_gate'}), '6h5h')

    def test_non_returning_check_is_not_flagged(self):
        self.track(PERPETUAL, '')
        self.assertFalse(perpetual_check_return(self.w.board, '6h5h'))

    def test_opponent_perpetual_does_not_block_our_return(self):
        # 先手が王手を掛け続けている輪に、後手が戻るのは構わない (負けるのは先手)。
        self.track('4k4/3R5/9/9/9/9/9/9/4K4 b - 1', '6b5b 5a4a 5b4b 4a5a 4b5b')
        self.assertFalse(perpetual_check_return(self.w.board, '5a4a'))

    def test_return_move_skips_perpetual_check(self):
        self.track(PERPETUAL, CHECKS)
        counts = self.w.position_counts
        # 既出局面へ戻れる手は △5八飛 (連続王手) だけ → 合流しない
        self.assertIsNone(history_return_move(self.w.board, counts, None,
                                              {'x': 'depth_gate'}))

    def test_book_decision_does_not_return_by_perpetual_check(self):
        self.track(PERPETUAL, CHECKS)
        self.book(['4h4g none 100 10', '4h5h none 50 10'])
        lines, move = self.w._book_decision()
        self.assertEqual(move, '4h4g')
        self.assertNotIn('Book_History_Return', lines[0])

    def test_book_best_move_that_is_perpetual_check_goes_to_engine(self):
        self.track(PERPETUAL, CHECKS)
        self.book(['4h5h none 100 10', '4h4g none 50 10'])
        self.assertIsNone(self.w._book_decision())
        self.assertEqual(self.w._book_probe_state, 'skip')
        records = [json.loads(s) for s in (self.root / 'logs/decisions.jsonl')
                   .read_text(encoding='utf-8').splitlines()]
        self.assertEqual(records[-1]['reason'], 'perpetual_check_guard')
        self.assertEqual(records[-1]['rejected_move'], '4h5h')


class ResendGoLineTests(unittest.TestCase):
    def test_ponder_is_dropped_after_hit(self):
        self.assertEqual(
            resend_go_line('go ponder btime 60000 wtime 50000 byoyomi 10000',
                           pondering=False, black=True, elapsed_ms=0),
            'go btime 60000 wtime 50000 byoyomi 10000')

    def test_ponder_is_kept_while_still_pondering(self):
        line = 'go ponder btime 60000 wtime 50000 byoyomi 10000'
        self.assertEqual(resend_go_line(line, pondering=True, black=True,
                                        elapsed_ms=4000), line)

    def test_elapsed_comes_off_our_clock_only(self):
        self.assertEqual(
            resend_go_line('go btime 60000 wtime 50000 binc 10000 winc 10000',
                           pondering=False, black=False, elapsed_ms=4000),
            'go btime 60000 wtime 46000 binc 10000 winc 10000')

    def test_overflow_goes_into_byoyomi(self):
        self.assertEqual(
            resend_go_line('go btime 3000 wtime 0 byoyomi 10000',
                           pondering=False, black=True, elapsed_ms=5000),
            'go btime 0 wtime 0 byoyomi 8000')
        self.assertEqual(
            resend_go_line('go btime 0 wtime 0 byoyomi 10000',
                           pondering=False, black=True, elapsed_ms=60000),
            'go btime 0 wtime 0 byoyomi 1')

    def test_movetime_and_untimed(self):
        self.assertEqual(resend_go_line('go movetime 5000', pondering=False,
                                        black=True, elapsed_ms=2000),
                         'go movetime 3000')
        self.assertEqual(resend_go_line('go infinite', pondering=False,
                                        black=True, elapsed_ms=2000),
                         'go infinite')

    def test_unknown_side_and_bad_numbers_are_left_alone(self):
        self.assertEqual(resend_go_line('go ponder btime 60000 wtime 50000',
                                        pondering=False, black=None,
                                        elapsed_ms=4000),
                         'go btime 60000 wtime 50000')
        self.assertEqual(resend_go_line('go btime x wtime 50000',
                                        pondering=False, black=True,
                                        elapsed_ms=4000),
                         'go btime x wtime 50000')

    def test_searchmoves_tail_is_untouched(self):
        self.assertEqual(
            resend_go_line('go ponder btime 9000 wtime 9000 searchmoves 7g7f',
                           pondering=False, black=True, elapsed_ms=1000),
            'go btime 8000 wtime 9000 searchmoves 7g7f')


class RecoveryResendTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        replies = []
        self.engine = StubEngine(on_read=lambda: replies.pop(0) if replies else '')
        self.replies = replies
        self.w = make_wrapper(self.temp.name, self.engine)
        self.w._track_position('position startpos moves 7g7f 3c3d'.split())

    def go(self, line):
        self.w._handle_gui_command('go', line.split(), line)
        self.assertEqual(self.w.state, SEARCH)

    def recover(self):
        self.replies[:] = ['usiok\n', 'readyok\n']
        self.engine.sent.clear()
        with mock.patch.object(main_mod.time, 'sleep'):
            self.assertTrue(self.w._recover(resend_go=True))
        return self.engine.sent

    def test_crash_after_ponderhit_resends_plain_go(self):
        self.go('go ponder btime 60000 wtime 60000 byoyomi 10000')
        self.w._handle_gui_command('ponderhit', ['ponderhit'], 'ponderhit')
        self.assertEqual(self.engine.sent[-1], 'ponderhit')
        self.w.go_clock_start -= 3.0            # 的中から3秒たって落ちた
        sent = self.recover()
        go = [c for c in sent if c.startswith('go')]
        self.assertEqual(len(go), 1)
        self.assertNotIn('ponder', go[0].split())
        btime = int(go[0].split()[go[0].split().index('btime') + 1])
        self.assertTrue(56000 <= btime <= 57000, go[0])
        self.assertIn('wtime 60000', go[0])
        self.assertNotIn('ponderhit', sent)
        self.assertEqual(self.w.state, SEARCH)

    def test_crash_while_pondering_resends_ponder(self):
        line = 'go ponder btime 60000 wtime 60000 byoyomi 10000'
        self.go(line)
        sent = self.recover()
        self.assertIn(line, sent)
        # その後の的中はそのまま転送される
        self.w._handle_gui_command('ponderhit', ['ponderhit'], 'ponderhit')
        self.assertEqual(self.engine.sent[-1], 'ponderhit')

    def test_ponderhit_during_recovery_becomes_plain_go(self):
        self.go('go ponder btime 60000 wtime 60000 byoyomi 10000')
        self.w.state = RECOVERY                 # 再起動の途中
        self.engine.sent.clear()
        self.w._handle_gui_command('ponderhit', ['ponderhit'], 'ponderhit')
        self.assertEqual(self.engine.sent, [])  # 立ち上げ中のエンジンへは送らない
        sent = self.recover()
        go = [c for c in sent if c.startswith('go')]
        self.assertEqual(len(go), 1)
        self.assertNotIn('ponder', go[0].split())

    def test_stop_during_recovery_is_sent_after_go(self):
        line = 'go ponder btime 60000 wtime 60000 byoyomi 10000'
        self.go(line)
        self.w.state = RECOVERY
        self.w._handle_gui_command('stop', ['stop'], 'stop')
        sent = self.recover()
        self.assertEqual(sent[-2:], [line, 'stop'])

    def test_stop_lost_in_dead_engine_is_repeated(self):
        self.go('go infinite')
        self.w._handle_gui_command('stop', ['stop'], 'stop')
        sent = self.recover()
        self.assertEqual(sent[-2:], ['go infinite', 'stop'])

    def test_new_go_forgets_old_stop_and_ponder_state(self):
        self.go('go ponder btime 60000 wtime 60000')
        self.w._handle_gui_command('stop', ['stop'], 'stop')
        self.w.state = IDLE
        self.go('go btime 60000 wtime 60000')
        sent = self.recover()
        self.assertNotIn('stop', sent)
        self.assertTrue(sent[-1].startswith('go btime'))

    def test_normal_go_resend_subtracts_elapsed(self):
        self.go('go btime 60000 wtime 60000 binc 10000 winc 10000')
        self.w.go_clock_start -= 5.0
        sent = self.recover()
        btime = int(sent[-1].split()[2])
        self.assertTrue(54000 <= btime <= 55000, sent[-1])


class SearchmovesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.engine = StubEngine()
        self.w = make_wrapper(str(self.root), self.engine)
        self.w._track_position('position startpos'.split())
        write_db(str(self.root / 'book' / '000_b_test.db'),
                 {board_sfen_main(self.w.board): ['2g2f none 100 10']})
        self.w.repo.refresh(str(self.root / 'book'))

    def test_plain_go_uses_book(self):
        self.w._handle_gui_command('go', ['go', 'depth', '15'], 'go depth 15')
        self.assertEqual(self.w.gui_lines[-1], 'bestmove 2g2f')
        self.assertEqual(self.engine.sent, [])

    def test_searchmoves_goes_to_engine(self):
        line = 'go depth 15 searchmoves 7g7f'
        self.w._handle_gui_command('go', line.split(), line)
        self.assertEqual(self.engine.sent, [line])
        self.assertEqual(self.w.gui_lines, [])
        self.assertEqual(self.w.state, SEARCH)

    def test_ponderhit_after_searchmoves_does_not_use_book(self):
        line = 'go ponder btime 1000 wtime 1000 searchmoves 7g7f'
        self.w._handle_gui_command('go', line.split(), line)
        self.w._handle_gui_command('ponderhit', ['ponderhit'], 'ponderhit')
        self.assertEqual(self.engine.sent, [line, 'ponderhit'])
        self.assertEqual(self.w.gui_lines, [])


if __name__ == '__main__':
    unittest.main()
