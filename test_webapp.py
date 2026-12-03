import base64
import http.client
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

import webapp


class PasswordTests(unittest.TestCase):
    def request(self, path, password=None):
        server = ThreadingHTTPServer(("127.0.0.1", 0), webapp.Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
            headers = {}
            if password is not None:
                headers["Authorization"] = "Basic " + base64.b64encode(f"anyone:{password}".encode()).decode()
            conn.request("GET", path, headers=headers)
            response = conn.getresponse()
            response.read()
            return response.status
        finally:
            server.shutdown()
            server.server_close()

    def test_no_password_means_open(self):
        with mock.patch.object(webapp, "PASSWORD", ""):
            self.assertEqual(self.request("/"), 200)

    def test_password_is_required_when_set(self):
        with mock.patch.object(webapp, "PASSWORD", "s3cret"):
            self.assertEqual(self.request("/"), 401)
            self.assertEqual(self.request("/", "wrong"), 401)
            self.assertEqual(self.request("/", "s3cret"), 200)
            self.assertEqual(self.request("/files/summary"), 401)
            self.assertEqual(self.request("/healthz"), 200)  # used by start-web.sh


if __name__ == "__main__":
    unittest.main()
