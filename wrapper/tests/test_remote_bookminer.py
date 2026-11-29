import hashlib,json,sys,tempfile,unittest
from pathlib import Path
from dataclasses import replace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from remote_bookminer import deliver_remote
from replay import build_board
from config import load_config,reload_book_settings
from test_units import make_wrapper,StubEngine

class RemoteDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.config=self.root/'remote.json'
        self.config.write_text(json.dumps({'version':1,'ssh_command':['ssh','server']}))
        command='position startpos moves 7g7f 3c3d'
        board,_=build_board(command.removeprefix('position '),None)
        self.event={'id':'kc-live-remote-test','command':command,'sfen':board.sfen(),
            'journal_dir':str(self.root/'journal'),'remote_config':str(self.config),'trigger':'book_exit'}
    def accepted(self,request):
        row=request['positions'][0]+', book_extend_ply=6, eval_limit=2000, game_ply_limit=200, worker_pool=study\n'
        return {'ok':True,'state':'accepted','count':1,'sha256':hashlib.sha256(row.encode()).hexdigest(),
            'receipt':{'job_id':42}}
    def test_full_history_game_pool_and_durable_acceptance(self):
        calls=[]
        def send(request):calls.append(request);return self.accepted(request)
        one=deliver_remote(self.event,send);two=deliver_remote(self.event,send)
        self.assertEqual(one['state'],'accepted');self.assertTrue(two['reused'])
        self.assertEqual(len(calls),1)
        self.assertEqual(calls[0]['positions'],[self.event['command']])
        self.assertEqual(calls[0]['options']['worker_pool'],'study')
    def test_unknown_only_queries_same_id_never_reenqueues(self):
        calls=[]
        def send(request):
            calls.append(request)
            if len(calls)==1:raise TimeoutError('connection lost')
            return {'ok':True,'state':'not_found'}
        self.assertEqual(deliver_remote(self.event,send)['state'],'unknown')
        self.assertEqual(deliver_remote(self.event,send)['state'],'unknown')
        self.assertEqual([r['action'] for r in calls],['enqueue','result'])
        self.assertEqual(calls[0]['id'],calls[1]['id'])
    def test_stopped_receiver_can_later_accept_same_request_id(self):
        calls=[]
        def send(request):
            calls.append(request)
            return {'ok':False,'state':'not_submitted','error_code':'gui_unavailable'} if len(calls)==1 else self.accepted(request)
        self.assertEqual(deliver_remote(self.event,send)['state'],'not_submitted')
        self.assertEqual(deliver_remote(self.event,send)['state'],'accepted')
        self.assertEqual(calls[0]['id'],calls[1]['id'])
    def test_bad_history_or_receipt_never_claims_acceptance(self):
        bad=self.event|{'command':'position startpos'}
        with self.assertRaises(ValueError):deliver_remote(bad,lambda r:self.fail('must not send'))
        result=deliver_remote(self.event,lambda r:{'ok':True,'state':'accepted','count':1,'sha256':'wrong'})
        self.assertEqual(result['state'],'unknown')
    def test_remote_config_reload_and_engine_options_left_to_engine(self):
        path=self.root/'config.txt'
        path.write_text('EngineThreads 1\nEngineHash 64\nEngineOptionsFile x.txt\nBookMinerRemoteConfig remote.json\n')
        cfg,warnings=load_config(str(path))
        # 廃止キーは起動を止めず、移し先つきで警告する
        self.assertEqual(sum('engine_options.txt' in w for w in warnings),3)
        self.assertFalse(hasattr(cfg,'engine_threads'))
        self.assertEqual(cfg.bookminer_remote_config,str(self.config))
        path.write_text('BookMinerRemoteConfig\n')
        cfg,_=reload_book_settings(cfg);self.assertEqual(cfg.bookminer_remote_config,'')
        (self.root/'wrapper').mkdir()
        w=make_wrapper(str(self.root/'wrapper'),StubEngine())
        # GUI の setoption はそのままエンジンへ渡す (固定はエンジン側の仕事)
        w._handle_setoption('setoption name Threads value 4'.split(),'setoption name Threads value 4')
        self.assertEqual(w.engine.sent[-1],'setoption name Threads value 4')
        self.assertEqual(w.option_journal['Threads'],'setoption name Threads value 4')
        w._handle_engine_line('info string engine option override. name = Threads , value = 1')
        w._handle_engine_line('info string engine option override. name = Threads , value = 1')
        self.assertEqual(len(w._engine_option_notes),1)

if __name__=='__main__':unittest.main()
