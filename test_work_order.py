"""Work order lifecycle, administrator changes during motion and upload gating."""
import json
import threading
import unittest

import test_gui
from fixture_service import FixtureService, FixtureError


class WorkOrderTests(unittest.TestCase):
    setUp = test_gui.ServiceTests.setUp
    initialize = test_gui.ServiceTests.initialize
    wait = test_gui.ServiceTests.wait

    def records(self):
        with self.service.uploader.connect() as db:
            return [json.loads(r[0]) for r in db.execute('SELECT payload FROM queue ORDER BY rowid')]

    def test_unassigned_alert_can_be_dismissed_and_download_without_server_config(self):
        self.service.config.update(fixture_sn='',server_ip='')
        self.assertEqual(self.service.snapshot()['work_order'],'')
        self.service.acknowledge_work_order(1)
        self.assertIsNone(self.service.snapshot()['work_order_alert_id'])
        self.initialize();self.service.start_batch();self.wait()
        self.assertEqual(self.service.snapshot()['phase'],'complete')
        self.assertEqual(self.records(),[])
        self.service.start_endurance(2);self.wait()
        self.assertEqual(self.service.snapshot()['endurance']['finished'],2)
        self.assertEqual(self.records(),[])
        self.assertIsNone(self.service.snapshot()['work_order_alert_id'])

    def test_restart_resets_order_while_queued_result_retains_identity(self):
        before=(self.root/'config.json').read_bytes()
        self.service.set_work_order('gcp26082702')
        self.assertEqual(self.service.snapshot()['work_order'],'GCP26082702')
        self.assertIsNone(self.service.snapshot()['work_order_alert_id'])
        self.initialize();self.service.start_batch();self.wait()
        self.assertEqual((self.root/'config.json').read_bytes(),before)
        restarted=FixtureService(self.root, factory=lambda:self.hw, port_scanner=self.service.port_scanner)
        self.assertEqual(restarted.snapshot()['work_order'],'')
        self.assertEqual(restarted.snapshot()['work_order_alert_id'],1)
        self.assertEqual(restarted.snapshot()['upload']['pending'],1)
        self.assertEqual(self.records()[0]['work_order'],'GCP26082702')

    def test_change_assign_or_clear_during_download_uses_completion_order(self):
        self.initialize()
        original_download=self.hw.all_download
        for initial,current in [('GCP26082702','SCE26091801'),('','GCP26082702'),('GCP26082702','')]:
            self.service.set_work_order(initial)
            entered,release=threading.Event(),threading.Event()
            def download(**kwargs):
                entered.set();release.wait(3);return original_download(**kwargs)
            self.hw.all_download=download
            count=len(self.records())
            self.service.start_batch()
            try:
                self.assertTrue(entered.wait(1))
                self.assertTrue(self.service.snapshot()['busy'])
                self.service.set_work_order(current)
            finally:
                release.set();self.wait()
            self.assertEqual(self.service.snapshot()['phase'],'complete')
            self.assertEqual(len(self.records()),count+bool(current))
            if current:self.assertEqual(self.records()[-1]['work_order'],current)

    def test_clear_warns_again_and_stale_ack_cannot_dismiss_new_warning(self):
        self.service.set_work_order('GCP26082702');self.service.set_work_order('')
        current=self.service.snapshot()['work_order_alert_id']
        self.service.acknowledge_work_order(1)
        self.assertEqual(self.service.snapshot()['work_order_alert_id'],current)
        self.service.acknowledge_work_order(current)
        self.assertIsNone(self.service.snapshot()['work_order_alert_id'])

    def test_invalid_order_does_not_change_current_value(self):
        self.service.set_work_order('D01_ORDER-01')
        for value in [None, True, 123, 'A'*65, 'bad order', '<script>', '工单01']:
            with self.assertRaises(FixtureError):self.service.set_work_order(value)
            self.assertEqual(self.service.snapshot()['work_order'],'D01_ORDER-01')


if __name__=='__main__':unittest.main()
