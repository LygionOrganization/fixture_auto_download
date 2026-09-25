"""Repeated batches reuse real service sequencing, with fake hardware."""
import threading
import unittest
from unittest.mock import Mock
from fixture_service import FixtureError
import test_gui as helpers


class EnduranceTests(unittest.TestCase):
    setUp = helpers.ServiceTests.setUp
    wait = helpers.ServiceTests.wait
    initialize = helpers.ServiceTests.initialize

    def test_five_batches_park_every_time_and_accumulate(self):
        self.initialize()
        self.hw.calls.clear()
        self.service.start_endurance(5)
        self.wait()
        state = self.service.snapshot()
        t = state['endurance']
        self.assertEqual(self.hw.calls, ['batch', 'parked'] * 5)
        self.assertEqual((t['finished'], t['completed'], t['success'], t['failed']), (5, 10, 5, 5))
        self.assertEqual(t['failure_rate'], 50)
        self.assertEqual(t['status'], 'complete')
        self.assertIsNone(state['alert_id'])
        self.assertFalse(state['busy'])
        self.service.start_batch()
        self.wait()
        self.assertEqual(self.service.snapshot()['endurance'], t)
        self.assertEqual(self.service.snapshot()['completed'], 2)

    def test_stop_waits_for_current_board_and_parks_once(self):
        self.initialize()
        entered, release = threading.Event(), threading.Event()
        calls = []
        def batch(progress_callback, stop_requested):
            calls.append('batch')
            progress_callback(0, 0, 'running')
            entered.set()
            release.wait(2)
            progress_callback(0, 0, 'failed')
            self.assertTrue(stop_requested())
            progress_callback(None, None, 'parking')
            calls.append('parked')
        self.hw.all_download = batch
        self.service.start_endurance(5)
        try:
            self.assertTrue(entered.wait(1))
            for action in [lambda:self.service.start_endurance(2), self.service.start_batch,
                           lambda:self.service.select_model('test_b'), self.service.initialize]:
                with self.assertRaises(FixtureError):
                    action()
            self.service.stop()
        finally:
            release.set()
            self.wait()
        t = self.service.snapshot()['endurance']
        self.assertEqual(calls, ['batch', 'parked'])
        self.assertEqual((t['status'], t['finished'], t['completed'], t['failure_rate']), ('stopped', 0, 1, 100))
        self.assertIsNone(self.service.snapshot()['alert_id'])

    def test_motion_error_aborts_remaining_cycles(self):
        self.initialize()
        self.hw.all_download = Mock(side_effect=TimeoutError('parking failed'))
        self.service.start_endurance(5)
        self.wait()
        self.hw.all_download.assert_called_once()
        s = self.service.snapshot()
        self.assertEqual(s['endurance']['status'], 'error')
        self.assertEqual(s['endurance']['finished'], 0)
        self.assertIsNone(s['endurance']['failure_rate'])
        self.assertFalse(s['initialized'])

    def test_invalid_counts_and_not_ready(self):
        for count in [None, True, 0, -1, 1.5, '5', 100001]:
            with self.assertRaises(FixtureError):
                self.service.start_endurance(count)
        with self.assertRaises(FixtureError):
            self.service.start_endurance(5)
        self.assertIsNone(self.service.snapshot()['endurance'])
