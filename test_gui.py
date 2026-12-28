"""GUI/service tests use temporary files and fake hardware only."""
import copy
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock
from urllib.request import Request, urlopen
from urllib.error import HTTPError

from fixture_service import FixtureError, FixtureService, read_panel
from ui_server import make_server
from test_download_integration import definitions

ROOT = Path(__file__).resolve().parent


class FakeFixture:
    def __init__(self):
        self.calls = []
        self.fail_mark = False
        self.initialization_gate = None

    def move_to_human_position(self):
        self.calls.append('parked')

    def fixture_init(self):
        self.calls.append('fixture_init')

    def load_pcb_panelization(self, model):
        self.calls.append(('load', model))

    def back_to_zero(self):
        self.calls.append('home')
        if self.initialization_gate:
            self.initialization_gate.wait(2)

    def cursor_light_ctrl(self, value):
        self.calls.append(('light', value))

    def downloader_init(self):
        self.calls.append('downloader_init')
        return True

    def all_download(self, progress_callback=None, stop_requested=None):
        self.calls.append('batch')
        for x, status in [(0, 'success'), (1, 'failed')]:
            if stop_requested and stop_requested():
                break
            progress_callback(x, 0, 'running')
            progress_callback(x, 0, status)
        progress_callback(None, None, 'parking')
        self.calls.append('parked')
        return [(1, 0)]

    def cursor_move_to_pcb(self, x, y):
        self.calls.append(('cursor', x, y))
        if self.fail_mark:
            raise RuntimeError('motion failed')


