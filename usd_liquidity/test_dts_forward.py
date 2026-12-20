from base64 import b64decode
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from collect_dts_forward import ENDPOINT, NoRedirect, QUERY, collect
from official_sources import TGA_CLOSE

RESPONSE = {
    "record_date": "2026-12-17", "account_type": TGA_CLOSE,
    "open_today_bal": "902930", "close_today_bal": "1",
}
BODY = json.dumps({"data": [RESPONSE]}).encode()


class DTSForwardTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.output = Path(temp) / "captures"
        self.opener = self.enterContext(patch("collect_dts_forward.build_opener"))
        self.response = self.opener.return_value.open.return_value.__enter__.return_value
        self.response.status = 200
        self.response.read.return_value = BODY

    def test_success_captures_only_dts_and_preserves_raw_bytes_and_units(self):
        batch = json.loads(collect(self.output).read_bytes())
        self.assertEqual(batch["sha256"], sha256(BODY).hexdigest())
        self.assertEqual(b64decode(batch["response_body_base64"]), BODY)
        self.assertEqual(batch["observation"], {
            "record_date": "2026-12-17", "tga_close": "902930", "unit": "usd_million",
        })
        self.assertEqual(datetime.fromisoformat(batch["captured_at_utc"]).utcoffset(), timedelta(0))
        request = self.opener.return_value.open.call_args.args[0]
        self.assertEqual(batch["request"], {"method": "GET", "url": request.full_url})
        self.assertEqual(request.full_url.partition("?")[0], ENDPOINT)
        self.assertEqual(parse_qs(urlsplit(request.full_url).query), {k: [str(v)] for k, v in QUERY.items()})
        self.assertEqual(len(list(self.output.iterdir())), 1)

    def test_repeated_response_appends_and_preserves_previous_batch(self):
        first = collect(self.output)
        original = first.read_bytes()
        second = collect(self.output)
        self.assertNotEqual(first, second)
        self.assertEqual(set(self.output.iterdir()), {first, second})
        self.assertEqual(first.read_bytes(), original)
        self.assertEqual(json.loads(original)["sha256"], json.loads(second.read_bytes())["sha256"])

    def test_unapproved_destination_fails_before_network(self):
        for endpoint in (
            "https://example.invalid/dts",
            ENDPOINT.replace("https:", "http:"),
            ENDPOINT.replace(".gov/", ".gov.example.invalid/"),
            ENDPOINT.replace(".gov/", ".gov@example.invalid/"),
            ENDPOINT + "/other",
        ):
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                collect(self.output, endpoint)
        self.opener.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_redirect_handler_declines_redirects(self):
        collect(self.output)
        proxy, handler = self.opener.call_args.args
        self.assertEqual(proxy.proxies, {})
        self.assertIsInstance(handler, NoRedirect)
        self.assertIsNone(handler.redirect_request(None, None, 302, "", {}, "https://example.invalid/"))

    def test_bad_payload_never_publishes_a_batch(self):
        for body in (
            b'{"data": [', b'{}', b'{"data": []}', b'{"data": [{}]}',
            json.dumps({"data": [RESPONSE | {"open_today_bal": None}]}).encode(),
            json.dumps({"data": [RESPONSE | {"account_type": "Other"}]}).encode(),
            json.dumps({"data": [RESPONSE | {"open_today_bal": "NaN"}]}).encode(),
        ):
            with self.subTest(body=body), self.assertRaisesRegex(ValueError, "Invalid DTS response"):
                self.response.read.return_value = body
                collect(self.output)
        self.assertFalse(self.output.exists())
