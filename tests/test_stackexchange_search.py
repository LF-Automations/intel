import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest import mock

from intel import governance, stackexchange_search
from intel.db import connect
from intel.governance import ProviderCoolingDown, ProviderNotAuthorized
from intel.investigations import criar
from intel.migrations import migrate
from intel.safehttp import HttpStatusError

T0 = datetime(2026, 11, 14, 12, 0, 0, tzinfo=timezone.utc)
CREATED = int(datetime(2026, 11, 13, 10, 0, tzinfo=timezone.utc).timestamp())


def question(identifier=101, *, created=CREATED, link=None):
    return {
        "question_id": identifier,
        "link": link or f"https://stackoverflow.com/questions/{identifier}/example",
        "title": "How to find unused AWS EBS volumes?",
        "body": "<p>I need to <b>identify</b> unused volumes.</p><script>not content</script>",
        "owner": {"display_name": "Public User"},
        "tags": ["amazon-web-services", "ebs"],
        "creation_date": created,
        "score": 7,
    }


class StackExchangeSearchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.conn = connect(Path(tmp.name) / "intel.db")
        self.addCleanup(self.conn.close)
        migrate(self.conn)
        self.inv = criar(self.conn, "Pesquisa Stack Exchange")

    def authorize(self):
        governance.set_enabled(self.conn, stackexchange_search.PROVIDER, True, now=T0)

    def test_build_url_uses_allowed_site_dates_and_body_filter(self):
        url = stackexchange_search.build_url(
            "unused EBS", site="serverfault", limit=15, page=1,
            since="2026-01-01", until="2026-11-14", date_mode="strict", sort="votes",
        )
        parsed = parse_qs(urlsplit(url).query)
        self.assertEqual(urlsplit(url).hostname, "api.stackexchange.com")
        self.assertEqual(parsed["site"], ["serverfault"])
        self.assertEqual(parsed["q"], ["unused EBS"])
        self.assertEqual(parsed["page"], ["2"])
        self.assertEqual(parsed["pagesize"], ["15"])
        self.assertEqual(parsed["sort"], ["votes"])
        self.assertEqual(parsed["filter"], ["withbody"])
        self.assertIn("fromdate", parsed)
        self.assertIn("todate", parsed)

    def test_site_portugues_e_validado_e_preserva_dominio(self):
        url = stackexchange_search.build_url(
            "nota fiscal", site="pt.stackoverflow", limit=10, sort="relevance"
        )
        parsed = parse_qs(urlsplit(url).query)
        self.assertEqual(parsed["site"], ["pt.stackoverflow"])
        localized = question(link="https://pt.stackoverflow.com/questions/101/exemplo")
        result = stackexchange_search.parse_question(localized, site="pt.stackoverflow")
        self.assertIsNotNone(result)
        self.assertEqual(result.external_id, "101")
        self.assertIsNone(stackexchange_search.parse_question(localized, site="stackoverflow"))

    def test_rejects_unsupported_sites_sorts_and_limits(self):
        with self.assertRaises(stackexchange_search.SearchError):
            stackexchange_search.build_url("AWS", site="meta")
        with self.assertRaises(stackexchange_search.SearchError):
            stackexchange_search.build_url("AWS", sort="unsupported")
        with self.assertRaises(stackexchange_search.SearchError):
            stackexchange_search.build_url("AWS", limit=51)

    def test_parser_requires_expected_site_and_converts_html_to_text(self):
        self.assertIsNone(question and stackexchange_search.parse_question(
            question(link="https://stackoverflow.com.evil.test/questions/1")
        ))
        parsed = stackexchange_search.parse_question(question())
        self.assertEqual(parsed.external_id, "101")
        self.assertEqual(parsed.kind, "question")
        self.assertEqual(parsed.author, "Public User")
        self.assertIn("identify", parsed.text)
        self.assertNotIn("not content", parsed.text)
        self.assertEqual(parsed.published_at, "2026-11-13T10:00:00Z")

    def test_search_deduplicates_filters_dates_and_records_backoff(self):
        self.authorize()
        data = {
            "items": [question(101), question(101), question(102, created=1_600_000_000)],
            "has_more": True,
            "quota_remaining": 1234,
            "quota_max": 10000,
            "backoff": 45,
        }
        result = stackexchange_search.search(
            self.conn, "unused EBS", since="2026-01-01", date_mode="strict",
            investigation_id=self.inv, fetch=lambda url, policy: data, now=T0,
        )
        self.assertEqual(len(result.hits), 1)
        self.assertEqual(result.diagnostics["duplicates_in_page"], 1)
        self.assertEqual(result.diagnostics["temporal_drops"], 1)
        self.assertEqual(result.diagnostics["quota_remaining"], 1234)
        self.assertTrue(result.diagnostics["has_more"])
        self.assertEqual(governance.cooldown_remaining(self.conn, stackexchange_search.PROVIDER, T0), 45)
        with self.assertRaises(ProviderCoolingDown):
            stackexchange_search.search(self.conn, "unused EBS", now=T0)

    def test_external_attempt_callback_runs_after_authorization_before_fetch(self):
        self.authorize()
        events = []
        data = {"items": [question(808)], "has_more": False}
        result = stackexchange_search.search(
            self.conn, "unused EBS", investigation_id=self.inv,
            fetch=lambda url, policy: events.append("fetch") or data,
            on_request_start=lambda: events.append("start"), now=T0,
        )
        self.assertTrue(result.hits)
        self.assertEqual(events, ["start", "fetch"])

    def test_no_authorization_means_no_request_and_no_quota(self):
        def forbidden(*args):
            raise AssertionError("network must not be used before consent")
        with self.assertRaises(ProviderNotAuthorized):
            stackexchange_search.search(self.conn, "AWS", fetch=forbidden, now=T0)
        self.assertEqual(governance.usage_summary(self.conn, stackexchange_search.PROVIDER, T0)[0]["used"], 0)

    def test_http_rate_limit_persists_cooldown(self):
        self.authorize()
        error = HttpStatusError(429, stackexchange_search.API_URL, {"Retry-After": "75"})
        with mock.patch("intel.stackexchange_search.safehttp.fetch", side_effect=error):
            with self.assertRaisesRegex(stackexchange_search.SearchError, "Pausa local de 75"):
                stackexchange_search.search(self.conn, "AWS", now=T0, investigation_id=self.inv)
        self.assertEqual(governance.cooldown_remaining(self.conn, stackexchange_search.PROVIDER, T0), 75)


if __name__ == "__main__":
    unittest.main()
