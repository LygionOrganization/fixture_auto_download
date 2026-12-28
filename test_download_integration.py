"""Hardware-free tests: load function/class definitions without opening serial ports."""
import ast
import json
import math
from pathlib import Path
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parent


def definitions(filename, names):
    tree = ast.parse((ROOT / filename).read_text(encoding='utf-8'))
    return compile(ast.Module(body=[n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef)) and n.name in names], type_ignores=[]), filename, 'exec')


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.controller = Mock()
        self.controller.ser.is_open = True
        self.ns = dict(math=math, time=Mock(), config=json.loads((ROOT / 'config.json').read_text(encoding='utf-8')),
                       PCB_Panelization={'download_index': 52}, downloader=None,
                       XW16ProController=Mock(return_value=self.controller), print=Mock())
        exec(definitions('download_fixture_base_ctrl.py', {'downloader_init', 'downloader_close', 'download_settings', 'download_start'}), self.ns)

    def test_success_and_reuse(self):
        self.controller.start_burn_and_wait.return_value = {'success': True, 'mirror': '0052', 'status': '0'}
        self.assertIs(self.ns['download_start'](), True)
        self.assertIs(self.ns['download_start'](), True)
        self.ns['XW16ProController'].assert_called_once_with('COM40', baudrate=9600, sn='88888888', channel='00000001', verbose=False)
        self.assertEqual(self.controller.start_burn_and_wait.call_args.args, ('0052',))
        self.assertEqual(self.controller.start_burn_and_wait.call_args.kwargs['timeout'], 60)

    def test_failure_results(self):
        for result in [None, {}, {'success': False}, {'success': True, 'mirror': '0001'},
                       *[{'error': e} for e in ('timeout', 'no_progress', 'mirror_not_found', 'clear_failed')]]:
            with self.subTest(result=result):
                self.controller.start_burn_and_wait.return_value = result
                self.assertIs(self.ns['download_start'](), False)

    def test_serial_exception_closes_port(self):
        self.controller.start_burn_and_wait.side_effect = OSError('disconnected')
        self.assertIs(self.ns['download_start'](), False)
        self.controller.close.assert_called_once()
        self.assertIsNone(self.ns['downloader'])

    def test_open_failure(self):
        self.ns['XW16ProController'].side_effect = OSError('port busy')
        self.assertIs(self.ns['download_start'](), False)

    def test_invalid_configuration(self):
        for port in ['', 'COM38']:
            self.ns['config']['downloader_com_port'] = port
            self.assertIs(self.ns['download_start'](), False)
        self.ns['XW16ProController'].assert_not_called()

    def test_zero_mirror_is_sent_as_four_digits(self):
        self.controller.start_burn_and_wait.return_value = {'success': True, 'mirror': '0000', 'status': '0'}
        for index in (0, '0', '0000'):
            self.ns['PCB_Panelization']['download_index'] = index
            self.assertTrue(self.ns['download_start']())
            self.assertEqual(self.controller.start_burn_and_wait.call_args.args, ('0000',))

    def test_invalid_mirror(self):
        for index in [-1, 10000, 1.5, 'bad', '', None]:
            self.ns['PCB_Panelization']['download_index'] = index
            self.assertIs(self.ns['download_start'](), False)
        self.ns['XW16ProController'].assert_not_called()

    def test_prepare_before_motion_and_failure_stops_motion(self):
        events = []
        ns = dict(download_prepare=lambda: events.append('prepare') or True,
                  download_tool_move_to_pcb=lambda *args: events.append('move'),
                  waiting_for_stop=lambda: None,
                  packetHandler=Mock(), Z_ID=14, reference_point_A_steps=[0, 0, 0],
                  PCB_Panelization={'tool_down_distance_mm': 3}, MM_2_STEPS=160,
                  xyz_move_speed=500, xyz_move_acceleration=30, stepper_current=150,
                  safe_moving_Z=4000, failed_products=[],
                  download_start=lambda: events.append('burn') or True, print=Mock())
        exec(definitions('download_fixture_base_ctrl.py', {'single_download'}), ns)
        ns['single_download'](0, 0)
        self.assertEqual(events, ['prepare', 'move', 'burn'])
        events.clear()
        ns['download_prepare'] = lambda: False
        ns['single_download'](1, 0)
        self.assertEqual(events, [])
        self.assertEqual(ns['failed_products'], [(1, 0)])

    def test_stale_success_is_not_accepted(self):
        clock = Mock()
        clock.monotonic.side_effect = range(100)
        ns = {'time': clock}
        exec(definitions('XW16Proserial.py', {'XW16ProController'}), ns)
        controller = ns['XW16ProController'].__new__(ns['XW16ProController'])
        controller.sn = '88888888'
        controller.channel = '00000001'
        controller.check_mirror_exists = Mock(return_value=True)
        controller.clear_result = Mock()
        controller.query_result = Mock(return_value={'status': '0', 'success': True, 'mirror': '0052'})
        controller.start_burn = Mock()
        self.assertEqual(controller.start_burn_and_wait('0052'), {'error': 'clear_failed', 'raw_response': ''})
        controller.start_burn.assert_not_called()


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FakeSerial:
    def __init__(self, clock):
        self.clock = clock
        self.chunks = []
        self.writes = []
        self.status = '2'
        self.fragment = False
        self.drop_q = False
        self.burn_status = '0'
        self.mirror = '0052'

    @property
    def in_waiting(self):
        if self.chunks and self.chunks[0][0] <= self.clock.now:
            return len(self.chunks[0][1])
        return 0

    def read(self, count):
        return self.chunks.pop(0)[1]

    def reset_input_buffer(self):
        self.chunks = []

    def write(self, data):
        self.writes.append(data)
        cmd = chr(data[1])
        if cmd == 'Q':
            if self.drop_q:
                return
            response = f'`Q88888888|00000001|{self.mirror}|12345678|\n'.encode()
        elif cmd == 'F':
            self.status = '2'
            return
        elif cmd == 'P':
            self.status = self.burn_status
            return
        else:
            response = f'`C88888888|00000001|{self.mirror}|12345678|00000099|{self.status}|\n'.encode()
        if self.fragment:
            self.chunks = [(self.clock.now + 0.02, response[:15]),
                           (self.clock.now + 0.09, response[15:])]
        else:
            self.chunks = [(self.clock.now + 0.02, response)]


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        ns = {'time': self.clock}
        exec(definitions('XW16Proserial.py', {'XW16ProController', '_is_mirror_not_exist'}), ns)
        self.controller = ns['XW16ProController'].__new__(ns['XW16ProController'])
        self.controller.sn = '88888888'
        self.controller.channel = '00000001'
        self.controller.ser = self.serial = FakeSerial(self.clock)
        self.controller.verbose = False

    def test_fragmented_reply_and_immediate_completion(self):
        self.serial.fragment = True
        result = self.controller.start_burn_and_wait('0052')
        self.assertTrue(result['success'])
        self.assertLess(self.clock.now, 0.35)

    def test_zero_mirror_requires_confirmed_result(self):
        self.serial.mirror = '0000'
        result = self.controller.start_burn_and_wait('0000')
        self.assertTrue(result['success'])
        self.assertEqual(result['mirror'], '0000')
        self.assertIn(b'`Q88888888|00000001|0000|\n', self.serial.writes)
        self.assertIn(b'`P88888888|00000001|0000||\n', self.serial.writes)
        self.serial.mirror = '0052'
        self.assertEqual(self.controller.start_burn_and_wait('0000', timeout=1)['error'], 'timeout')

    def test_preparation_consumed_and_mirror_cached(self):
        self.assertIsNone(self.controller.prepare_burn('0052'))
        self.assertFalse(any(w.startswith(b'`P') for w in self.serial.writes))
        self.assertTrue(self.controller.start_burn_and_wait('0052')['success'])
        self.assertTrue(self.controller.start_burn_and_wait('0052')['success'])
        codes = [chr(w[1]) for w in self.serial.writes]
        self.assertEqual(codes, list('QF CPCF CPC'.replace(' ', '')))
        self.controller.reset_preparation()
        self.controller.prepare_burn('0052')
        self.assertEqual(sum(w.startswith(b'`Q') for w in self.serial.writes), 2)

    def test_missing_q_response_continues_and_is_not_repeated(self):
        self.serial.drop_q = True
        log = Mock()
        self.assertTrue(self.controller.start_burn_and_wait('0052', log_callback=log)['success'])
        self.assertTrue(self.controller.start_burn_and_wait('0052')['success'])
        self.assertEqual(sum(w.startswith(b'`Q') for w in self.serial.writes), 1)
        self.assertTrue(any('Q 查询' in call.args[0] for call in log.call_args_list))

    def test_missing_mirror_still_stops(self):
        self.controller.check_mirror_exists = Mock(return_value=False)
        self.assertEqual(self.controller.start_burn_and_wait('0052')['error'], 'mirror_not_found')
        self.assertFalse(any(w.startswith(b'`P') for w in self.serial.writes))

    def test_actual_device_serial_number_in_response(self):
        self.serial.chunks = [(0, b'`Q12345678|00000001|0052|12345678|\n')]
        self.assertEqual(self.controller._read_response(0.2, 'Q', 4), 'Q12345678|00000001|0052|12345678|')

    def test_actual_failure(self):
        self.serial.burn_status = '1'
        result = self.controller.start_burn_and_wait('0052')
        self.assertIs(result['success'], False)

    def test_no_progress_uses_seconds(self):
        self.serial.burn_status = '2'
        self.assertEqual(self.controller.start_burn_and_wait('0052', poll=0.1)['error'], 'no_progress')
        self.assertGreaterEqual(self.clock.now, 10)
        self.assertLess(self.clock.now, 11)

    def test_timeout(self):
        self.serial.burn_status = '2'
        self.assertEqual(self.controller.start_burn_and_wait('0052', timeout=1)['error'], 'timeout')
        self.assertLess(self.clock.now, 1.2)

    def test_unrelated_and_truncated_frames(self):
        self.serial.chunks = [(0, b'`F88888888|OK|\n`C88888888|00000001|0052|12345678|99|0')]
        self.assertIsNone(self.controller._read_response(0.2, 'C', 6))
        self.serial.chunks = [(self.clock.now, b'`F88888888|OK|\n`C88888888|00000001|0052|12345678|99|00|\n')]
        self.assertTrue(self.controller._read_response(0.2, 'C', 6).startswith('C'))
        self.serial.chunks = [(self.clock.now, b'`C88888888|00000001|0052|12345678|99|00\n')]
        self.assertTrue(self.controller._read_response(0.2, 'C', 6).endswith('00'))


if __name__ == '__main__':
    unittest.main()
