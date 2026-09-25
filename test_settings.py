"""Settings regression tests: temporary JSON files and simulated hardware only."""
import json
import unittest
from unittest.mock import Mock
from fixture_service import FixtureError, SimulatedFixture
import test_gui as gui_helpers
from test_download_integration import definitions


class SettingsTests(unittest.TestCase):
    setUp = gui_helpers.ServiceTests.setUp
    wait = gui_helpers.ServiceTests.wait
    initialize = gui_helpers.ServiceTests.initialize

    def simulated(self):
        self.hw = SimulatedFixture(self.root)
        self.service.factory = lambda:self.hw
        self.devices = ['COM38','COM40']
        self.service.port_scanner = lambda:self.devices

    def read_config(self):
        return json.loads((self.root/'config.json').read_text(encoding='utf-8'))

    def test_missing_device_prevents_opening_hardware_and_download(self):
        self.service.port_scanner=lambda:['COM38']
        factory=Mock()
        self.service.factory=factory
        self.initialize()
        factory.assert_not_called()
        self.assertFalse(self.service.snapshot()['initialized'])
        self.assertIn('COM40',self.service.snapshot()['error'])
        with self.assertRaises(FixtureError): self.service.start_batch()
        self.assertIn('config',self.service.settings_snapshot())
        self.assertNotIn('password',json.dumps(self.service.settings_snapshot()))

    def test_usb_identifies_linux_devices_and_preserves_other_fields(self):
        before=self.read_config()
        self.devices=['/dev/ttyAMA0']
        self.service.port_scanner=lambda:self.devices
        self.service.usb_setup('begin')
        self.service.usb_setup('next')
        self.devices.append('/dev/ttyUSB0')
        self.service.usb_setup('next')
        self.assertEqual(self.read_config(),before)
        self.devices.append('/dev/ttyACM0')
        self.service.usb_setup('next')
        expected=dict(before,fixture_com_port='/dev/ttyUSB0',downloader_com_port='/dev/ttyACM0')
        self.assertEqual(self.read_config(),expected)
        self.assertEqual(self.service.config,expected)
        self.assertFalse(self.service.snapshot()['initialized'])
        self.assertIsNone(self.service.snapshot()['usb_setup'])

    def test_usb_no_new_multiple_new_and_disconnect_do_not_save(self):
        before=self.read_config()
        self.devices=['COM1']
        self.service.port_scanner=lambda:self.devices
        self.service.usb_setup('begin');self.service.usb_setup('next')
        for devices in [['COM1'],['COM1','COM2','COM3'],['COM2']]:
            self.devices=devices
            with self.assertRaises(FixtureError):self.service.usb_setup('next')
            self.assertEqual(self.service.snapshot()['usb_setup']['stage'],'fixture')
            self.assertEqual(self.read_config(),before)
        self.devices=['COM1','COM2'];self.service.usb_setup('next')
        self.devices=['COM1','COM3']
        with self.assertRaises(FixtureError):self.service.usb_setup('next')
        self.service.usb_setup('cancel')
        self.assertEqual(self.read_config(),before)

    def test_wizard_closes_existing_ports_and_requires_new_initialization(self):
        self.simulated();self.initialize()
        self.hw.close_ports=Mock()
        self.service.usb_setup('begin')
        self.hw.close_ports.assert_called_once()
        self.assertFalse(self.service.snapshot()['initialized'])
        with self.assertRaises(FixtureError):self.service.initialize()
        with self.assertRaises(FixtureError):self.service.calibration_begin('A')
        self.service.usb_setup('cancel')
        self.initialize()
        self.assertTrue(self.service.snapshot()['initialized'])

    def test_reference_calibration_saves_xyz_and_updates_memory(self):
        self.simulated();self.initialize()
        self.hw.apply_settings=Mock()
        for point in ['A','B']:
            old=self.read_config()[f'reference_point_{point}_steps']
            self.service.calibration_begin(point);self.wait()
            self.assertEqual(self.service.snapshot()['calibration']['position'],old[:2]+[4000])
            for axis,delta in [('X',100),('Y',-10),('Z',-100)]:
                self.service.calibration_jog(axis,delta);self.wait()
            expected=[old[0]+100,old[1]-10,3900]
            self.service.calibration_finish(True);self.wait()
            self.assertEqual(self.read_config()[f'reference_point_{point}_steps'],expected)
            self.assertEqual(self.service.config[f'reference_point_{point}_steps'],expected)
            self.assertEqual(self.hw.position[2],4000)
            self.assertIsNone(self.service.snapshot()['calibration'])
        self.assertEqual(self.hw.apply_settings.call_count,2)

    def test_first_pcb_formula_and_only_selected_file_updated(self):
        self.simulated();self.initialize()
        other=(self.root/'pcb/test_b.json').read_bytes()
        self.service.calibration_begin('PCB');self.wait()
        self.service.calibration_jog('X',100);self.wait()
        self.service.calibration_jog('Z',-10);self.wait()
        position=self.service.snapshot()['calibration']['position']
        self.service.calibration_finish(True);self.wait()
        panel=json.loads((self.root/'pcb/test_a.json').read_text(encoding='utf-8'))
        self.assertEqual(panel['first_pcb_position_steps'],position)
        cfg=self.read_config()
        self.assertEqual(panel['first_pcb_position_mm'],[(position[i]-cfg['reference_point_A_steps'][i])/cfg['MM_2_STEPS'] for i in range(2)])
        self.assertEqual(self.hw.PCB_Panelization,panel)
        self.assertEqual((self.root/'pcb/test_b.json').read_bytes(),other)

    def test_discard_preserves_files_and_lifts_z(self):
        self.simulated();self.initialize()
        config=(self.root/'config.json').read_bytes()
        panel=(self.root/'pcb/test_a.json').read_bytes()
        self.service.calibration_begin('PCB');self.wait()
        for call in [self.service.start_batch,lambda:self.service.select_model('test_b'),self.service.initialize,self.service.shutdown]:
            with self.assertRaises(FixtureError):call()
        self.service.calibration_jog('Z',-100);self.wait()
        self.service.calibration_finish(False);self.wait()
        self.assertEqual((self.root/'config.json').read_bytes(),config)
        self.assertEqual((self.root/'pcb/test_a.json').read_bytes(),panel)
        self.assertEqual(self.hw.position[2],4000)

    def test_invalid_jog_rejected_without_motion(self):
        self.simulated();self.initialize()
        self.service.calibration_begin('A');self.wait()
        position=list(self.hw.position)
        for axis,delta in [('Q',10),('X',1),('Y',1000),('Z',True)]:
            with self.assertRaises(FixtureError):self.service.calibration_jog(axis,delta)
        self.assertEqual(self.hw.position,position)


