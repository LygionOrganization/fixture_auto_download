"""1024x600 fixture Web UI. Run with --simulate for hardware-free development."""
import argparse
import hmac
import json
import mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import secrets
import threading
import time
from urllib.parse import urlsplit
import webbrowser

from fixture_service import FixtureError, FixtureService
from lan_tools import device_ips, import_pcb

ROOT = Path(__file__).resolve().parent


def make_server(service, host='127.0.0.1', port=8766):
    token = secrets.token_urlsafe(32)
    settings_sessions = {}
    auth_lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self, status, body, content_type='application/json; charset=utf-8'):
            data = json.dumps(body, ensure_ascii=False).encode('utf-8') if not isinstance(body, bytes) else body
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; frame-ancestors 'none'")
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == '/api/network':
                return self.respond(200, {'ips': device_ips()})
            if path == '/api/state':
                return self.respond(200, service.snapshot())
            if path == '/api/bootstrap':
                return self.respond(200, dict(token=token, state=service.snapshot(), models=service.models()))
            if path == '/api/models':
                return self.respond(200, dict(models=service.models()))
            if path == '/api/settings':
                with auth_lock:
                    valid = settings_sessions.get(self.headers.get('X-Settings-Token'), 0) > time.monotonic()
                return self.respond(200 if valid else 403, service.settings_snapshot() if valid else {'error': '请先输入设置密码'})
            files = {'/': 'index.html', '/app.js': 'app.js', '/styles.css': 'styles.css', '/favicon.svg': 'favicon.svg', '/feetech-logo.png': 'feetech-logo.png'}
            if path not in files:
                return self.respond(404, {'error': '页面不存在'})
            filename = ROOT / 'ui' / files[path]
            self.respond(200, filename.read_bytes(), (mimetypes.guess_type(str(filename))[0] or 'application/octet-stream') + '; charset=utf-8')

        def do_POST(self):
            # Trusted workshop LAN: file imports need no GUI/settings login.
            if urlsplit(self.path).path == '/api/pcb/import':
                try:
                    self.connection.settimeout(30)
                    length = int(self.headers.get('Content-Length', '0'))
                    if not 0 < length <= 8 * 1024 * 1024:
                        return self.respond(413, {'error': '请求为空或超过 8 MiB'})
                    body = json.loads(self.rfile.read(length))
                    if not isinstance(body, dict):
                        raise ValueError('请求格式无效')
                    result = import_pcb(service.root, body)
                    return self.respond(201 if result['status'] == 'created' else 200, result)
                except (ValueError, TypeError, UnicodeError) as exc:
                    return self.respond(400, {'error': str(exc)})
                except OSError as exc:
                    return self.respond(500, {'error': str(exc)})
            if not hmac.compare_digest(self.headers.get('X-Fixture-Token', ''), token):
                return self.respond(403, {'error': '页面连接已过期，请刷新'})
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 8192:
                    raise ValueError('请求长度无效')
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise ValueError('请求格式无效')
                path = urlsplit(self.path).path
                if path.startswith('/api/settings/'):
                    with auth_lock:
                        valid = settings_sessions.get(self.headers.get('X-Settings-Token'), 0) > time.monotonic()
                    if not valid:
                        return self.respond(403, {'error': '设置验证已过期，请重新点击设置输入密码'})
                    if path == '/api/settings/work-order':
                        service.set_work_order(body.get('work_order'))
                    elif path == '/api/settings/wifi':
                        service.wifi_action(body)
                    elif path == '/api/settings/reporting':
                        service.save_reporting(body)
                    elif path == '/api/settings/endurance':
                        service.start_endurance(body.get('cycles'))
                    elif path == '/api/settings/usb':
                        service.usb_setup(body.get('action'))
                    elif path == '/api/settings/calibration/begin':
                        service.calibration_begin(body.get('point'))
                    elif path == '/api/settings/calibration/jog':
                        service.calibration_jog(body.get('axis'), body.get('delta'))
                    elif path == '/api/settings/calibration/finish':
                        service.calibration_finish(body.get('save'))
                    else:
                        return self.respond(404, {'error': '接口不存在'})
                elif path == '/api/select':
                    service.select_model(body.get('model'))
                elif path == '/api/stop':
                    service.stop()
                elif path == '/api/start':
                    service.start_batch()
                elif path == '/api/initialize':
                    if body.get('confirmed') is not True:
                        raise FixtureError('请先确认归零校准')
                    service.initialize()
                elif path == '/api/mark':
                    service.mark(body.get('x'), body.get('y'))
                elif path == '/api/acknowledge':
                    service.acknowledge(body.get('alert_id'))
                elif path == '/api/acknowledge-work-order':
                    service.acknowledge_work_order(body.get('alert_id'))
                elif path == '/api/shutdown':
                    if body.get('confirmed') is not True:
                        raise FixtureError('请先确认关机')
                    service.shutdown()
                elif path == '/api/unlock':
                    password = body.get('password')
                    # Read the configured value on each unlock; never send it to the browser.
                    configured = json.loads((service.root / 'config.json').read_text(encoding='utf-8'))['password']
                    if not isinstance(password, str) or not hmac.compare_digest(password.encode(), str(configured).encode()):
                        return self.respond(403, {'error': '密码不正确，请重新输入'})
                    session = secrets.token_urlsafe(24)
                    with auth_lock:
                        now = time.monotonic()
                        for old in list(settings_sessions):
                            if settings_sessions[old] <= now:
                                del settings_sessions[old]
                        settings_sessions[session] = now + 600
                    return self.respond(200, {'settings_token': session})
                else:
                    return self.respond(404, {'error': '接口不存在'})
                return self.respond(200, {'ok': True, 'state': service.snapshot()})
            except (FixtureError, ValueError, KeyError, OSError) as exc:
                return self.respond(409, {'error': str(exc)})
            except Exception as exc:
                return self.respond(500, {'error': str(exc)})

    return ThreadingHTTPServer((host, port), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--simulate', action='store_true', help='模拟模式：不打开串口、不移动工装、不关机')
    parser.add_argument('--host', default='0.0.0.0')
    parser.add_argument('--port', type=int, default=8766)
    parser.add_argument('--no-browser', action='store_true')
    args = parser.parse_args()
    service = FixtureService(ROOT, simulate=args.simulate)
    server = make_server(service, args.host, args.port)
    service.uploader.start()
    if service.state['panel'] is not None:
        service.initialize()
    url = f'http://127.0.0.1:{args.port}'
    print(f"自动下载工装 GUI: {url}，{'模拟模式' if args.simulate else '真实硬件模式'}", flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        service.uploader.close()


if __name__ == '__main__':
    main()
