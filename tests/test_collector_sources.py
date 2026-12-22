import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from intel import governance, search_store
from intel.collector.github import collect_task as collect_github
from intel.collector.stackexchange import collect_task as collect_stackexchange
from intel.db import connect
from intel.investigations import criar
from intel.migrations import migrate
from intel.orchestrator.store import claim_next_task, create_run, list_tasks
from intel.planner.core import build_plan

T0 = datetime(2026, 11, 14, 12, 0, tzinfo=timezone.utc)


class CollectorSourcesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.conn = connect(Path(tmp.name) / "intel.db")
        self.addCleanup(self.conn.close)
        migrate(self.conn)
        self.inv = criar(self.conn, "Cloud public sources")

    def test_github_task_is_persisted_in_existing_search_store_and_is_idempotent(self):
        governance.set_enabled(self.conn, "github_issues", True, now=T0)
        plan = build_plan("orphaned EBS", sources=("github_issues",))
        run_id = create_run(self.conn, self.inv, plan)
        task = dict(claim_next_task(self.conn, run_id))
        payload = json.loads(task["payload_json"])
        task["payload"] = payload
        data = {"total_count": 1, "incomplete_results": False, "items": [{
            "id": 7654321,
            "html_url": "https://github.com/acme/cloud/issues/12",
            "title": "Find unattached EBS volumes",
            "body": "The cleanup is still manual.",
            "user": {"login": "maintainer"},
            "created_at": "2026-11-13T10:00:00Z",
        }]}
        calls = []
        first = collect_github(
            self.conn, task, investigation_id=self.inv,
            fetch=lambda url, policy: calls.append(url) or data, now=T0,
        )
        second = collect_github(
            self.conn, task, investigation_id=self.inv,
            fetch=lambda url, policy: self.fail("idempotent collector should not call API"), now=T0,
        )
        self.assertFalse(first["reused_persisted_result"])
        self.assertTrue(second["reused_persisted_result"])
        self.assertEqual(first["saved_hits"], 1)
        self.assertEqual(len(calls), 1)
        saved = search_store.get_run_for_task(self.conn, task["id"])
        self.assertEqual(saved["provider"], "github_issues")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM search_document WHERE provider='github_issues'").fetchone()[0], 1)
        params = json.loads(saved["params"])
        self.assertEqual(params["provider_diagnostics"]["valid_items"], 1)
        self.assertEqual(params["metrics"]["total_scope"], "search_count")
        self.assertEqual(params["metrics"]["api_total_hits"], 1)
        self.assertIn("result_quality", params)
        self.assertEqual(params["result_quality"]["discarded_hits"], 0)

    def test_stackexchange_task_persists_question_and_source_options(self):
        governance.set_enabled(self.conn, "stackexchange", True, now=T0)
        plan = build_plan("orphaned EBS", sources=("stackexchange",))
        run_id = create_run(self.conn, self.inv, plan)
        task = dict(claim_next_task(self.conn, run_id))
        payload = json.loads(task["payload_json"])
        task["payload"] = payload
        self.assertEqual(payload["source_options"]["site"], "serverfault")
        data = {"items": [{
            "question_id": 765,
            "link": "https://serverfault.com/questions/765/orphaned-ebs",
            "title": "How to identify unused EBS?",
            "body": "<p>Our team uses a <b>manual</b> process.</p>",
            "owner": {"display_name": "Cloud Admin"},
            "tags": ["amazon-web-services", "ebs"],
            "creation_date": int(T0.timestamp()),
            "score": 4,
        }], "has_more": False, "quota_remaining": 9999}
        result = collect_stackexchange(
            self.conn, task, investigation_id=self.inv,
            fetch=lambda url, policy: data, now=T0,
        )
        self.assertEqual(result["provider"], "stackexchange")
        self.assertEqual(result["saved_hits"], 1)
        saved = search_store.get_run_for_task(self.conn, task["id"])
        self.assertEqual(saved["provider"], "stackexchange")
        row = self.conn.execute("SELECT title, text FROM search_document WHERE provider='stackexchange'").fetchone()
        self.assertIn("manual", row["text"])
        params = json.loads(saved["params"])
        self.assertEqual(params["metrics"]["total_scope"], "current_page")
        self.assertIsNone(params["metrics"]["api_total_hits"])
        self.assertIsNone(params["metrics"]["page_coverage_pct"])

    def test_plan_creates_registered_task_types_and_persists_provider_options(self):
        plan = build_plan("AWS orphaned resources", sources=("github_issues", "stackexchange"))
        run_id = create_run(self.conn, self.inv, plan)
        tasks = list_tasks(self.conn, run_id)
        self.assertEqual({row["task_type"] for row in tasks}, {
            "github_issue_search", "stackexchange_search",
        })
        payloads = [json.loads(row["payload_json"]) for row in tasks]
        self.assertTrue(all("source_options" in item for item in payloads))


if __name__ == "__main__":
    unittest.main()
