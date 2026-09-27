import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import URLError

import test_gui
from result_uploader import ResultUploader, validate_reporting
from wifi_tools import WifiManager, split_fields


class ReportingTests(unittest.TestCase):
    def setUp(self):
        test_gui.ServiceTests.setUp(self)
        self.service.set_work_order('GCP26082702')
    wait = test_gui.ServiceTests.wait
    initialize = test_gui.ServiceTests.initialize

    def records(self):
        with self.service.uploader.connect() as db:
            return [json.loads(r[0]) for r in db.execute('SELECT payload FROM queue ORDER BY rowid')]

    def test_complete_panel_records_final_counts_and_identity(self):
        self.initialize();self.service.start_batch();self.wait()
        record, = self.records()
        self.assertEqual((record['fixture_sn'], record['pcb_json']), ('TEST-001','test_a.json'))
        self.assertEqual((record['failed_count'], record['total_count'], record['failure_rate']), (1,2,50))
        self.assertEqual(self.service.snapshot()['phase'],'complete')
        self.assertEqual(record['work_order'],'GCP26082702')

    def test_stop_partial_exception_and_false_completion_never_enqueue(self):
        self.initialize()
        for case in ['stop','error','partial']:
            def download(progress_callback, stop_requested):
                progress_callback(0,0,'success')
                if case == 'stop': self.service.stop()
                if case == 'error': raise RuntimeError('cable disconnected')
            self.hw.all_download = download
            self.service.start_batch();self.wait()
            self.assertEqual(self.records(),[])
            if not self.service.snapshot()['initialized']: self.initialize()

    def test_endurance_uploads_each_full_panel(self):
        self.initialize();self.service.start_endurance(3);self.wait()
        records = self.records()
        self.assertEqual(len(records),3)
        self.assertEqual(len({r['batch_id'] for r in records}),3)
        self.assertTrue(all(r['run_kind']=='endurance' for r in records))

    def test_durable_queue_retry_ack_and_original_sn(self):
        self.initialize();self.service.start_batch();self.wait()
        original = self.records()[0]
        self.service.set_work_order('SCE26091801')
        uploader = ResultUploader(self.root, lambda:dict(self.service.config))
        self.service.save_reporting(dict(fixture_sn='CHANGED',server_ip='127.0.0.1',server_port=6780))
        opener=Mock();opener.open.side_effect=URLError('offline')
        with patch('result_uploader.build_opener',return_value=opener):
            with self.assertRaises(URLError):uploader.flush_once()
        self.assertEqual(self.records()[0],original)
        response=Mock();response.__enter__=Mock(return_value=response);response.__exit__=Mock(return_value=False)
        response.read.return_value=json.dumps(dict(success=True,batch_id=original['batch_id'])).encode()
        opener.open.side_effect=None;opener.open.return_value=response
        with patch('result_uploader.build_opener',return_value=opener): self.assertTrue(uploader.flush_once())
        sent=json.loads(opener.open.call_args.args[0].data)
        self.assertEqual(sent['fixture_sn'],'TEST-001')
        self.assertEqual(sent['work_order'],'GCP26082702')
        self.assertEqual(self.records(),[])

    def test_simulation_does_not_create_production_queue(self):
        with tempfile.TemporaryDirectory() as folder:
            uploader=ResultUploader(Path(folder), lambda:{}, simulate=True)
            uploader.enqueue('test',0,1,work_order='GCP26082702')
            self.assertEqual(list(Path(folder).iterdir()),[])

    def test_reporting_validation_and_preservation(self):
        before=dict(self.service.config)
        for changes in [dict(fixture_sn=''),dict(server_ip='http://localhost'),dict(server_port=True),dict(server_port=65536)]:
            with self.assertRaises(ValueError): validate_reporting(dict(before,**changes))
        self.service.save_reporting(dict(fixture_sn='DL-002',server_ip='192.168.1.2',server_port=6780))
        saved=json.loads((self.root/'config.json').read_text(encoding='utf-8'))
        for key in before.keys()-{'fixture_sn','server_ip','server_port'}:self.assertEqual(saved[key],before[key])


class WifiTests(unittest.TestCase):
    def wait(self, wifi):
        until=time.monotonic()+3
        while wifi.snapshot()['busy'] and time.monotonic()<until:time.sleep(.01)
        self.assertFalse(wifi.snapshot()['busy'])

    def test_escaped_ssid_and_secret_via_stdin(self):
        self.assertEqual(split_fields(r'*:Factory\:A\\B:90:WPA2'),['*','Factory:A\\B','90','WPA2'])
        runner=Mock(return_value=Mock(returncode=0,stdout='*:Factory\\:A:90:WPA2\n'))
        wifi=WifiManager(runner=runner)
        with patch('wifi_tools.shutil.which',return_value='/usr/bin/nmcli'):
            wifi.launch('connect','Factory:A','secret; $(do not execute)',True);self.wait(wifi)
        connect=runner.call_args_list[1]
        self.assertNotIn('secret; $(do not execute)',connect.args[0])
        self.assertEqual(connect.kwargs['input'],'secret; $(do not execute)\n')
        self.assertNotIn('shell',connect.kwargs)
        self.assertEqual(wifi.snapshot()['networks'][0]['ssid'],'Factory:A')
        self.assertNotIn('secret',json.dumps(wifi.snapshot()))

    def test_nmcli_error_does_not_expose_password(self):
        wifi=WifiManager(runner=Mock(return_value=Mock(returncode=10,stdout='secret',stderr='secret')))
        with patch('wifi_tools.shutil.which',return_value='/usr/bin/nmcli'):
            wifi.launch('connect','Factory','secret');self.wait(wifi)
        self.assertIn('失败',wifi.snapshot()['message'])
        self.assertNotIn('secret',json.dumps(wifi.snapshot()))

    def test_validation_and_busy(self):
        wifi=WifiManager(simulate=True)
        for ssid,password in [('', ''),('a'*33,''),('a','bad\npassword')]:
            with self.assertRaises(ValueError):wifi.launch('connect',ssid,password)
        wifi.state['busy']=True
        with self.assertRaises(ValueError):wifi.launch('scan')


if __name__=='__main__':unittest.main()
