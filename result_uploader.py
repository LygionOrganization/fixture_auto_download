"""Durable, idempotent upload queue. Network work never runs on the motion thread."""
import ipaddress
import json
import sqlite3
import threading
from datetime import datetime, timezone
from urllib.request import Request, build_opener, ProxyHandler
from uuid import uuid4
from contextlib import contextmanager


def validate_reporting(values):
    sn = values.get('fixture_sn', '')
    host = values.get('server_ip', '')
    port = values.get('server_port', 6780)
    if not isinstance(sn, str) or not sn.strip() or len(sn) > 128:
        raise ValueError('请填写本机 SN（1～128 个字符）')
    if not isinstance(host, str):
        raise ValueError('服务器 IP 无效')
    try:
        ipaddress.ip_address(host)
    except ValueError:
        raise ValueError('请填写有效的服务器 IPv4 或 IPv6 地址') from None
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError('端口必须为 1～65535 的整数')
    return dict(fixture_sn=sn.strip(), server_ip=host, server_port=port)


class ResultUploader:
    def __init__(self, root, config_provider, simulate=False):
        self.path = root / 'upload_queue.sqlite3'
        self.config_provider = config_provider
        self.simulate = simulate
        self.lock = threading.RLock()
        self.wake = threading.Event()
        self.closed = threading.Event()
        self.thread = None
        self.message = '模拟模式，不上传生产数据' if simulate else '等待完整拼版结果'
        if not simulate:
            with self.connect() as db:
                db.execute('CREATE TABLE IF NOT EXISTS queue (id TEXT PRIMARY KEY, payload TEXT NOT NULL)')

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    def start(self):
        if not self.simulate and self.thread is None:
            self.thread = threading.Thread(target=self._worker, daemon=True, name='result-upload')
            self.thread.start()

    def close(self):
        self.closed.set()
        self.wake.set()
        if self.thread:
            self.thread.join(timeout=12)

    def snapshot(self):
        with self.lock:
            pending = 0
            if not self.simulate:
                with self.connect() as db:
                    pending = db.execute('SELECT count(*) FROM queue').fetchone()[0]
            return dict(pending=pending, message=self.message)

    def enqueue(self, model, failed, total, run_kind='production', *, work_order=''):
        if self.simulate or not work_order:
            return
        config = self.config_provider()
        # Preserve the originating machine identity, even if settings change later.
        sn = config.get('fixture_sn', '').strip()
        if not sn:
            raise ValueError('未配置本机 SN，无法保存上传结果')
        payload = dict(batch_id=str(uuid4()), fixture_sn=sn, pcb_json=model + '.json',
                       completed_at=datetime.now(timezone.utc).isoformat(timespec='seconds'),
                       failure_rate=round(failed / total * 100, 6), failed_count=failed,
                       total_count=total, run_kind=run_kind, work_order=work_order)
        with self.lock, self.connect() as db:
            db.execute('INSERT INTO queue VALUES (?, ?)', (payload['batch_id'], json.dumps(payload, ensure_ascii=False)))
            self.message = '结果已保存，等待上传'
        self.wake.set()

    def flush_once(self):
        with self.connect() as db:
            row = db.execute('SELECT id, payload FROM queue ORDER BY rowid LIMIT 1').fetchone()
        if not row:
            return False
        config = validate_reporting(self.config_provider())
        host = config['server_ip']
        if ':' in host:
            host = '[' + host + ']'
        url = f"http://{host}:{config['server_port']}/api/download-results"
        request = Request(url, data=row[1].encode('utf-8'), headers={'Content-Type': 'application/json'}, method='POST')
        # Factory LAN connections must not inherit a desktop proxy.
        with build_opener(ProxyHandler({})).open(request, timeout=8) as response:
            result = json.loads(response.read(65536))
        if result.get('success') is not True or result.get('batch_id') != row[0]:
            raise ValueError('服务器未确认本批结果')
        with self.lock, self.connect() as db:
            db.execute('DELETE FROM queue WHERE id = ?', (row[0],))
            self.message = '结果上传成功'
        return True

    def _worker(self):
        while not self.closed.is_set():
            self.wake.clear()
            try:
                while not self.closed.is_set() and self.flush_once():
                    pass
            except Exception as exc:
                with self.lock:
                    self.message = f'待补传：{exc}'
            self.wake.wait(30)
