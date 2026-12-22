import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest import mock

from intel import github_search, governance
from intel.db import connect
from intel.governance import ProviderCoolingDown, ProviderNotAuthorized
from intel.investigations import criar
from intel.migrations import migrate
from intel.safehttp import HttpStatusError, Response

T0 = datetime(2026, 11, 14, 12, 0, 0, tzinfo=timezone.utc)


def issue(identifier="123", *, created="2026-11-13T10:30:00Z", url=None):
    return {
        "id": int(identifier),
        "html_url": url or f"https://github.com/acme/tool/issues/{identifier}",
        "title": "Unattached volume cleanup is difficult",
        "body": "Users report manual work with orphaned volumes.",
        "user": {"login": "public-user"},
        "created_at": created,
    }


class GithubSearchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.conn = connect(Path(tmp.name) / "intel.db")
        self.addCleanup(self.conn.close)
        migrate(self.conn)
        self.inv = criar(self.conn, "Pesquisa GitHub")

    def authorize(self):
        governance.set_enabled(self.conn, github_search.PROVIDER, True, now=T0)

    def test_build_url_aplica_issue_date_limit_and_page_filters(self):
        url = github_search.build_url(
            "orphaned EBS", limit=15, page=1,
            since="2026-01-01", until="2026-11-14", date_mode="strict",
            sort="comments",
        )
        parsed = parse_qs(urlsplit(url).query)
        self.assertEqual(urlsplit(url).hostname, "api.github.com")
        self.assertEqual(parsed["q"][0], "orphaned EBS is:issue in:title,body created:>=2026-01-01 created:<=2026-11-14")
        self.assertEqual(parsed["per_page"], ["15"])
        self.assertEqual(parsed["page"], ["2"])
        self.assertEqual(parsed["sort"], ["comments"])

    def test_recusa_query_sort_period_and_limit_invalidos(self):
        with self.assertRaises(github_search.SearchError):
            github_search.validate_query("  ")
        with self.assertRaises(github_search.SearchError):
            github_search.validate_query("x" * 181)
        with self.assertRaises(github_search.SearchError):
            github_search.build_url("AWS", limit=51)
        with self.assertRaises(github_search.SearchError):
            github_search.build_url("AWS", sort="unsupported")
        with self.assertRaises(github_search.SearchError):
            github_search.build_url("AWS", since="2026-02-30")

    def test_parser_exclui_pull_requests_urls_invalidas_and_normalizes_fields(self):
        self.assertIsNone(github_search.parse_issue({**issue(), "pull_request": {"url": "x"}}))
        self.assertIsNone(github_search.parse_issue(issue(url="https://github.com.evil.test/steal")))
        parsed = github_search.parse_issue(issue())
        self.assertEqual(parsed.external_id, "123")
        self.assertEqual(parsed.kind, "issue")
        self.assertEqual(parsed.author, "public-user")
        self.assertEqual(parsed.published_at, "2026-11-13T10:30:00Z")
        self.assertIn("orphaned volumes", parsed.text)

    def test_search_deduplicates_and_exposes_incomplete_results(self):
        self.authorize()
        calls = []
        data = {"total_count": 8, "incomplete_results": True,
                "items": [issue("1"), issue("1"), issue("2", created="2025-12-31T00:00:00Z"),
                          {"id": 3, "pull_request": {}, "html_url": "https://github.com/a/b/pull/3"}]}
        result = github_search.search(
            self.conn, "orphaned EBS", since="2026-01-01", date_mode="strict",
            investigation_id=self.inv, fetch=lambda url, policy: calls.append((url, policy)) or data,
            now=T0,
        )
        self.assertEqual(result.total, 8)
        self.assertEqual(len(result.hits), 1)
        self.assertTrue(result.diagnostics["incomplete_results"])
        self.assertEqual(result.diagnostics["duplicates_in_page"], 1)
        self.assertEqual(result.diagnostics["temporal_drops"], 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(governance.usage_summary(self.conn, github_search.PROVIDER, T0)[0]["used"], 1)

    def test_external_attempt_callback_runs_after_authorization_before_fetch(self):
        self.authorize()
        events = []
        data = {"total_count": 1, "items": [issue("81")]}
        result = github_search.search(
            self.conn, "orphaned EBS", investigation_id=self.inv,
            fetch=lambda url, policy: events.append("fetch") or data,
            on_request_start=lambda: events.append("start"), now=T0,
        )
        self.assertEqual(len(result.hits), 1)
        self.assertEqual(events, ["start", "fetch"])

    def test_success_response_preserves_rate_limit_headers_and_missing_total(self):
        self.authorize()
        body = json.dumps({"items": [issue("9")]}).encode("utf-8")
        response = Response(
            status=200, url=github_search.API_URL, content_type="application/json",
            body=body,
            headers={
                "x-ratelimit-limit": "60",
                "x-ratelimit-remaining": "41",
                "x-ratelimit-reset": "1794657600",
            },
        )
        with mock.patch("intel.github_search.safehttp.fetch", return_value=response):
            result = github_search.search(self.conn, "orphaned EBS", now=T0)
        self.assertFalse(result.diagnostics["total_count_available"])
        self.assertEqual(result.total, 1)
        self.assertEqual(result.diagnostics["rate_limit_limit"], 60)
        self.assertEqual(result.diagnostics["rate_limit_remaining"], 41)
        self.assertEqual(result.diagnostics["rate_limit_reset_epoch"], 1794657600)

    def test_no_authorization_means_no_request_and_no_quota(self):
        def forbidden(*args):
            raise AssertionError("network must not be used before consent")
        with self.assertRaises(ProviderNotAuthorized):
            github_search.search(self.conn, "AWS", fetch=forbidden, now=T0)
        self.assertEqual(governance.usage_summary(self.conn, github_search.PROVIDER, T0)[0]["used"], 0)

    def test_http_rate_limit_persists_cooldown_and_blocks_next_call(self):
        self.authorize()
        error = HttpStatusError(403, github_search.API_URL, {"Retry-After": "90"})
        with mock.patch("intel.github_search.safehttp.fetch", side_effect=error):
            with self.assertRaisesRegex(github_search.SearchError, "Pausa local de 90"):
                github_search.search(self.conn, "AWS orphan", now=T0, investigation_id=self.inv)
        self.assertEqual(governance.cooldown_remaining(self.conn, github_search.PROVIDER, T0), 90)
        with mock.patch("intel.github_search.safehttp.fetch") as fetch:
            with self.assertRaises(ProviderCoolingDown):
                github_search.search(
                    self.conn, "AWS orphan", now=T0, investigation_id=self.inv
                )
            fetch.assert_not_called()
        self.assertEqual(governance.usage_summary(self.conn, github_search.PROVIDER, T0)[0]["used"], 1)


if __name__ == "__main__":
    unittest.main()
