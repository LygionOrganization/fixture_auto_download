"""Hardware-free browser and real HTTP end-to-end check, using temporary storage."""
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from urllib.request import urlopen, Request

from playwright.sync_api import sync_playwright, expect
from fixture_service import FixtureService
from result_uploader import ResultUploader
from ui_server import make_server

ROOT = Path(__file__).resolve().parent
SERVER = ROOT.parent / 'factory_fixture' / 'fixture_server'


def verify():
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        config = json.loads((ROOT / 'config.json').read_text(encoding='utf-8'))
        config.update(fixture_sn='E2E-001', server_ip='127.0.0.1')
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0)); config['server_port'] = sock.getsockname()[1]
        (root / 'config.json').write_text(json.dumps(config), encoding='utf-8')
        shutil.copytree(ROOT / 'pcb', root / 'pcb')
        env = dict(os.environ, DATA_DIR=str(root / 'server-data'), LOG_DIR=str(root / 'server-logs'),
                   HOST='127.0.0.1', PORT=str(config['server_port']),
                   DEFAULT_ADMIN_USERNAME='e2e', DEFAULT_ADMIN_PASSWORD='test-password')
        process = subprocess.Popen([str(SERVER / '.venv/Scripts/python.exe'), str(SERVER / 'run.py')],
                                   cwd=SERVER, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        service = FixtureService(root, simulate=True)
        http = make_server(service, port=0)
        threading.Thread(target=http.serve_forever, daemon=True).start()
        service.initialize()
        try:
            server_url = f"http://127.0.0.1:{config['server_port']}"
            deadline=time.monotonic()+15
            while True:
                try:
                    with urlopen(server_url+'/api/download-results',timeout=1):break
                except OSError:
                    if time.monotonic()>deadline:raise
                    time.sleep(.1)
            uploader = ResultUploader(root, lambda:config)
            uploader.enqueue('pcb_2607',2,40,work_order='GCP26082702')
            with uploader.connect() as db:
                queued = db.execute('SELECT payload FROM queue').fetchone()[0]
            assert uploader.flush_once()
            # Simulate a lost acknowledgement: same payload reaches the server again.
            with urlopen(Request(server_url+'/api/download-results', data=queued.encode(), headers={'Content-Type':'application/json'})) as response:
                assert json.load(response)['duplicate'] is True
            with sync_playwright() as p:
                browser=p.chromium.launch(channel='msedge',headless=True)
                page=browser.new_page(viewport={'width':1024,'height':600})
                errors=[];page.on('pageerror',lambda error:errors.append(str(error)))
                page.goto(f'http://127.0.0.1:{http.server_address[1]}')
                page.locator('#dismiss-work-order').click()
                expect(page.locator('#phase-title')).to_have_text('准备就绪')
                assert page.locator('.brand-logo').evaluate('(el)=>el.complete && el.naturalWidth>0')
                page.screenshot(path=str(ROOT/'ui/preview-feetech.png'))
                page.locator('#settings-btn').click();page.locator('#password-input').fill(config['password']);page.locator('#unlock-btn').click()
                page.locator('#network-open').click()
                expect(page.locator('#wifi-list button')).to_have_count(2)
                page.locator('#wifi-list button').first.click();page.locator('#wifi-password').click()
                expect(page.locator('#touch-dialog')).to_be_visible()
                page.get_by_role('button',name='a',exact=True).click();page.get_by_role('button',name='1',exact=True).click()
                page.screenshot(path=str(ROOT/'ui/preview-touch-keyboard.png'))
                page.locator('#touch-done').click();expect(page.locator('#wifi-password')).to_have_value('a1')
                page.locator('#wifi-connect').click();expect(page.locator('#wifi-status')).to_contain_text('已连接')
                expect(page.locator('#wifi-password')).to_have_value('')
                page.locator('#report-sn').fill('TOUCH-SAVED');page.locator('#report-save').click()
                expect(page.locator('#toast')).to_have_text('服务器配置已保存')
                assert json.loads((root/'config.json').read_text(encoding='utf-8'))['fixture_sn']=='TOUCH-SAVED'
                page.screenshot(path=str(ROOT/'ui/preview-wifi-reporting.png'))
                for selector in ['#wifi-connect','#report-save','#network-dialog .close']:
                    box=page.locator(selector).bounding_box();assert box['y']>=0 and box['y']+box['height']<=600
                page.request.post(server_url+'/api/auth/login',data={'username':'e2e','password':'test-password'})
                page.goto(server_url);page.locator('[data-tab="downloads"]').click();page.locator('#download-search').click()
                expect(page.locator('#download-rows tr')).to_have_count(1)
                expect(page.locator('#download-rows')).to_contain_text('5.00%')
                expect(page.locator('#download-rows')).to_contain_text('GCP26082702')
                page.locator('#download-work-order').fill('SCE26091801');page.locator('#download-search').click()
                expect(page.locator('#download-summary')).to_contain_text('共 0 条')
                page.locator('#download-work-order').fill('GCP26082702');page.locator('#download-search').click()
                expect(page.locator('#download-rows tr')).to_have_count(1)
                page.locator('#download-sn').fill('missing');page.locator('#download-search').click()
                expect(page.locator('#download-summary')).to_contain_text('共 0 条')
                page.locator('#download-sn').fill('E2E-001');page.locator('#download-search').click()
                expect(page.locator('#download-rows tr')).to_have_count(1)
                page.screenshot(path=str(ROOT/'ui/preview-server-downloads.png'),full_page=True)
                assert not errors,errors
                browser.close()
        finally:
            http.shutdown();http.server_close()
            process.terminate();process.wait(timeout=10)
    print('PASS: real HTTP upload + duplicate retry, logo, touch keyboard, Wi-Fi simulation, saved settings, server query UI')


if __name__ == '__main__':verify()
