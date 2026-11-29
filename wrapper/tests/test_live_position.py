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


if __name__ == '__main__':
    unittest.main()
