"""Administrator checks on the actual installed Horizon commands."""
import unittest

from radar.native import probe_cli


class NativeTest(unittest.TestCase):
    def test_isolated_wizard_run_and_test_recipients(self):
        report = probe_cli()
        self.assertEqual(report["profile"], "tech-news")
        self.assertIn("2 fetched, 2 after merging", report["log"])
        self.assertIn("Atlas", report["markdown"])
        self.assertEqual(report["recipients"], ["hook.invalid", "ilinkai.weixin.qq.com"])

    def test_stdio_pipeline_stages_size_limits_history_and_resources(self):
        from radar.native import probe_mcp

        report = probe_mcp()
        self.assertEqual(len(report["tools"]), 13)
        self.assertEqual(len(report["resources"]), 7)
        self.assertEqual(report["recipients"], ["hook.invalid"])
        self.assertEqual(report["stages"], {"raw": 2, "scored": 2, "filtered": 2, "enriched": 2})
        self.assertEqual(report["limited"], {"count": 2, "returned": 1, "truncated": True})
        self.assertEqual(report["runs"], 2)
        self.assertIn("Atlas", report["summary"])

    def test_inventory_evidence_links_reference_real_tests(self):
        import ast
        import re
        from radar.horizon import ROOT

        evidence = (ROOT / "docs/horizon-evidence.md").read_text()
        self.assertEqual(set(re.findall(r"^\| (H\d\d) ", evidence, re.M)),
                         {f"H{n:02}" for n in range(1, 24)})
        for line in evidence.splitlines():
            if line.startswith("| H"):
                tests = re.findall(r"\[(test_\w+)\]\(\.\./(tests/test_\w+.py)\)", line)
                self.assertTrue(tests, line)
                for name, path in tests:
                    tree = ast.parse((ROOT / path).read_text())
                    self.assertIn(name, [f.name for f in ast.walk(tree) if isinstance(f, ast.FunctionDef)])
