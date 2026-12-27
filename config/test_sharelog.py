"""The web process logs every visit. The share token in that line is the anonymous credential."""
import logging
import tempfile
from datetime import timedelta
from io import StringIO
from pathlib import Path

from django.test import SimpleTestCase
from gunicorn.config import Config

from config.sharelog import ShareLogger, install_share_log_filter, redact_share_secret

TOKEN = "Ab_" + ("x" * 40)  # 43 chars, the shape PinnedViewShare issues


class _Response:
    def __init__(self, status):
        self.status = status
        self.sent = 80
        self.headers = [("Content-Type", "text/html")]


def _environ(path, *, referer="-", header=None):
    environ = {
        "REMOTE_ADDR": "10.0.0.8",
        "REQUEST_METHOD": "GET",
        "RAW_URI": path,
        "SERVER_PROTOCOL": "HTTP/1.1",
        "PATH_INFO": path.split("?", 1)[0],
        "QUERY_STRING": path.split("?", 1)[1] if "?" in path else "",
        "HTTP_REFERER": referer,
        "HTTP_USER_AGENT": "pinned-share",
    }
    if header:
        environ["HTTP_HX_REQUEST"] = header
    return environ


class ShareLogTests(SimpleTestCase):
    def setUp(self):
        self.access_path = Path(tempfile.mkstemp(prefix="share-access-")[1])
        self.error_path = Path(tempfile.mkstemp(prefix="share-error-")[1])
        cfg = Config()
        cfg.set("accesslog", str(self.access_path))
        cfg.set("errorlog", str(self.error_path))
        self.logger = ShareLogger(cfg)

    def tearDown(self):
        for log in (self.logger.access_log, self.logger.error_log):
            for handler in list(log.handlers):
                handler.close()
                log.removeHandler(handler)
        self.access_path.unlink(missing_ok=True)
        self.error_path.unlink(missing_ok=True)

    def _access(self, path, status="200", referer="-"):
        self.logger.access(_Response(status), [], _environ(path, referer=referer, header="true"), timedelta(milliseconds=3))
        for handler in self.logger.access_log.handlers:
            handler.flush()
        return self.access_path.read_text()

    def test_page_poll_and_failed_requests_omit_the_token(self):
        path = f"/s/{TOKEN}/"
        # The page and its data poll are both logged. A miss is logged too.
        text = self._access(path)
        text = self._access(f"{path}data/")
        text = self._access(path, status="404")
        text = self._access(f"/s/{TOKEN}/?wait=1", status="500")
        text = self._access("/s/abc/", status="404")
        self.assertNotIn(TOKEN, text)
        self.assertNotIn("/s/abc/", text)
        self.assertIn('GET /s/[redacted]/ HTTP/1.1', text)
        self.assertIn('GET /s/[redacted]/data/ HTTP/1.1', text)
        self.assertIn('GET /s/[redacted]/?wait=1 HTTP/1.1', text)
        health = self._access("/healthz")
        self.assertIn("GET /healthz HTTP/1.1", health)
        referred = self._access("/healthz", referer=f"https://agora.junglestem.jstem.io/s/{TOKEN}/")
        self.assertNotIn(TOKEN, referred)
        self.assertIn("https://agora.junglestem.jstem.io/s/[redacted]/", referred)

    def test_the_error_line_for_a_failed_request_omits_the_token(self):
        try:
            raise RuntimeError("worker failed")
        except RuntimeError:
            self.logger.exception("Error handling request %s %s", "GET", f"/s/{TOKEN}/")
        for handler in self.logger.error_log.handlers:
            handler.flush()
        text = self.error_path.read_text()
        self.assertNotIn(TOKEN, text)
        self.assertIn("Error handling request GET /s/[redacted]/", text)

    def test_a_django_not_found_line_omits_the_token(self):
        install_share_log_filter()
        stream = StringIO()
        handler = logging.StreamHandler(stream)
        logger = logging.getLogger("django.request")
        logger.addHandler(handler)
        previous = logger.level
        logger.setLevel(logging.WARNING)
        try:
            logger.warning("Not Found: %s", f"/s/{TOKEN}/")
        finally:
            logger.removeHandler(handler)
            handler.close()
            logger.setLevel(previous)
        self.assertNotIn(TOKEN, stream.getvalue())
        self.assertIn("Not Found: /s/[redacted]/", stream.getvalue())

    def test_other_paths_that_contain_s_are_left_intact(self):
        self.assertEqual(redact_share_secret("/healthz"), "/healthz")
        self.assertEqual(redact_share_secret("/api/s/keep-this"), "/api/s/keep-this")
        self.assertEqual(redact_share_secret("/organizations/sites/"), "/organizations/sites/")
        self.assertEqual(redact_share_secret(f"/s/{TOKEN}/"), "/s/[redacted]/")
        self.assertEqual(redact_share_secret("/s/[redacted]/"), "/s/[redacted]/")
        self.assertEqual(redact_share_secret(f"/client-intake/r/{TOKEN}/"), "/client-intake/r/[redacted]/")
        self.assertEqual(redact_share_secret(f"/client-intake/?issued={TOKEN}"), "/client-intake/?issued=[redacted]")
        self.assertEqual(redact_share_secret("/client-intake/"), "/client-intake/")
        self.assertEqual(redact_share_secret("/client-intake/r/short/"), "/client-intake/r/short/")
        self.assertNotIn(TOKEN, redact_share_secret(f"GET /client-intake/r/{TOKEN}/field/ HTTP/1.1"))
