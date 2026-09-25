"""LAN tests use temporary folders and a local HTTP server; no hardware."""
import base64
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from lan_tools import device_ips, import_pcb
from ui_server import make_server


class LanTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def body(self, name='板卡.json', content=b'{"version": 1}'):
        return dict(name=name, content_base64=base64.b64encode(content).decode())

    def test_concurrent_import_never_overwrites(self):
        (self.root / 'pcb').mkdir()
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda i: import_pcb(self.root, self.body(content=json.dumps({'i': i}).encode())), range(20)))
        self.assertEqual(sum(r['status'] == 'created' for r in results), 1)
        saved = (self.root / 'pcb/板卡.json').read_bytes()
        self.assertEqual(import_pcb(self.root, self.body())['status'], 'skipped')
        self.assertEqual((self.root / 'pcb/板卡.json').read_bytes(), saved)
        self.assertEqual(len(list((self.root / 'pcb').iterdir())), 1)

    def test_invalid_files_leave_no_json(self):
        for name in ['../bad.json', 'a/b.json', 'a\\b.json', 'a.txt', 'C:bad.json']:
            with self.assertRaises(ValueError):
                import_pcb(self.root, self.body(name))
        for content in [b'broken', b'[]', b'']:
            with self.assertRaises(ValueError):
                import_pcb(self.root, self.body(content=content))
        self.assertEqual(list((self.root / 'pcb').glob('*.json')), [])

    def test_ips_without_default_route(self):
        with patch('lan_tools.sys.platform', 'linux'), patch('lan_tools.subprocess.check_output', return_value='127.0.0.1 192.168.2.4 192.168.2.4 10.0.0.8 fe80::1 169.254.2.1'):
            self.assertEqual(device_ips(), ['10.0.0.8', '192.168.2.4'])
        with patch('lan_tools.sys.platform', 'linux'), patch('lan_tools.subprocess.check_output', side_effect=OSError):
            self.assertEqual(device_ips(), [])

    def start_server(self, root=None, host='127.0.0.1', port=0):
        # Avoid reverse-DNS lookups for synthetic loopback addresses on Windows.
        with patch('socket.getfqdn', return_value='localhost'):
            server = make_server(SimpleNamespace(root=root or self.root), host=host, port=port)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        def stop():
            server.shutdown()
            thread.join()
            server.server_close()
        self.addCleanup(stop)
        return server.server_address[1]

    def test_http_import_and_error(self):
        port = self.start_server()
        url = f'http://127.0.0.1:{port}/api/pcb/import'
        for expected in [201, 200]:
            with urlopen(Request(url, data=json.dumps(self.body()).encode())) as response:
                self.assertEqual(response.status, expected)
                self.assertEqual(json.load(response)['directory'], str((self.root / 'pcb').resolve()))
        with self.assertRaises(HTTPError) as error:
            urlopen(Request(url, data=json.dumps(self.body('../bad.json')).encode()))
        self.assertEqual(error.exception.code, 400)
        error.exception.close()
        with patch('ui_server.device_ips', return_value=['192.168.2.4']):
            with urlopen(f'http://127.0.0.1:{port}/api/network') as response:
                self.assertEqual(json.load(response), {'ips': ['192.168.2.4']})

    @unittest.skipUnless(shutil.which('powershell.exe'), 'Windows PowerShell required')
    def test_multiple_windows_targets_and_failure_isolation(self):
        first, second = self.root / 'first', self.root / 'second'
        first.mkdir()
        second.mkdir()
        port = self.start_server(root=first)
        self.start_server(root=second, host='127.0.0.2', port=port)
        client = self.root / 'client'
        (client / 'pcb').mkdir(parents=True)
        shutil.copy(Path(__file__).parent / 'windows_pcb_sync/sync.ps1', client / 'sync.ps1')
        (client / 'ip.json').write_text(json.dumps({'ip': ['127.0.0.1', '127.0.0.2', '127.0.0.1'], 'port': port}))
        content = b'{"version": 42}'
        (client / 'pcb/board.json').write_bytes(content)
        command = ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(client / 'sync.ps1')]
        for expected in [b'Done. Added: 2, Skipped: 0, Failed: 0', b'Done. Added: 0, Skipped: 2, Failed: 0']:
            result = subprocess.run(command, capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertIn(expected, result.stdout)
        for root in [first, second]:
            self.assertEqual((root / 'pcb/board.json').read_bytes(), content)
        def fail_first(root, body):
            if root == first:
                raise OSError('Simulated device failure')
            return import_pcb(root, body)
        with patch('ui_server.import_pcb', side_effect=fail_first):
            result = subprocess.run(command, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 1)
        self.assertIn(b'Done. Added: 0, Skipped: 1, Failed: 1', result.stdout)

    @unittest.skipUnless(shutil.which('powershell.exe'), 'Windows PowerShell required')
    def test_thirty_devices_and_offline_report(self):
        addresses = []
        roots = []
        port = 0
        for index in range(1, 31):
            root = self.root / f'device-{index}'
            root.mkdir()
            address = f'127.0.0.{index}'
            port = self.start_server(root=root, host=address, port=port)
            addresses.append(address)
            roots.append(root)
        client = self.root / 'client'
        (client / 'pcb').mkdir(parents=True)
        shutil.copy(Path(__file__).parent / 'windows_pcb_sync/sync.ps1', client / 'sync.ps1')
        (client / 'ip.json').write_text(json.dumps({'ip': ['127.0.0.250'] + addresses,
                                                  'port': port, 'connect_timeout_seconds': 1}))
        (client / 'pcb/board.json').write_text('{"version": 42}')
        command = ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(client / 'sync.ps1')]
        result = subprocess.run(command, capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 1, result.stdout)
        report = json.loads((client / 'sync-result.json').read_text(encoding='utf-8-sig'))
        self.assertEqual(len(report['devices']), 31)
        self.assertEqual(report['devices'][0]['status'], 'offline')
        self.assertEqual(report['devices'][0]['unprocessed'], 1)
        self.assertTrue(all(device['status'] == 'complete' and device['added'] == 1
                            for device in report['devices'][1:]))
        self.assertTrue(all((root / 'pcb/board.json').is_file() for root in roots))

    @unittest.skipUnless(shutil.which('powershell.exe'), 'Windows PowerShell required')
    def test_disconnect_defers_remaining_files_and_continues(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        class Disconnect(BaseHTTPRequestHandler):
            def do_POST(self):
                self.connection.shutdown(2)
                self.connection.close()
            def log_message(self, *args):
                pass
        broken = ThreadingHTTPServer(('127.0.0.1', 0), Disconnect)
        threading.Thread(target=broken.serve_forever, daemon=True).start()
        self.addCleanup(broken.server_close)
        self.addCleanup(broken.shutdown)
        port = broken.server_address[1]
        self.start_server(host='127.0.0.2', port=port)
        client = self.root / 'client'
        (client / 'pcb').mkdir(parents=True)
        shutil.copy(Path(__file__).parent / 'windows_pcb_sync/sync.ps1', client / 'sync.ps1')
        (client / 'ip.json').write_text(json.dumps({'ip': ['127.0.0.1', '127.0.0.2'], 'port': port}))
        for name in ['a', 'b']:
            (client / f'pcb/{name}.json').write_text('{}')
        result = subprocess.run(['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass',
                                 '-File', str(client / 'sync.ps1')], capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 1, result.stdout)
        report = json.loads((client / 'sync-result.json').read_text(encoding='utf-8-sig'))
        self.assertEqual(report['devices'][0]['failed'], 1)
        self.assertEqual(report['devices'][0]['unprocessed'], 1)
        self.assertEqual(report['devices'][1]['added'], 2)

    @unittest.skipUnless(shutil.which('powershell.exe'), 'Windows PowerShell required')
    def test_real_windows_client_twice(self):
        port = self.start_server()
        client = self.root / 'client'
        (client / 'pcb').mkdir(parents=True)
        shutil.copy(Path(__file__).parent / 'windows_pcb_sync/sync.ps1', client / 'sync.ps1')
        (client / 'ip.json').write_text(json.dumps({'ip': '127.0.0.1', 'port': port}))
        content = b'{"version": 42}'
        (client / 'pcb/中文板.json').write_bytes(content)
        command = ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(client / 'sync.ps1')]
        for expected in ['Added: 1, Skipped: 0', 'Added: 0, Skipped: 1']:
            result = subprocess.run(command, capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout)
            self.assertIn(expected.encode(), result.stdout)
        self.assertEqual((self.root / 'pcb/中文板.json').read_bytes(), content)
        (client / 'pcb/broken.json').write_text('invalid')
        result = subprocess.run(command, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 1)
        self.assertFalse((self.root / 'pcb/broken.json').exists())


if __name__ == '__main__':
    unittest.main()
