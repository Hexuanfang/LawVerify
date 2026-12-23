import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

from desktop_backend.gateway import CLOUD_REQUEST_LIMIT, cloud_request_slot


class GatewayCapacityTests(unittest.TestCase):
    def test_slot_releases_after_success_failure_and_queue_timeout(self):
        ready = Barrier(CLOUD_REQUEST_LIMIT + 1, timeout=2)
        release = Event()

        def hold():
            with cloud_request_slot(2):
                ready.wait()
                release.wait(2)

        with ThreadPoolExecutor(max_workers=CLOUD_REQUEST_LIMIT) as pool:
            futures = [pool.submit(hold) for _ in range(CLOUD_REQUEST_LIMIT)]
            ready.wait()
            try:
                with self.assertRaises(TimeoutError):
                    with cloud_request_slot(0.01):
                        self.fail("容量不足时不能进入云端请求")
            finally:
                release.set()
            for future in futures:
                future.result(timeout=2)
        with self.assertRaises(ValueError):
            with cloud_request_slot(1):
                raise ValueError("模拟传输失败")
        with cloud_request_slot(1) as remaining:
            self.assertGreater(remaining, 0)
