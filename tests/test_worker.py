import threading
import unittest
from music_upgrader.worker import AcquisitionRunner, UnavailableWorker


class WorkerTests(unittest.TestCase):
    def test_unproven_worker_cannot_become_ready(self):
        result = UnavailableWorker().readiness()
        self.assertFalse(result['ready'])
        self.assertTrue(any('Tidarr' in reason for reason in result['reasons']))

    def test_runner_stops_on_unexpected_failure_without_retry(self):
        class Broken:
            runner_error = False
            calls = 0
            def step(self):
                self.calls += 1
                raise ValueError('must never reach logs')
        service = Broken(); runner = AcquisitionRunner(service, 0.001)
        with self.assertLogs(level='ERROR') as logs:
            runner.start(); runner._thread.join(timeout=2); runner.stop()
        self.assertEqual(service.calls, 1)
        self.assertTrue(service.runner_error)
        self.assertNotIn('must never reach logs', str(logs.output))
        with self.assertRaises(RuntimeError): runner.start()
