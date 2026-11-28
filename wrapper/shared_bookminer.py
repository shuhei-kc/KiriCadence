"""X3 -> UM790ProのBookMiner GUI受付箱 (YOSC/runtime/gui/control) へ共有フォルダ経由で投入。

UM790Pro上のKiriCadenceが bookminer_live.deliver() で行う投入と同じものを、
SMB越しに行う (SSHのremote-bookminer経路は使わない)。

- ID は bookminer_live と同じ kc-live-<局面sha>。両機で同じ局面に当たっても
  受付箱の results/ を共有するので二重投入にならない。
- 入力行は「全USI手順, book_extend_ply=6, eval_limit=2000, game_ply_limit=200」
  に settings/input-routing.json の game_worker_pool (= 対局専用枠 study) を付ける。
- GUIの生存はPIDでは見られない (別PC) ので、gui-status.json の updated_unix が
  進んでいるか (心拍) で判定する。時計のずれに依存しない。
- 停止中のGUIを起動しない。送信済みかもしれない入力を自動再送しない。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid
from pathlib import Path

from replay import build_board

UNCERTAIN = ('submitting', 'queued', 'received', 'submitted', 'unknown')
TERMINAL = ('accepted', 'rejected', 'expired', 'unknown')


def _read(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return default


def _atomic_bytes(path: Path, data: bytes) -> None:
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    temporary.write_bytes(data)
    os.replace(temporary, path)


def _normalize(command: str) -> str:
    """gui_workflow.decode と同じ正規化 (全手順を保持)。"""
    text = command.strip().removeprefix('position ').split(',')[0].strip()
    return 'position ' + text


def _gui_heartbeat(work: Path, wait: float):
    """心拍が進めば最新のstatusを返す。進まなければ None。"""
    first = _read(work / 'gui-status.json', {}) or {}
    start = first.get('updated_unix')
    until = time.monotonic() + wait
    while time.monotonic() < until:
        time.sleep(0.5)
        status = _read(work / 'gui-status.json', {}) or {}
        if start is not None and status.get('updated_unix') not in (None, start):
            return status
    return None


def _pool_suffix(work: Path) -> str:
    cfg = _read(work / 'settings' / 'input-routing.json')
    if not cfg:
        return ''
    pool = cfg.get('game_worker_pool', 'local')
    if pool not in ('local', 'study'):
        raise ValueError('Invalid game worker pool')
    return ', worker_pool=' + pool


def _map_remote_path(path: str, cfg: dict) -> Path:
    remote_root = cfg.get('remote_root', '').rstrip('\\/')
    share_root = cfg.get('share_root', '').rstrip('\\/')
    if remote_root and path.lower().startswith(remote_root.lower()):
        return Path(share_root + path[len(remote_root):])
    return Path(path)


def deliver_shared(event: dict, cfg: dict) -> dict:
    work = Path(cfg.get('work') or event['work'])
    ident = event['id']
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', ident):
        raise ValueError('Invalid delivery id')
    command = _normalize(event['command'])
    board, _ = build_board(command.removeprefix('position '), None)
    if board.sfen() != event['sfen']:
        raise ValueError('Position history and SFEN differ')
    if event.get('source_command'):
        origin, _ = build_board(_normalize(event['source_command']).removeprefix('position '), None)
        if origin.sfen() != board.sfen():
            raise ValueError('Candidate origin history and SFEN differ')

    folder = Path(event['journal_dir'])
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (ident + '.json')
    from remote_bookminer import locked
    with locked(folder / (ident + '.lock')):
        old = _read(path, {}) or {}

        def save(state, **fields):
            record = (old or event) | {'state': state, 'updated_unix': time.time(),
                                       'transport': 'shared_inbox'} | fields
            _atomic_bytes(path, (json.dumps(record, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))
            return record

        control = work / 'control'
        if not (control / 'inbox').is_dir() or not (control / 'results').is_dir():
            return save('not_submitted', reason=f'Shared GUI inbox not reachable: {control}')
        existing = _read(control / 'results' / (ident + '.json'))
        if existing:
            return save(existing.get('state', 'unknown'), receipt=existing, reused=True)
        for name in ('inbox', 'processing'):
            if (control / name / (ident + '.json')).exists():
                return save('queued', reused=True)
        if old.get('state') in UNCERTAIN + ('accepted',):
            return save('unknown', reason='Previous possible delivery has no receipt; do not resend')

        limit = int(cfg.get('game_ply_limit', 200))
        if board.move_number >= limit or board.is_game_over() or board.is_nyugyoku():
            return save('skipped', reason='Existing native 200-ply/terminal boundary')
        status = _gui_heartbeat(work, float(cfg.get('heartbeat_wait_seconds', 6)))
        if status is None or not status.get('running') or status.get('closing'):
            return save('not_submitted', reason='GUI stopped/unavailable/closing (heartbeat); never start it')

        row = (command + f", book_extend_ply={int(cfg.get('book_extend_ply', 6))}"
               f", eval_limit={int(cfg.get('eval_limit', 2000))}, game_ply_limit={limit}"
               + _pool_suffix(work))
        payload = (row + '\n').encode('utf-8')
        digest = hashlib.sha256(payload).hexdigest()
        frozen = folder / (ident + '.txt')
        _atomic_bytes(frozen, payload)
        save('submitting', input=row, sha256=digest, miner_pid=status.get('miner_pid'))

        now = time.time()
        request = {'id': ident, 'action': 'enqueue', 'created_unix': now,
                   'expires_unix': now + 300, 'sha256': digest, 'count': 1,
                   'source_file': 'X3:' + str(frozen)}
        _atomic_bytes(control / 'payloads' / (ident + '.txt'), payload)
        _atomic_bytes(control / 'inbox' / (ident + '.json'),
                      json.dumps(request, ensure_ascii=False).encode('utf-8'))

        receipt = {'id': ident, 'state': 'queued'}
        until = time.monotonic() + float(cfg.get('receipt_wait_seconds', 20))
        while receipt.get('state') not in TERMINAL and time.monotonic() < until:
            time.sleep(0.2)
            receipt = _read(control / 'results' / (ident + '.json')) or receipt
        if receipt.get('state') == 'accepted':
            try:
                same = _map_remote_path(receipt['path'], cfg).read_text(encoding='utf-8-sig') == payload.decode()
            except (OSError, KeyError):
                same = False
            if receipt.get('count') != 1 or receipt.get('sha256') != digest or not same:
                return save('unknown', receipt=receipt, reason='Receipt content mismatch; do not resend')
        return save(receipt.get('state', 'queued'), input=row, sha256=digest, receipt=receipt)
