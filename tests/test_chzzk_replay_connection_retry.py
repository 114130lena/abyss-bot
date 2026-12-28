import unittest
from unittest.mock import Mock, patch
import requests
import chzzk_replay_notifier as replay

class ReplayConnectionRetryTests(unittest.TestCase):
    def response(self):
        response = Mock()
        response.json.return_value = {"code": 200, "content": {"data": []}}
        return response

    def test_transient_disconnect_recovers_without_failure(self):
        with patch.object(replay._SESSION, "get", side_effect=[requests.ConnectionError("remote disconnected"), self.response()]) as get, patch.object(replay.time, "sleep") as sleep:
            self.assertEqual(replay.fetch_replays("test"), [])
            self.assertEqual(get.call_count, 2)
            sleep.assert_called_once_with(1)

    def test_exhausted_transport_retries_raise(self):
        with patch.object(replay._SESSION, "get", side_effect=requests.ConnectionError("remote disconnected")) as get, patch.object(replay.time, "sleep") as sleep:
            with self.assertRaises(requests.ConnectionError):
                replay.fetch_replays("test")
            self.assertEqual(get.call_count, 3)
            self.assertEqual([c.args[0] for c in sleep.call_args_list], [1, 2])

    def test_http_error_does_not_retry(self):
        response = self.response()
        response.raise_for_status.side_effect = requests.HTTPError("429")
        with patch.object(replay._SESSION, "get", return_value=response) as get, patch.object(replay.time, "sleep") as sleep:
            with self.assertRaises(requests.HTTPError):
                replay.fetch_replays("test")
            get.assert_called_once()
            sleep.assert_not_called()

    def test_timeout_then_recovery(self):
        with patch.object(replay._SESSION, "get", side_effect=[requests.Timeout(), self.response()]) as get, patch.object(replay.time, "sleep"):
            self.assertEqual(replay.fetch_replays("test"), [])
            self.assertEqual(get.call_count, 2)

if __name__ == "__main__":
    unittest.main()