class HardwareCalibrationTests(unittest.TestCase):
    def setUp(self):
        from lygion_devs_py.lydevs_sdk.lyttlsd import TTLSDClass
        self.packet = TTLSDClass(Mock())
        self.writes = []
        # 使用真实 SDK 的 WritePosEx 编码，只替换传输，绝不打开串口。
        self.packet.writeTxRx = lambda axis,address,length,data: self.writes.append((axis,data)) or (0,16)
        self.packet.ReadPos = Mock(return_value=(50000,0,16))
        self.ns = dict(packetHandler=self.packet, X_ID=11,Y_ID=13,Z_ID=14,
                       safe_moving_Z=4000,MIN_STEP=0,MAX_STEP=65534,COMM_SUCCESS=0,
                       xyz_move_speed=500,xyz_move_acceleration=30,stepper_current=150,
                       waiting_for_stop=Mock(),move_xy_steps=Mock(),_calibration_steps=None)
        exec(definitions('download_fixture_base_ctrl.py',{'calibration_position',
                        '_validate_calibration_steps','calibration_lift','calibration_move_to','calibration_jog'}),self.ns)

    def target(self):
        axis,data=self.writes[-1]
        return axis, data[1] | (data[2] << 8)

    def test_lift_before_xy_and_no_automatic_descent(self):
        calls=[]
        self.ns['waiting_for_stop']=lambda:calls.append('wait')
        self.ns['move_xy_steps']=lambda *xy:calls.append(('xy',*xy))
        self.assertEqual(self.ns['calibration_move_to']([4850,9150,1600]),[4850,9150,4000])
        self.assertEqual(self.target(),(14,4000))
        self.assertEqual(len(self.writes),1)
        self.assertEqual(calls,['wait',('xy',4850,9150)])

    def test_bad_feedback_never_changes_jog_base_or_saved_coordinates(self):
        self.ns['calibration_move_to']([4850,9150,1600])
        for axis,delta,expected in [('X',10,4860),('X',100,4960),('X',-10,4950),
                                    ('X',-100,4850),('Y',-100,9050),('Z',-10,3990)]:
            self.ns['calibration_jog'](axis,delta)
            self.assertEqual(self.target(),({'X':11,'Y':13,'Z':14}[axis],expected))
        self.assertEqual(self.ns['calibration_position'](),[4850,9050,3990])
        self.packet.ReadPos.assert_not_called()

    def test_crossing_32768_remains_unsigned_and_direction_is_consistent(self):
        self.ns['calibration_move_to']([32760,9150])
        self.ns['calibration_jog']('X',10)
        self.assertEqual(self.target(),(11,32770))
        self.ns['calibration_jog']('X',-100)
        self.assertEqual(self.target(),(11,32670))

    def test_limits_reject_without_writing_or_wrapping(self):
        for start,delta in [(65530,10),(65500,100),(5,-10),(50,-100)]:
            self.ns['calibration_move_to']([start,9150])
            count=len(self.writes)
            with self.assertRaises(ValueError):self.ns['calibration_jog']('X',delta)
            self.assertEqual(len(self.writes),count)
            self.assertEqual(self.ns['calibration_position']()[0],start)
        self.ns['MAX_STEP']=100000
        with self.assertRaises(ValueError):self.ns['calibration_move_to']([65535,0])

    def test_failed_write_invalidates_calibration_base(self):
        self.ns['calibration_move_to']([4850,9150])
        self.packet.writeTxRx=Mock(return_value=(-1,0))
        with self.assertRaises(RuntimeError):self.ns['calibration_jog']('X',10)
        with self.assertRaises(RuntimeError):self.ns['calibration_jog']('X',10)
        self.packet.writeTxRx.assert_called_once()


if __name__=='__main__':unittest.main()
