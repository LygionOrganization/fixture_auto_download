"""Retry motion regressions without opening hardware ports."""
import unittest
from unittest.mock import Mock
from test_download_integration import definitions


class RetryTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        packet = Mock()
        packet.WritePosEx.side_effect = lambda axis, z, *args: self.events.append(('z', z)) or (0, 0)
        self.ns = dict(config={}, MIN_STEP=0, MAX_STEP=65534, COMM_SUCCESS=0,
                       packetHandler=packet, Z_ID=14, safe_moving_Z=4000,
                       reference_point_A_steps=[0, 0, 1600],
                       PCB_Panelization={'tool_down_distance_mm': 0}, MM_2_STEPS=160,
                       xyz_move_speed=500, xyz_move_acceleration=30, stepper_current=150,
                       failed_products=[], print=Mock(), download_start=Mock(side_effect=[False, True]),
                       download_prepare=Mock(return_value=True), download_tool_move_to_pcb=Mock(),
                       waiting_for_stop=lambda: self.events.append('wait'))
        exec(definitions('download_fixture_base_ctrl.py', {'single_download'}), self.ns)

    def test_retry_success_motion_order(self):
        self.assertTrue(self.ns['single_download'](1, 2))
        self.assertEqual(self.events, ['wait', ('z',1600), 'wait', ('z',4000), 'wait',
                                      ('z',1600), 'wait', ('z',4000), 'wait'])
        self.ns['download_tool_move_to_pcb'].assert_called_once_with(1, 2)
        self.assertEqual(self.ns['failed_products'], [])
        self.assertEqual(self.ns['download_prepare'].call_count, 2)

    def test_default_limit_and_disabled(self):
        for count in (0, 3):
            self.setUp()
            if count == 0:
                self.ns['config']['retry_times'] = 0
            burn = self.ns['download_start']
            burn.side_effect = None
            burn.return_value = False
            self.assertFalse(self.ns['single_download'](1, 2))
            self.assertEqual(burn.call_count, count + 1)
            self.assertEqual(self.ns['failed_products'], [(1, 2)])

    def test_stop_prevents_retry(self):
        self.assertFalse(self.ns['single_download'](1, 2, lambda: True))
        self.assertEqual(self.ns['download_start'].call_count, 1)
        self.assertEqual(self.events, ['wait', ('z',1600), 'wait'])

    def test_prepare_failure_never_recontacts(self):
        self.ns['download_prepare'].side_effect = [True, False, False, False]
        self.assertFalse(self.ns['single_download'](1, 2))
        self.assertEqual(self.ns['download_start'].call_count, 1)
        self.assertEqual(self.events.count(('z',1600)), 1)

    def test_lift_timeout_aborts(self):
        self.ns['waiting_for_stop'] = Mock(side_effect=[None, None, TimeoutError('motion timeout')])
        with self.assertRaises(TimeoutError):
            self.ns['single_download'](1, 2)
        self.assertEqual(self.events, [('z',1600), ('z',4000)])
        self.assertEqual(self.ns['download_start'].call_count, 1)

    def test_lift_communication_failure_aborts(self):
        packet = self.ns['packetHandler']
        packet.WritePosEx.side_effect = [(0, 0), (-1, 0)]
        packet.getTxRxResult.return_value = 'communication failed'
        with self.assertRaises(RuntimeError):
            self.ns['single_download'](1, 2)
        self.assertEqual(packet.WritePosEx.call_count, 2)
        self.assertEqual(self.ns['download_start'].call_count, 1)

    def test_unsafe_height_aborts(self):
        self.ns['safe_moving_Z'] = 1000
        with self.assertRaises(ValueError):
            self.ns['single_download'](1, 2)
        self.assertEqual(self.ns['download_start'].call_count, 1)
        self.assertEqual(self.events, ['wait', ('z',1600), 'wait'])

    def test_stop_after_lift_does_not_recontact(self):
        stop = Mock(side_effect=[False, True, True])
        self.assertFalse(self.ns['single_download'](1, 2, stop))
        self.assertEqual(self.events, ['wait', ('z',1600), 'wait', ('z',4000), 'wait'])
