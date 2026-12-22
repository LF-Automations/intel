import unittest

from intel.collector.registry import ADAPTERS, adapter_for_provider, build_handlers


class TestCollectorRegistry(unittest.TestCase):
    def test_so_registra_adaptador_realmente_implementado(self):
        adapter = adapter_for_provider("hn_algolia")
        self.assertEqual(adapter.task_type, "hn_search")
        self.assertEqual(adapter.geographic_scope, "international")
        self.assertFalse(adapter.representative_of_brazilian_smbs)
        self.assertIsNone(adapter_for_provider("tavily"))
        self.assertIn("github_issues", ADAPTERS)
        self.assertIn("stackexchange", ADAPTERS)
        self.assertEqual(set(ADAPTERS), {"hn_algolia", "github_issues", "stackexchange"})

    def test_handler_pode_ser_injetado_sem_alterar_orquestrador(self):
        called = []
        handler = lambda conn, task, *, investigation_id: called.append(
            (conn, task, investigation_id)
        ) or {"ok": True}
        handlers = build_handlers("db", 7, overrides={"hn_search": handler})
        result = handlers["hn_search"]({"id": 1})
        self.assertEqual(result, {"ok": True})
        self.assertEqual(called, [("db", {"id": 1}, 7)])


if __name__ == "__main__":
    unittest.main()
