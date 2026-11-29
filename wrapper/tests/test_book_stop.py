"""定跡停止局面 (BookStopFile): 一度到達した対局では、以後定跡を使わない。"""
import json
import sys
import tempfile
import unittest
from collections import Counter
from dataclasses import replace
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
import config as config_mod
from book_repo import board_sfen_main
from book_stop import BookStops, position_sfen_main, read_book_stops
from test_units import make_wrapper, write_db, StubEngine

AFTER_76 = 'lnsgkgsnl/1r5b1/ppppppppp/9/9/2P6/PP1PPPPPP/1B5R1/LNSGKGSNL w -'


class ParseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'book-stop.txt'

    def write(self, text):
        self.path.write_text(text, encoding='utf-8')
        return str(self.path)

    def test_position_forms(self):
        self.assertEqual(position_sfen_main('position startpos moves 7g7f'), AFTER_76)
        self.assertEqual(position_sfen_main('startpos moves 7g7f'), AFTER_76)
        self.assertEqual(position_sfen_main(f'position sfen {AFTER_76} 2'), AFTER_76)
        # 手数は見ない
        self.assertEqual(position_sfen_main(f'sfen {AFTER_76} 40'), AFTER_76)

    def test_file_sides_comments_and_default(self):
        stops = read_book_stops(self.write(
            '# 見出し\n'
            'w position startpos moves 7g7f   # 後手番のときだけ\n'
            '\n'
            'B startpos moves 7g7f 3c3d\n'
            'position startpos moves 2g2f\n'))
        self.assertEqual([(s, n) for s, _, n in stops], [('w', 2), ('b', 4), ('x', 5)])
        self.assertEqual(stops[0][1], AFTER_76)

    def test_bad_lines_are_errors_not_silently_dropped(self):
        for text in ('w position startpos moves 7g7g\n',      # 指せない手
                     'w position sfen 9/9/9 b - 1\n',          # 不正なSFEN
                     'w hello\n',                              # 形式違い
                     'w position startpos 7g7f\n'):            # moves が無い
            with self.assertRaises(ValueError):
                read_book_stops(self.write(text))

    def test_reload_keeps_previous_when_unreadable_or_invalid(self):
        logs = []
        stops = BookStops(logs.append)
        stops.load(self.write('w position startpos moves 7g7f\n'))
        self.assertEqual(len(stops.stops), 1)
        stops.load(self.write('w position startpos moves 7g7g\n'))   # 書き損じ
        self.assertEqual(len(stops.stops), 1)
        self.assertIn('維持', logs[-1])
        stops.load(str(self.path) + '.missing')                      # 読めない
        self.assertEqual(len(stops.stops), 1)
        stops.load('')                                               # 設定から外した
        self.assertEqual(stops.stops, ())

    def test_reached_by_side_and_history(self):
        stops = BookStops()
        stops.load(self.write('w position startpos moves 7g7f\n'))
        counts = Counter({AFTER_76: 1})
        self.assertEqual(stops.reached('w', counts), 1)
        self.assertIsNone(stops.reached('b', counts))
        self.assertIsNone(stops.reached('w', Counter()))


class WrapperTests(unittest.TestCase):
    """実物の Wrapper と定跡ファイルで、採用が止まること・戻ることを確かめる。"""
    # 後手番 (自分) の局面を 2 つ: 1手目の後と 3手目の後
    FIRST = '7g7f'
    LATER = '7g7f 3c3d 2g2f'

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.w = make_wrapper(str(self.root), StubEngine())
        rows = {}
        for route, move in ((self.FIRST, '3c3d'), (self.LATER, '8c8d')):
            self.track(route)
            rows[board_sfen_main(self.w.board)] = [f'{move} none 100 10']
        write_db(str(self.root / 'book' / '000_w_test.db'), rows)
        self.w.repo.refresh(str(self.root / 'book'))
        self.stop_file = self.root / 'book-stop.txt'

    def track(self, route):
        self.w._track_position(('position startpos moves ' + route).split())
        self.assertTrue(self.w.tracking_ok)

    def stop(self, text):
        self.stop_file.write_text(text, encoding='utf-8')
        self.w.book_stops.load(str(self.stop_file))

    def records(self):
        return [json.loads(s) for s in (self.root / 'logs/decisions.jsonl')
                .read_text(encoding='utf-8').splitlines()]

    def test_without_stop_file_book_is_used(self):
        self.track(self.LATER)
        self.assertEqual(self.w._book_decision()[1], '8c8d')

    def test_stops_at_the_position_and_for_the_rest_of_the_game(self):
        self.stop('w position startpos moves ' + self.FIRST + '\n')
        self.track(self.FIRST)                       # 停止局面そのもの (自分の手番)
        self.assertIsNone(self.w._book_decision())
        self.assertEqual(self.w._book_probe_state, 'skip')   # 定跡離脱として数えない
        self.assertEqual(self.records()[-1]['reason'], 'book_stop')
        self.track(self.LATER)                       # 同じ対局の先。定跡にある局面でも使わない
        self.assertIsNone(self.w._book_decision())
        self.assertEqual(self.w._book_probe_state, 'skip')

    def test_position_on_the_opponents_turn_also_counts(self):
        # 停止局面が相手の手番 (自分が指した直後) でも、手順に現れていれば止まる
        self.stop('w position startpos moves 7g7f 3c3d\n')
        self.track(self.LATER)
        self.assertIsNone(self.w._book_decision())

    def test_other_side_and_other_games_are_not_affected(self):
        self.stop('b position startpos moves ' + self.FIRST + '\n')   # 先手番のときだけ
        self.track(self.LATER)
        self.assertEqual(self.w._book_decision()[1], '8c8d')
        self.stop('w position startpos moves 2g2f\n')                 # この対局に現れない局面
        self.assertEqual(self.w._book_decision()[1], '8c8d')

    def test_transposition_reaches_the_same_position(self):
        # 手順が違っても同じ局面なら到達
        self.stop('w position startpos moves 2g2f 3c3d 7g7f\n')
        self.track(self.LATER)
        self.assertIsNone(self.w._book_decision())

    def test_config_key_is_reloaded_at_newgame(self):
        self.stop_file.write_text('w position startpos moves ' + self.FIRST + '\n', encoding='utf-8')
        path = Path(self.w.config.config_path)
        path.write_text(path.read_text(encoding='utf-8') + f'BookStopFile {self.stop_file}\n', encoding='utf-8')
        cfg, warnings = config_mod.reload_book_settings(self.w.config)
        self.assertEqual(warnings, [])
        self.assertEqual(cfg.book_stop_file, str(self.stop_file))
        self.w._handle_gui_command('usinewgame', ['usinewgame'], 'usinewgame')
        self.assertEqual(len(self.w.book_stops.stops), 1)
        self.track(self.LATER)
        self.assertIsNone(self.w._book_decision())


if __name__ == '__main__':
    unittest.main()
