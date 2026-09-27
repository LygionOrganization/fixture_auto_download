"""Two-browser administrator/operator check, using fake hardware and a temp queue."""
import json
from pathlib import Path
import shutil
import tempfile
import threading

from playwright.sync_api import sync_playwright, expect
from fixture_service import FixtureService
from test_gui import FakeFixture
from ui_server import make_server

ROOT=Path(__file__).resolve().parent


def verify():
    with tempfile.TemporaryDirectory() as folder:
        root=Path(folder)
        cfg=json.loads((ROOT/'config.json').read_text(encoding='utf-8'))
        cfg.update(fixture_sn='D01',server_ip='127.0.0.1',server_port=6780)
        (root/'config.json').write_text(json.dumps(cfg),encoding='utf-8')
        shutil.copytree(ROOT/'pcb',root/'pcb')
        panel_path=root/'pcb'/f"{cfg['last_selected_pcb_model']}.json"
        panel=json.loads(panel_path.read_text(encoding='utf-8'));panel['pcb_count_x_y']=[2,1]
        panel_path.write_text(json.dumps(panel),encoding='utf-8')
        hardware=FakeFixture();release=threading.Event();release.set()
        def download(progress_callback,stop_requested):
            progress_callback(0,0,'running');release.wait(10)
            for x in range(2):progress_callback(x,0,'success')
            progress_callback(None,None,'parking')
        hardware.all_download=download
        service=FixtureService(root,factory=lambda:hardware,port_scanner=lambda:[cfg['fixture_com_port'],cfg['downloader_com_port']])
        http=make_server(service,port=0)
        threading.Thread(target=http.serve_forever,daemon=True).start();service.initialize()
        try:
            with sync_playwright() as p:
                browser=p.chromium.launch(channel='msedge',headless=True)
                operator=browser.new_page(viewport={'width':1024,'height':600},has_touch=True)
                admin=browser.new_page(viewport={'width':1024,'height':600})
                errors=[]
                for page in [operator,admin]:page.on('pageerror',lambda e:errors.append(str(e)))
                base=f'http://127.0.0.1:{http.server_address[1]}'
                operator.goto(base)
                expect(operator.locator('#work-order-alert')).to_be_visible()
                expect(operator.locator('#fixture-identity')).to_have_text('工装 SN：D01')
                operator.screenshot(path=str(ROOT/'ui/preview-work-order-warning.png'))
                operator.locator('#dismiss-work-order').tap()
                expect(operator.locator('#work-order-alert')).not_to_be_visible()
                operator.locator('#start-btn').tap()
                expect(operator.locator('#phase-title')).to_have_text('本批已完成')
                assert service.snapshot()['upload']['pending']==0
                expect(operator.locator('#work-order-input')).not_to_be_visible()
                admin.goto(base)
                admin.locator('#settings-btn').click();admin.locator('#password-input').fill(cfg['password']);admin.locator('#unlock-btn').click()
                expect(admin.locator('#settings-page')).to_be_visible()
                # Start while unassigned; administrator assigns and replaces order mid-run.
                release.clear();operator.locator('#start-btn').tap()
                expect(operator.locator('#phase-title')).to_have_text('正在下载')
                expect(admin.locator('#work-order-open')).to_be_enabled()
                admin.locator('#work-order-open').click();admin.locator('#work-order-input').fill('GCP26082702');admin.locator('#work-order-save').click()
                expect(operator.locator('#footer-status')).to_contain_text('GCP26082702')
                admin.locator('#work-order-open').click();admin.locator('#work-order-input').fill('SCE26091801')
                admin.screenshot(path=str(ROOT/'ui/preview-work-order-settings.png'))
                admin.locator('#work-order-save').click()
                expect(operator.locator('#footer-status')).to_contain_text('SCE26091801')
                release.set()
                expect(operator.locator('#phase-title')).to_have_text('本批已完成')
                with service.uploader.connect() as db:
                    rows=db.execute('SELECT payload FROM queue').fetchall()
                assert len(rows)==1 and json.loads(rows[0][0])['work_order']=='SCE26091801'
                operator.screenshot(path=str(ROOT/'ui/preview-work-order-main.png'))
                admin.locator('#work-order-open').click();admin.locator('#work-order-clear').click()
                expect(operator.locator('#work-order-alert')).to_be_visible()
                operator.locator('#dismiss-work-order').tap()
                expect(operator.locator('#start-btn')).to_be_enabled()
                assert not errors,errors
                browser.close()
        finally:
            release.set()
            if service.thread:service.thread.join(3)
            http.shutdown();http.server_close()
    print('PASS: two browsers, dismissible alert, SN, password-only order editing during download, completion order, clear warning, no unassigned uploads')


if __name__=='__main__':verify()
