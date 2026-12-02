"""観戦用の局面の書き出し: 対局の局面だけを書く。読む側に開かれていても書ける。"""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
import live_position
from live_position import LivePosition

GAME_GO = 'go btime 60000 wtime 60000 byoyomi 1000'.split()
POS = 'position startpos moves 7g7f 3c3d'


class LivePositionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'live-position.json'
        self.logs = []
        self.live = LivePosition(str(self.path), self.logs.append)
        self.live.newgame('g1')

    def read(self):
        self.assertTrue(self.live.flush())
        return json.loads(self.path.read_text(encoding='utf-8'))['position'] if self.path.exists() else None

    def test_game_go_and_bestmove_are_written(self):
        self.live.set_position(POS)
        self.live.go(GAME_GO, 'g1')
        self.assertEqual(self.read(), POS)
        self.live.bestmove('bestmove 2g2f ponder 8c8d')
        self.assertEqual(self.read(), POS + ' 2g2f')
        self.assertEqual(json.loads(self.path.read_text(encoding='utf-8'))['game_id'], 'g1')

    def test_analysis_writes_nothing_even_when_stopped(self):
        # 検討: go infinite → stop で返る bestmove は「指した手」ではない
        self.live.set_position(POS)
        for go in ('go infinite', 'go mate infinite', 'go', 'go depth 20', 'go nodes 100000'):
            self.live.go(go.split(), 'g1')
            self.live.bestmove('bestmove 2g2f')
        self.assertIsNone(self.read())

    def test_analysis_after_a_game_move_does_not_overwrite(self):
        self.live.set_position(POS)
        self.live.go(GAME_GO, 'g1')
        self.live.bestmove('bestmove 2g2f')
        self.live.set_position('position startpos moves 5g5f')     # 対局後に別の局面を検討
        self.live.go('go infinite'.split(), 'g1')
        self.live.bestmove('bestmove 3c3d')
        self.assertEqual(self.read(), POS + ' 2g2f')

    def test_ponder_is_written_only_after_ponderhit(self):
        self.live.set_position(POS + ' 2g2f 8c8d')
        self.live.go(GAME_GO + ['ponder'], 'g1')
        self.live.bestmove('bestmove 2f2e')          # 外れて止めた先読みの残骸
        self.assertIsNone(self.read())
        self.live.go(GAME_GO + ['ponder'], 'g1')
        self.live.ponderhit()
        self.assertEqual(self.read(), POS + ' 2g2f 8c8d')
        self.live.bestmove('bestmove 2f2e')
        self.assertEqual(self.read(), POS + ' 2g2f 8c8d 2f2e')

    def test_resign_and_no_position_are_ignored(self):
        self.live.go(GAME_GO, 'g1')                  # position がまだ無い
        self.live.bestmove('bestmove 7g7f')
        self.assertIsNone(self.read())
        self.live.set_position(POS)
        self.live.go(GAME_GO, 'g1')
        self.live.bestmove('bestmove resign')
        self.assertEqual(self.read(), POS)

    @unittest.skipUnless(os.name == 'nt', '置き換えの拒否は Windows の共有の決まり')
    def test_write_succeeds_while_a_reader_holds_the_file_briefly(self):
        self.live.set_position(POS)
        self.live.go(GAME_GO, 'g1')
        self.assertEqual(self.read(), POS)
        handle = open(self.path, 'rb')               # 読む側が開いている間は os.replace が拒否される
        threading.Timer(0.4, handle.close).start()
        started = time.monotonic()
        self.live.bestmove('bestmove 2g2f')
        self.assertLess(time.monotonic() - started, 0.2)     # 呼び出し側 (USI の応答) は待たない
        self.assertEqual(self.read(), POS + ' 2g2f')         # 閉じられたら書ける
        self.assertEqual(self.logs, [])

    @unittest.skipUnless(os.name == 'nt', '置き換えの拒否は Windows の共有の決まり')
    def test_newer_position_replaces_a_stuck_write_and_failure_is_logged_once(self):
        old = (live_position.RETRY_INTERVAL, live_position.RETRY_COUNT)
        live_position.RETRY_INTERVAL, live_position.RETRY_COUNT = 0.01, 5
        self.addCleanup(lambda: setattr(live_position, 'RETRY_INTERVAL', old[0]) or setattr(live_position, 'RETRY_COUNT', old[1]))
        self.live.set_position(POS)
        self.live.go(GAME_GO, 'g1')
        self.assertEqual(self.read(), POS)
        with open(self.path, 'rb'):
            self.live.bestmove('bestmove 2g2f')
            self.assertTrue(self.live.flush())               # 粘っても書けない
            self.live.set_position(POS + ' 2g2f 8c8d')
            self.live.go(GAME_GO, 'g1')
            self.assertTrue(self.live.flush())
        self.assertEqual(len(self.logs), 1)                  # 失敗の記録は 1 回だけ
        self.live.bestmove('bestmove 2f2e')                  # 開放後は最新の局面が書ける
        self.assertEqual(self.read(), POS + ' 2g2f 8c8d 2f2e')

    # -- 自分が指した手の評価値・読み筋 (notes) -------------------------------

    def notes(self):
        self.assertTrue(self.live.flush())
        return json.loads(self.path.read_text(encoding='utf-8')).get('notes')

    def test_last_info_of_the_search_is_attached_to_the_move(self):
        self.live.set_position(POS)
        self.live.go(GAME_GO, 'g1')
        self.assertIsNone(self.notes())                      # 指す前は何も無い
        self.live.observe('info depth 10 score cp 30 pv 2g2f 8c8d')
        self.live.observe('info depth 12 seldepth 20 score cp 55 nodes 100 pv 2g2f 8c8d 2f2e')
        self.live.observe('info depth 12 multipv 2 score cp -9 pv 6i7h 8c8d')   # 2 位の候補は使わない
        self.live.observe('info string hello score cp 999 pv 1g1f')             # 文字の行は使わない
        self.live.observe('info nodes 200 nps 10 hashfull 3')                   # 読み筋の無い行は消さない
        self.live.bestmove('bestmove 2g2f ponder 8c8d')
        self.assertEqual(self.read(), POS + ' 2g2f')
        self.assertEqual(self.notes(), {'3': {'score': 'cp 55', 'last_cp': '55', 'pv': '2g2f 8c8d 2f2e'}})

    def test_notes_accumulate_per_game_and_do_not_leak_between_moves(self):
        self.live.set_position(POS)
        self.live.go(GAME_GO, 'g1')
        self.live.observe('info score mate 5 pv 2g2f 8c8d')
        self.live.bestmove('bestmove 2g2f')
        self.live.set_position(POS + ' 2g2f 8c8d')
        self.live.go(GAME_GO, 'g1')
        self.assertEqual(self.notes(), {'3': {'score': 'mate 5', 'pv': '2g2f 8c8d'}})   # 相手の手のあとも残る
        self.live.bestmove('bestmove 2f2e')                  # info が 1 行も無い手には付けない (前の手のものを使わない)
        self.assertEqual(self.notes(), {'3': {'score': 'mate 5', 'pv': '2g2f 8c8d'}})
        self.live.newgame('g2')
        self.live.set_position('position startpos')
        self.live.go(GAME_GO, 'g2')
        self.assertIsNone(self.notes())                      # 新しい対局には持ち越さない
        self.live.observe('info multipv 1 score cp 42 depth 3 pv 7g7f')
        self.live.bestmove('bestmove 7g7f')
        self.assertEqual(self.notes(), {'1': {'score': 'cp 42', 'last_cp': '42', 'pv': '7g7f'}})

    def test_ponder_info_is_used_only_after_ponderhit(self):
        self.live.set_position(POS + ' 2g2f 8c8d')
        self.live.go(GAME_GO + ['ponder'], 'g1')
        self.live.observe('info score cp 70 pv 2f2e 8d8e')
        self.live.bestmove('bestmove 2f2e')                  # 外れて止めた探索の残骸
        self.assertIsNone(self.read())
        self.live.set_position(POS + ' 2g2f 4c4d')
        self.live.go(GAME_GO + ['ponder'], 'g1')             # 新しい go で前の読み筋は捨てる
        self.live.ponderhit()
        self.live.bestmove('bestmove 2f2e')
        self.assertIsNone(self.notes())
        self.live.set_position(POS + ' 2g2f 4c4d 2f2e 8c8d')
        self.live.go(GAME_GO + ['ponder'], 'g1')
        self.live.observe('info score cp 80 pv 2e2d 2c2d')
        self.live.ponderhit()
        self.live.observe('info score cp 90 pv 2e2d 2c2d 2h2d')
        self.live.bestmove('bestmove 2e2d')
        self.assertEqual(self.notes(), {'7': {'score': 'cp 90', 'last_cp': '90', 'pv': '2e2d 2c2d 2h2d'}})

    def test_fields_missing_from_a_line_are_carried_within_the_search(self):
        # 詰みを読み切った行に cp は無い: 直前の cp を last_cp に残す (ShogiHome が floodgate へ送る値と同じ)
        self.live.set_position(POS)
        self.live.go(GAME_GO, 'g1')
        self.live.observe('info depth 8 score cp 3070 pv 2g2f 8c8d')
        self.live.observe('info depth 9 score mate 7 pv 2g2f 8c8d 2f2e')
        self.live.observe('info depth 10 score mate 7')              # 読み筋の無い行: 前の読み筋を持ち越す
        self.live.bestmove('bestmove 2g2f')
        self.assertEqual(self.notes(), {'3': {'score': 'mate 7', 'last_cp': '3070', 'pv': '2g2f 8c8d 2f2e'}})
        self.live.set_position(POS + ' 2g2f 8c8d')
        self.live.go(GAME_GO, 'g1')                                  # 次の探索には持ち越さない
        self.live.observe('info score mate 5 currmove 2f2e')         # pv が無ければ currmove
        self.live.bestmove('bestmove 2f2e')
        self.assertEqual(self.notes()['5'], {'score': 'mate 5', 'pv': '2f2e'})

    def test_analysis_and_odd_lines_leave_no_notes(self):
        self.live.set_position(POS)
        self.live.go(['go', 'infinite'], 'g1')
        self.live.observe('info score cp 10 pv 2g2f')
        self.live.bestmove('bestmove 2g2f')
        self.assertIsNone(self.read())
        self.live.go(GAME_GO, 'g1')
        for line in ('info', 'info pv', 'info score', 'info score cp', 'info pv resign', 'info score lowerbound pv',
                     'info pv 2g2f string Book_History_Return book=x', 'info pv ' + ' '.join(['5i5h', '5h5i'] * 40)):
            self.live.observe(line)
        self.live.bestmove('bestmove 2g2f')
        notes = self.notes()
        self.assertEqual(list(notes), ['3'])
        self.assertEqual(len(notes['3']['pv'].split()), live_position.PV_MAX)   # 長い読み筋は切る
        self.assertNotIn('score', notes['3'])


if __name__ == '__main__':
    unittest.main()
