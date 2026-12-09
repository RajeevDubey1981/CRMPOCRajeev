import unittest
from unittest.mock import patch

from app.services import delhivery_b2b as d


class Reply:
    def __init__(self, code, body):
        self.status_code, self.ok, self._body, self.text = code, code < 400, body, str(body)

    def json(self):
        return self._body


class DelhiveryTest(unittest.TestCase):
    def setUp(self):
        d._token, d._blocked_until = None, 0.0
        self.patches = [patch.object(d.settings, "delhivery_b2b_username", "u"),
                        patch.object(d.settings, "delhivery_b2b_password", "p")]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def test_logs_in_once_and_reuses_token(self):
        with patch.object(d.requests, "post", return_value=Reply(200, {"data": {"jwt": "T"}})) as post, \
                patch.object(d.requests, "get", return_value=Reply(200, {"status": "DELIVERED"})) as get:
            d.track_lr("220110457")
            d.track_lr("220110457")
        self.assertEqual(post.call_count, 1)
        self.assertEqual(get.call_args.kwargs["headers"], {"Authorization": "Bearer T"})

    def test_wrong_password_is_not_retried(self):
        with patch.object(d.requests, "post", return_value=Reply(401, {})) as post:
            for _ in range(2):
                with self.assertRaises(d.DelhiveryError):
                    d.track_lr("220110457")
        self.assertEqual(post.call_count, 1)


if __name__ == "__main__":
    unittest.main()
