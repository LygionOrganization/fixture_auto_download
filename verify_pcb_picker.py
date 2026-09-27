"""Hardware-free browser check for long PCB names and touchscreen scrolling."""
import json
from pathlib import Path
import shutil
import tempfile
import threading

from playwright.sync_api import sync_playwright, expect
from fixture_service import FixtureService
from ui_server import make_server

ROOT = Path(__file__).resolve().parent
NAME = '0160-HL-3606-C033-AB8-16'
with tempfile.TemporaryDirectory() as temporary:
    root = Path(temporary)
    config = json.loads((ROOT / 'config.json').read_text(encoding='utf-8'))
    config['last_selected_pcb_model'] = NAME
    (root / 'config.json').write_text(json.dumps(config), encoding='utf-8')
    (root / 'pcb').mkdir()
    source = ROOT / 'pcb/pcb_2605.json'
    for number in range(1000):
        shutil.copy(source, root / 'pcb' / f'{number}-HL-3606-C033-AB8-16.json')
    shutil.copy(source, root / 'pcb' / f'{NAME}.json')
    service = FixtureService(root, simulate=True)
    server = make_server(service, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    service.initialize()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='msedge', headless=True)
            page = browser.new_page(viewport={'width': 1024, 'height': 600}, has_touch=True)
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(f'http://127.0.0.1:{server.server_address[1]}')
            page.locator('#dismiss-work-order').click()
            expect(page.locator('#phase-title')).to_have_text('准备就绪')
            expect(page.locator('#model-name')).to_have_text(NAME + '.json')
            assert page.locator('#model-name').evaluate('(el)=>el.scrollWidth<=el.clientWidth && el.scrollHeight<=el.clientHeight')
            assert page.evaluate('document.body.scrollWidth===1024 && document.body.scrollHeight===600')
            page.screenshot(path=str(ROOT / 'ui/preview-pcb-name.png'))
            page.locator('#model-btn').tap()
            expect(page.locator('.model-option')).to_have_count(1001)
            titles = page.locator('.model-option>span').all_text_contents()
            assert [int(name.split('-')[0]) for name in titles] == sorted(int(name.split('-')[0]) for name in titles)
            listing = page.locator('#models-list')
            box = listing.bounding_box()
            session = page.context.new_cdp_session(page)
            x, y = box['x'] + 150, box['y'] + box['height'] - 25
            session.send('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [{'x': x, 'y': y}]})
            for distance in range(20, 221, 20):
                session.send('Input.dispatchTouchEvent', {'type': 'touchMove', 'touchPoints': [{'x': x, 'y': y-distance}]})
                page.wait_for_timeout(25)
            session.send('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})
            page.wait_for_timeout(300)
            assert listing.evaluate('(el)=>el.scrollTop') > 50
            expect(page.locator('#models-dialog')).to_be_visible()
            assert service.snapshot()['model'] == NAME
            before = listing.evaluate('(el)=>el.scrollTop')
            page.locator('#models-down').tap()
            page.wait_for_timeout(600)
            assert listing.evaluate('(el)=>el.scrollTop') > before
            page.locator('#models-up').tap()
            page.wait_for_timeout(600)
            page.locator('#model-search').fill(NAME + '.json')
            expect(page.locator('.model-option')).to_have_count(1)
            page.screenshot(path=str(ROOT / 'ui/preview-pcb-picker.png'))
            expect(page.locator('.model-option>span')).to_have_text(NAME + '.json')
            assert page.locator('.model-option>span').evaluate('(el)=>el.scrollWidth<=el.clientWidth')
            page.locator('.model-option').tap()
            expect(page.locator('#models-dialog')).not_to_be_visible()
            assert not errors, errors
            browser.close()
            print('PASS: 1001 files, numeric sorting, long filename, search, touch swipe without selection, paging, selection.')
    finally:
        server.shutdown()
        server.server_close()
