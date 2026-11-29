"""Game PC -> existing Windows SSH receiver, with durable IDs and no blind resend."""
from contextlib import contextmanager
import hashlib, json, os, re, subprocess, time, uuid
from pathlib import Path
from replay import build_board

def atomic(path, record):
    temporary=path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
    temporary.write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding='utf-8')
    os.replace(temporary,path)

@contextmanager
def locked(path):
    import msvcrt
    with path.open('a+b') as stream:
        stream.seek(0);stream.write(b'0');stream.flush();stream.seek(0)
        msvcrt.locking(stream.fileno(),msvcrt.LK_NBLCK,1)
        try:yield
        finally:stream.seek(0);msvcrt.locking(stream.fileno(),msvcrt.LK_UNLCK,1)

def ssh_request(cfg, request):
    command=cfg['ssh_command']
    if not isinstance(command,list) or not command or not all(isinstance(x,str) for x in command):
        raise ValueError('ssh_command must be a fixed argument array')
    done=subprocess.run([os.path.expandvars(x) for x in command],
        input=json.dumps(request,ensure_ascii=True),text=True,encoding='utf-8',errors='replace',
        # Finish and journal a timeout before BookMinerLive's 30-second worker
        # deadline; otherwise it could kill us while the SSH child is pending.
        capture_output=True,timeout=25,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if done.returncode:raise RuntimeError((done.stderr or done.stdout)[-2000:])
    return json.loads(done.stdout)

def deliver_remote(event, transport=None):
    cfg=json.loads(Path(event['remote_config']).read_text(encoding='utf-8-sig'))
    if cfg.get('version')!=1:raise ValueError('Unsupported remote BookMiner config')
    if cfg.get('transport')=='shared_inbox':
        from shared_bookminer import deliver_shared
        return deliver_shared(event,cfg)
    ident=event['id']
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}',ident):raise ValueError('Invalid delivery id')
    board,_=build_board(event['command'].removeprefix('position '),None)
    if board.sfen()!=event['sfen']:raise ValueError('Full USI history and target SFEN differ')
    if event.get('source_command'):
        parent,_=build_board(event['source_command'].removeprefix('position '),None)
        if parent.sfen()!=board.sfen():raise ValueError('Candidate source history and target SFEN differ')
    folder=Path(event['journal_dir']);folder.mkdir(parents=True,exist_ok=True)
    path=folder/(ident+'.json')
    send=transport or (lambda request:ssh_request(cfg,request))
    with locked(folder/(ident+'.lock')):
        old=json.loads(path.read_text(encoding='utf-8-sig')) if path.exists() else {}
        if old.get('state')=='accepted':return old|{'reused':True}
        options={'book_extend_ply':6,'eval_limit':2000,'game_ply_limit':200,'worker_pool':'study'}|cfg.get('options',{})
        if options['worker_pool'] not in ('study','local'):raise ValueError('Invalid remote worker pool')
        if board.move_number>=options['game_ply_limit'] or board.is_game_over() or board.is_nyugyoku():
            record=event|{'state':'skipped','reason':'Existing ply/terminal boundary'}
            atomic(path,record);return record
        uncertain=old.get('state') in ('submitting','queued','received','submitted','unknown')
        request=({'protocol':1,'action':'result','id':ident,'wait_seconds':5} if uncertain else
                 {'protocol':1,'action':'enqueue','id':ident,'positions':[event['command']],
                  'options':options,'wait_seconds':5,'label':'KiriCadence '+event.get('trigger','book_exit')})
        suffix=', '+', '.join(k+'='+str(options[k]) for k in ('book_extend_ply','eval_limit','game_ply_limit','worker_pool'))
        payload=event['command']+suffix+'\n'
        expected=hashlib.sha256(payload.encode('utf-8')).hexdigest()
        record=(old or event)|{'state':'submitting' if not uncertain else old['state'],
            'updated_unix':time.time(),'input':payload.rstrip(),'sha256':expected,'remote_options':options}
        atomic(path,record)
        try:
            result=send(request)
            if result.get('state')=='accepted' and (result.get('count')!=1 or result.get('sha256')!=expected):
                raise ValueError('Remote accepted receipt content mismatch')
            state=result.get('state','unknown')
            if state=='not_found' or (not result.get('ok') and state!='not_submitted'):state='unknown'
            receipt=result.get('receipt',{})
            record.update(state=state,remote_result=result,receipt=receipt,updated_unix=time.time())
        except Exception as exc:
            record.update(state='unknown',reason=repr(exc),updated_unix=time.time())
        atomic(path,record)
        return record
