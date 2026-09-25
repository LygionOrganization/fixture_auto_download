"""Graceful stop regressions. No serial ports or physical hardware are opened."""
import threading
import unittest
from unittest.mock import Mock
import test_gui as helpers
from test_download_integration import definitions, FakeClock
from fixture_service import FixtureError


class ParkingTests(unittest.TestCase):
    def test_lift_wait_then_xy_without_extra_status_checks(self):
        calls=[]
        packet=Mock()
        packet.WritePosEx.side_effect=lambda *args:calls.append(('z',args[1])) or (0,16)
        ns=dict(packetHandler=packet,Z_ID=14,human_operate_Z=8000,
                config={'human_operate_XY':[1000,1000]},xyz_move_speed=500,
                xyz_move_acceleration=30,stepper_current=150,
                waiting_for_stop=lambda:calls.append('wait'),
                move_xy_steps=lambda *xy:calls.append(('xy',*xy)))
        exec(definitions('download_fixture_base_ctrl.py',{'move_to_human_position'}),ns)
        ns['move_to_human_position']()
        self.assertEqual(calls,[('z',8000),'wait',('xy',1000,1000)])
        packet.ReadPosSpeed.assert_not_called()
        calls.clear()
        ns['waiting_for_stop']=Mock(side_effect=TimeoutError('motion timeout'))
        with self.assertRaises(TimeoutError):
            ns['move_to_human_position']()
        self.assertEqual(calls,[('z',8000)])


class BatchStopTests(unittest.TestCase):
    def test_current_result_recorded_and_next_pcb_not_started(self):
        for success in (True,False):
            with self.subTest(success=success):
                stop=threading.Event()
                calls=[]
                def burn(x,y,stop_requested=None):
                    calls.append(('burn',x,y))
                    stop.set()
                    return success
                ns=dict(failed_products=[],downloader_init=lambda:True,downloader=Mock(),
                        PCB_Panelization={'pcb_count_x_y':[2,2]},single_download=burn,
                        move_to_human_position=lambda:calls.append('park'))
                exec(definitions('download_fixture_base_ctrl.py',{'all_download'}),ns)
                ns['all_download'](lambda x,y,status:calls.append(status),stop.is_set)
                self.assertEqual(calls,['running',('burn',0,0),'success' if success else 'failed','parking','park'])

    def test_requested_stop_skips_intermediate_retract(self):
        stop=threading.Event()
        packet=Mock()
        def burn():
            stop.set()
            return True
        ns=dict(download_prepare=lambda:True,download_tool_move_to_pcb=Mock(),waiting_for_stop=Mock(),
                packetHandler=packet,Z_ID=14,reference_point_A_steps=[0,0,1600],
                PCB_Panelization={'tool_down_distance_mm':0},MM_2_STEPS=160,
                xyz_move_speed=500,xyz_move_acceleration=30,stepper_current=150,
                safe_moving_Z=4000,failed_products=[],download_start=burn,print=Mock())
        exec(definitions('download_fixture_base_ctrl.py',{'single_download'}),ns)
        self.assertTrue(ns['single_download'](0,0,stop.is_set))
        packet.WritePosEx.assert_called_once_with(14,1600,500,30,150)


class ServiceStopTests(unittest.TestCase):
    setUp = helpers.ServiceTests.setUp
    wait = helpers.ServiceTests.wait
    initialize = helpers.ServiceTests.initialize

    def test_request_waits_for_current_board_and_parks_once(self):
        self.initialize()
        entered,release=threading.Event(),threading.Event()
        calls=[]
        def current(x,y,stop_requested=None):
            calls.append(('burn',threading.get_ident()))
            entered.set()
            release.wait(2)
            return True
        ns=dict(failed_products=[],downloader_init=lambda:True,downloader=Mock(),
                PCB_Panelization={'pcb_count_x_y':[2,1]},single_download=current,
                move_to_human_position=lambda:calls.append(('park',threading.get_ident())))
        exec(definitions('download_fixture_base_ctrl.py',{'all_download'}),ns)
        self.hw.all_download=ns['all_download']
        self.service.start_batch()
        try:
            self.assertTrue(entered.wait(1))
            self.service.stop()
            self.service.stop()
            self.assertTrue(self.service.snapshot()['busy'])
            self.assertEqual(len(calls),1)
            with self.assertRaises(FixtureError):
                self.service.start_batch()
        finally:
            release.set()
            self.wait()
        state=self.service.snapshot()
        self.assertEqual([c['status'] for c in state['cells']],['success','pending'])
        self.assertEqual(state['phase'],'stopped')
        self.assertFalse(state['busy'])
        self.assertEqual([c[0] for c in calls],['burn','park'])
        self.assertEqual(calls[0][1],calls[1][1])

    def test_parking_error_not_reported_as_stopped(self):
        self.initialize()
        self.hw.move_to_human_position=Mock(side_effect=TimeoutError('Z not at 8000'))
        self.service.stop()
        self.wait()
        self.assertEqual(self.service.snapshot()['phase'],'error')
        self.assertFalse(self.service.snapshot()['initialized'])


if __name__=='__main__':
    unittest.main()