class ServiceTests(unittest.TestCase):
    def test_models_use_numeric_natural_order(self):
        names = ['0160-HL-3606-C033-AB8-16', '2-board-10', '10-board',
                 '2-board-2', '0001-board', '0160-HL-3606-C033-AB8-2']
        for name in names:
            (self.root / 'pcb' / (name + '.json')).write_text('{}')
        actual = [name for name in self.service.models() if name in names]
        self.assertEqual(actual, ['0001-board', '2-board-2', '2-board-10',
                                 '10-board', '0160-HL-3606-C033-AB8-2',
                                 '0160-HL-3606-C033-AB8-16'])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'pcb').mkdir()
        config = json.loads((ROOT / 'config.json').read_text(encoding='utf-8'))
        config['last_selected_pcb_model'] = 'test_a'
        config['password'] = '0106'
        config.update(fixture_sn='TEST-001', server_ip='127.0.0.1', server_port=6780)
        (self.root / 'config.json').write_text(json.dumps(config), encoding='utf-8')
        panel = json.loads((ROOT / 'pcb/pcb_2605.json').read_text(encoding='utf-8'))
        panel['pcb_count_x_y'] = [2, 1]
        for name in ['test_a', 'test_b']:
            (self.root / f'pcb/{name}.json').write_text(json.dumps(panel), encoding='utf-8')
        self.hw = FakeFixture()
        self.poweroff = Mock()
        self.service = FixtureService(self.root, factory=lambda: self.hw, poweroff=self.poweroff,
                                      port_scanner=lambda:[config['fixture_com_port'], config['downloader_com_port']])

    def wait(self):
        self.service.thread.join(3)
        self.assertFalse(self.service.thread.is_alive())

    def initialize(self):
        self.service.initialize()
        self.wait()

    def batch(self):
        self.initialize()
        self.service.start_batch()
        self.wait()

    def test_startup_order(self):
        self.initialize()
        self.assertEqual(self.hw.calls, ['fixture_init', ('load', 'test_a'), 'downloader_init', 'home', ('light', 1)])
        self.assertTrue(self.service.snapshot()['initialized'])

    def test_renamed_panel_waits_for_selection_and_confirmed_homing(self):
        (self.root / 'pcb/test_a.json').rename(self.root / 'pcb/renamed.json')
        config = self.root / 'config.json'
        original = config.read_bytes()
        self.service = FixtureService(self.root, factory=lambda: self.hw, port_scanner=self.service.port_scanner)
        state = self.service.snapshot()
        self.assertEqual(state['phase'], 'select_model')
        self.assertIn('test_a.json', state['model_issue'])
        self.assertIsNone(state['model'])
        self.assertIsNone(state['panel'])
        self.assertEqual(state['cells'], [])
        self.assertIsNone(self.service.settings_snapshot()['first_pcb_position_steps'])
        for action in (self.service.initialize, self.service.start_batch, lambda: self.service.start_endurance(1),
                       lambda: self.service.calibration_begin('PCB'), lambda: self.service.select_model('test_a')):
            with self.assertRaises(FixtureError):
                action()
        self.assertEqual(config.read_bytes(), original)
        self.service.select_model('renamed')
        self.assertIsNone(self.service.snapshot()['model_issue'])
        self.assertFalse(self.service.snapshot()['initialized'])
        with self.assertRaises(FixtureError):
            self.service.start_batch()
        self.assertEqual(self.hw.calls, [])
        self.initialize()
        self.assertEqual(self.hw.calls.count('home'), 1)
        self.assertIn(('load', 'renamed'), self.hw.calls)
        restarted = FixtureService(self.root, simulate=True)
        self.assertEqual(restarted.snapshot()['model'], 'renamed')
        self.assertEqual(restarted.snapshot()['phase'], 'starting')

    def test_invalid_panel_does_not_block_startup_or_replace_selection(self):
        for content in (b'{', b'[]', b'{}', b'\xff', b'{"pcb_count_x_y":[0,1]}'):
            with self.subTest(content=content):
                (self.root / 'pcb/test_a.json').write_bytes(content)
                service = FixtureService(self.root, simulate=True)
                self.assertEqual(service.snapshot()['phase'], 'select_model')
                with self.assertRaises(FixtureError):
                    service.select_model('test_a')
                self.assertIsNone(service.snapshot()['panel'])
                self.assertEqual(service.config['last_selected_pcb_model'], 'test_a')

    def test_empty_library_can_recover_without_restart(self):
        for path in (self.root / 'pcb').glob('*.json'):
            path.unlink()
        service = FixtureService(self.root, simulate=True)
        self.assertEqual(service.models(), [])
        self.assertFalse(service.snapshot()['initialized'])
        (self.root / 'pcb/new.json').write_bytes((ROOT / 'pcb/pcb_2605.json').read_bytes())
        self.assertEqual(service.models(), ['new'])
        service.select_model('new')
        self.assertEqual(service.snapshot()['phase'], 'setup')
        self.assertTrue(service.snapshot()['cells'])

    def test_changed_panel_blocks_homing_until_reselected_and_accepts_zero(self):
        path = self.root / 'pcb/test_a.json'
        panel = json.loads(path.read_text(encoding='utf-8'))
        panel['download_index'] = 0
        path.write_text(json.dumps(panel), encoding='utf-8')
        self.initialize()
        self.assertEqual(self.hw.calls, [])
        self.assertFalse(self.service.snapshot()['initialized'])
        self.assertIn('重新选择', self.service.snapshot()['error'])
        self.service.select_model('test_a')
        self.assertEqual(self.service.snapshot()['panel']['download_index'], 0)
        self.initialize()
        self.assertTrue(self.service.snapshot()['initialized'])
        self.assertEqual(self.hw.calls.count('home'), 1)

    def test_busy_blocks_actions(self):
        gate = threading.Event()
        self.hw.initialization_gate = gate
        self.service.initialize()
        try:
            for action in [self.service.initialize, self.service.start_batch, self.service.shutdown, lambda:self.service.select_model('test_b')]:
                with self.assertRaises(FixtureError):
                    action()
        finally:
            gate.set()
            self.wait()

    def test_selection_persists_and_loads(self):
        self.initialize()
        self.service.select_model('test_b')
        config = json.loads((self.root / 'config.json').read_text(encoding='utf-8'))
        self.assertEqual(config['last_selected_pcb_model'], 'test_b')
        self.assertEqual(config['password'], '0106')
        self.assertEqual(self.hw.calls[-1], ('load', 'test_b'))
        with self.assertRaises(FixtureError):
            self.service.select_model('../config')

    def test_malformed_panel_not_loaded(self):
        (self.root / 'pcb/test_bad.json').write_text('{"pcb_count_x_y":[0,5]}', encoding='utf-8')
        with self.assertRaises(FixtureError):
            self.service.select_model('test_bad')
        self.assertEqual(self.service.snapshot()['model'], 'test_a')

    def test_batch_alert_mark_and_reset(self):
        self.batch()
        state = self.service.snapshot()
        self.assertEqual((state['phase'],state['completed'],state['success'],state['failed']), ('complete',2,1,1))
        self.assertEqual(self.hw.calls[-1], 'parked')
        self.assertEqual(state['alert_id'], 1)
        self.service.acknowledge(1)
        self.assertIsNone(self.service.snapshot()['alert_id'])
        self.service.mark(1,0)
        self.wait()
        state = self.service.snapshot()
        self.assertEqual((state['marked'],state['failed'],state['selected_cell']), (1,1,[1,0]))
        self.assertEqual(state['cells'][1]['status'], 'marked')
        self.service.start_batch()
        self.wait()
        state = self.service.snapshot()
        self.assertEqual((state['batch_id'],state['marked'],state['failed']), (2,0,1))
        self.service.acknowledge(1)
        self.assertEqual(self.service.snapshot()['alert_id'], 2)

    def test_failed_motion_not_marked(self):
        self.batch()
        self.hw.fail_mark = True
        self.service.mark(1,0)
        self.wait()
        state = self.service.snapshot()
        self.assertEqual(state['cells'][1]['status'], 'failed')
        self.assertEqual(state['phase'], 'error')
        self.assertFalse(state['initialized'])

    def test_success_cell_cannot_be_marked(self):
        self.batch()
        with self.assertRaises(FixtureError):
            self.service.mark(0,0)

    def test_shutdown_callback_only_on_request(self):
        self.initialize()
        self.poweroff.assert_not_called()
        self.service.shutdown()
        self.wait()
        self.poweroff.assert_called_once()

    def test_z_before_xy_in_steps(self):
        calls=[]
        packet = Mock()
        packet.WritePosEx.side_effect=lambda *a: calls.append(('z',a[1]))
        ns=dict(packetHandler=packet,X_ID=11,Y_ID=13,Z_ID=14,human_operate_Z=8000,xyz_move_speed=500,
                xyz_move_acceleration=30,stepper_current=150,config={'human_operate_XY':[1000,1200]},
                waiting_for_stop=lambda:calls.append('stopped'),move_xy_steps=lambda *xy:calls.append(('xy',xy)))
        exec(definitions('download_fixture_base_ctrl.py', {'move_to_human_position'}), ns)
        ns['move_to_human_position']()
        self.assertEqual(calls,[('z',8000),'stopped',('xy',(1000,1200))])

    def test_cursor_keeps_z_at_human_height(self):
        calls = []
        packet = Mock()
        packet.WritePosEx.side_effect = lambda *args: calls.append(('write', args[0], args[1]))
        packet.SyncWritePosEx.side_effect = lambda *args: calls.append(('sync', args[0], args[1]))
        packet.groupSyncWrite.txPacket.side_effect = lambda: calls.append('send_xy')
        ns = dict(packetHandler=packet, X_ID=11, Y_ID=13, Z_ID=14,
                  human_operate_Z=8000, xyz_move_speed=500, xyz_move_acceleration=30,
                  stepper_current=150, reference_point_A_steps=[100, 200, 1600],
                  PCB_Panelization={'first_pcb_position_mm':[10,20], 'pcb_spacing_mm':[2,3],
                                    'cursor_offset_mm':[1,2]},
                  cursor_to_tool_position_mm=[4,5], MM_2_STEPS=160,
                  calibration_xy_step=lambda x,y:(x,y),
                  waiting_for_stop=lambda:calls.append('stopped'))
        exec(definitions('download_fixture_base_ctrl.py', {'cursor_move_to_pcb', 'move_xy_steps'}), ns)
        ns['cursor_move_to_pcb'](1,2)
        self.assertEqual(calls, [('write',14,8000), 'stopped', ('sync',11,1220),
                                 ('sync',13,3240), 'send_xy', 'stopped'])
        packet.WritePosEx.assert_called_once_with(14,8000,500,30,150)
        # If the initial lift cannot be confirmed, no XY commands may be sent.
        calls.clear()
        ns['waiting_for_stop'] = Mock(side_effect=TimeoutError('Z lift failed'))
        with self.assertRaises(TimeoutError):
            ns['cursor_move_to_pcb'](1,2)
        self.assertEqual(calls, [('write',14,8000)])

    def test_api_password_csrf_and_shutdown_confirmation(self):
        self.initialize()
        server=make_server(self.service,port=0)
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        base=f'http://127.0.0.1:{server.server_address[1]}'
        def call(path,body=None,headers=None):
            req=Request(base+path, data=json.dumps(body).encode() if body is not None else None,
                        headers=headers or {})
            try:
                with urlopen(req,timeout=2) as response:
                    return response.status,json.load(response)
            except HTTPError as exc:
                with exc:
                    return exc.code,json.load(exc)
        try:
            _,boot=call('/api/bootstrap')
            self.assertNotIn('password', json.dumps(boot))
            self.assertEqual(call('/api/start',{})[0],403)
            headers={'X-Fixture-Token':boot['token'],'Content-Type':'application/json'}
            self.assertEqual(call('/api/unlock',{'password':'106'},headers)[0],403)
            status,auth=call('/api/unlock',{'password':'0106'},headers)
            self.assertEqual(status,200)
            self.assertEqual(call('/api/settings')[0],403)
            self.assertEqual(call('/api/settings',headers={'X-Settings-Token':auth['settings_token']})[0],200)
            self.assertEqual(call('/api/settings/usb',{'action':'begin'},headers)[0],403)
            self.assertEqual(call('/api/settings/wifi',{'action':'scan'},headers)[0],403)
            self.assertEqual(call('/api/settings/reporting',{},headers)[0],403)
            self.assertEqual(call('/api/settings/work-order',{'work_order':'GCP26082702'},headers)[0],403)
            settings_headers=dict(headers, **{'X-Settings-Token':auth['settings_token']})
            self.assertEqual(call('/api/settings/reporting',{'fixture_sn':'HTTP-001','server_ip':'192.168.1.2','server_port':6780},settings_headers)[0],200)
            self.assertEqual(self.service.config['fixture_sn'],'HTTP-001')
            self.assertEqual(call('/api/settings/work-order',{'work_order':'GCP26082702'},settings_headers)[0],200)
            self.assertEqual(self.service.snapshot()['work_order'],'GCP26082702')
            self.assertEqual(call('/api/settings/work-order',{'work_order':'bad order'},settings_headers)[0],409)
            self.assertEqual(call('/api/settings/calibration/begin',{'point':'A'},headers)[0],403)
            self.assertIsNone(self.service.snapshot()['usb_setup'])
            self.assertIsNone(self.service.snapshot()['calibration'])
            home_count = self.hw.calls.count('home')
            self.assertEqual(call('/api/initialize',{},headers)[0],409)
            self.assertEqual(call('/api/initialize',{'confirmed':False},headers)[0],409)
            self.assertEqual(self.hw.calls.count('home'),home_count)
            self.assertEqual(call('/api/initialize',{'confirmed':True},headers)[0],200)
            self.wait()
            self.assertEqual(self.hw.calls.count('home'),home_count+1)
            self.assertEqual(call('/api/shutdown',{},headers)[0],409)
            self.poweroff.assert_not_called()
            self.assertEqual(call('/api/shutdown',{'confirmed':True},headers)[0],200)
            self.wait()
            self.poweroff.assert_called_once()
        finally:
            server.shutdown();server.server_close();thread.join(2)


if __name__=='__main__':
    unittest.main()
