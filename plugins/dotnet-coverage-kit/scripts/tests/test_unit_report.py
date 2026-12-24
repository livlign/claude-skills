"""End-to-end tests for the 1.0 scope rules: real scanner, hand-written coverage data.

Each test states which lines ran and asserts which group every other line falls in.
"""
import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
KIT = os.path.dirname(os.path.dirname(HERE))
FIXTURES = os.path.join(HERE, "fixtures")
_spec = importlib.util.spec_from_file_location("unit_report", os.path.join(KIT, "scripts", "unit-report.py"))
ur = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ur)

ORDER = "src/App/OrderService.cs"
LOCK = "src/App/LockHelper.cs"
BULK = "src/App/BulkService.cs"
INFRA = "src/App/Infra.cs"
DEAD = "src/App/DeadCode.cs"
STARTUP = "src/App.Api/Startup.cs"


def cobertura(path, files, root="D:\\other\\machine"):
    """files: {path: {line: hit or (hit, taken, branches)}}"""
    out = ["<coverage><packages><package><classes>"]
    for f, lines in files.items():
        out.append('<class name="X" filename="%s"><methods/><lines>' % (root + "\\" + f.replace("/", "\\")))
        for no, v in sorted(lines.items()):
            hit, taken, total = v if isinstance(v, tuple) else (v, 0, 0)
            extra = ' branch="true" condition-coverage="50%% (%d/%d)"' % (taken, total) if total else ""
            out.append('<line number="%d" hits="%d"%s/>' % (no, hit, extra))
        out.append("</lines></class>")
    out.append("</classes></package></packages></coverage>")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("".join(out))


class UnitScopeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        out = os.path.join(cls.tmp, "scanner")
        subprocess.run(["dotnet", "build", "UnitScope.csproj", "-c", "Release", "-o", out, "--nologo", "-v", "q"],
                       cwd=os.path.join(KIT, "scanner"), check=True, capture_output=True)
        scan = os.path.join(cls.tmp, "scan.json")
        subprocess.run(["dotnet", os.path.join(out, "unit-scope.dll"), "--root", FIXTURES, "--out", scan], check=True, capture_output=True)
        with open(scan, encoding="utf-8") as fh:
            cls.scan = json.load(fh)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def analyse(self, files, manifest=None):
        path = os.path.join(self.tmp, "c.xml")
        cobertura(path, files)
        r = ur.analyse(path, self.scan, manifest or {}, FIXTURES)
        r["_index"] = {f["path"]: f for f in self.scan["files"]}
        return r

    def blocked(self, path):
        f = next(x for x in self.scan["files"] if x["path"] == path)
        return {n for b in f["blocked"] for n in range(b["from"], b["to"] + 1)}

    def test_code_without_a_blocker_is_testable(self):
        self.assertFalse(self.blocked(ORDER) & set(range(8, 18)))

    def test_lines_before_the_blocker_stay_testable(self):
        self.assertFalse(self.blocked(ORDER) & {22, 23, 24, 25})
        self.assertTrue({26, 27, 28} <= self.blocked(ORDER))

    def test_code_after_an_optional_blocked_branch_stays_testable(self):
        self.assertTrue({41, 42} <= self.blocked(ORDER))
        self.assertNotIn(44, self.blocked(ORDER))

    def test_caller_of_an_always_blocked_member_is_blocked(self):
        self.assertIn(51, self.blocked(ORDER))

    def test_caller_of_a_member_with_an_early_exit_is_testable(self):
        self.assertNotIn(33, self.blocked(ORDER))

    def test_static_initialiser_blocks_the_type_but_a_lazy_one_does_not(self):
        self.assertIn(10, self.blocked(LOCK))
        self.assertNotIn(20, self.blocked(LOCK))

    def test_startup_wiring_is_blocked_but_logic_beside_it_is_not(self):
        self.assertIn(7, self.blocked(STARTUP))
        self.assertNotIn(12, self.blocked(STARTUP))

    def test_bulk_change_is_blocked_only_when_the_query_joins_tables(self):
        self.assertIn(9, self.blocked(BULK))
        self.assertNotIn(14, self.blocked(BULK))

    def test_locals_that_only_feed_the_blocker_go_with_it(self):
        self.assertIn(7, self.blocked(BULK))

    def test_loading_data_before_the_blocker_stays_testable(self):
        self.assertNotIn(38, self.blocked(BULK))
        self.assertIn(39, self.blocked(BULK))

    def test_caller_is_blocked_when_both_sides_of_an_if_are(self):
        self.assertNotIn(31, self.blocked(BULK))
        self.assertTrue({32, 33} <= self.blocked(BULK))

    def test_blocker_with_its_namespace_written_in_front(self):
        self.assertTrue({7, 8} <= self.blocked(INFRA))

    def test_settings_downloaded_from_s3_block_the_constructor(self):
        self.assertTrue({16, 17} <= self.blocked(INFRA))

    def test_settings_read_without_s3_stay_testable(self):
        self.assertFalse({24, 25} & self.blocked(INFRA))

    def test_fields_of_a_class_that_connects_when_loaded_are_blocked(self):
        self.assertIn(5, self.blocked(LOCK))
        self.assertNotIn(16, self.blocked(LOCK))

    def unused(self, path, type_name="App.Pricing"):
        f = next(x for x in self.scan["files"] if x["path"] == path)
        return {m["method"] for m in f["unused"] if m["type"] == type_name}

    def test_private_method_nothing_calls_is_dead_code(self):
        self.assertIn("OldDiscount", self.unused(DEAD))

    def test_same_name_called_on_another_object_is_dead_code(self):
        self.assertIn("Total", self.unused(DEAD, "App.Ledger"))

    def test_own_type_and_this_calls_are_not_dead_code(self):
        self.assertFalse({"Fee", "Tax"} & self.unused(DEAD, "App.Ledger"))

    def test_tests_calling_private_methods_by_reflection_are_listed(self):
        found = ur.private_reflection(FIXTURES, self.scan)
        self.assertEqual([("src/Tests/App.Tests/PricingTests.cs", 9, "OldDiscount"), ("src/Tests/App.Tests/PricingTests.cs", 16, "Total")],
                         [(x["file"], x["line"], x["method"]) for x in found])

    def test_called_private_methods_are_not_dead_code(self):
        self.assertFalse({"Round", "Wired2", "Total"} & self.unused(DEAD))

    def test_methods_with_attributes_are_not_judged(self):
        self.assertNotIn("Hook", self.unused(DEAD))

    def test_dead_code_leaves_the_testable_count_and_is_listed(self):
        r = self.analyse({DEAD: {7: 1, 12: 1, 18: 0}})
        self.assertNotIn(18, r["files"][DEAD]["testable"])
        self.assertEqual([("OldDiscount", 1)], [(d["method"], d["lines"]) for d in r["dead"]])

    def test_dead_code_that_a_test_ran_counts_as_testable(self):
        r = self.analyse({DEAD: {7: 1, 12: 1, 18: 1}})
        self.assertIn(18, r["files"][DEAD]["testable"])
        self.assertEqual([], r["dead"])

    def test_every_line_lands_in_one_group(self):
        r = self.analyse({ORDER: {6: 0, 15: 1, 16: 0, 22: 1, 26: 0, 27: 0}})
        t = r["totals"]
        self.assertEqual((t["test"], t["test_cov"], t["qa"], t["nologic"]), (3, 2, 2, 1))
        self.assertEqual(r["files"][ORDER]["missed"], {"Total": [16]})

    def test_getting_past_a_blocker_disproves_it(self):
        r = self.analyse({ORDER: {26: 1, 27: 1, 28: 0}})
        self.assertEqual(r["totals"]["qa"], 0)
        self.assertEqual(r["files"][ORDER]["missed"], {"Remember": [28]})

    def test_hitting_only_the_blocker_line_does_not_disprove_it(self):
        r = self.analyse({ORDER: {26: 1, 27: 0, 28: 0}})
        self.assertEqual(r["totals"]["qa"], 2)

    def test_qa_item_names_proof_and_uses_the_code_summary(self):
        r = self.analyse({ORDER: {22: 1, 26: 0, 27: 0}})
        item = ur.qa_items(r, self.scan, {})[0]
        self.assertEqual(item["proof"], ORDER + " line 26")
        self.assertEqual(item["check"], "Remembers the order in the shared cache.")
        self.assertEqual(item["testType"], "Integration")
        self.assertTrue(item["partlyUnitTested"])

    def test_code_no_test_loads_is_reported_not_hidden(self):
        r = self.analyse({ORDER: {15: 1}})
        self.assertIn(STARTUP, [u["path"] for u in r["unmeasured"]])

    def test_not_product_code_is_ignored(self):
        r = self.analyse({ORDER: {15: 0}}, {"scope": {"not_product": ["src/App/**"]}})
        self.assertEqual(r["totals"]["own"], 0)

    def test_missed_branch_without_a_visible_decision_is_marked_hidden(self):
        r = self.analyse({ORDER: {15: (1, 1, 2), 10: (1, 1, 2)}})
        b = r["files"][ORDER]["missed_branches"]
        self.assertFalse(b[15]["hidden"])
        self.assertTrue(b[10]["hidden"])

    def test_methods_sharing_one_blocker_become_one_item(self):
        r = self.analyse({ORDER: {47: 0, 51: 0}})
        items = ur.qa_items(r, self.scan, {})
        self.assertEqual(len(items), 1)
        self.assertEqual(sorted(items[0]["methods"]), ["Open", "Wrapper"])

    def test_files_are_grouped_by_their_project_file(self):
        r = self.analyse({ORDER: {15: 0}})
        self.assertEqual(r["files"][ORDER]["app"], "Shop.Orders")

    def test_unused_code_is_for_developers_not_qa(self):
        r = self.analyse({ORDER: {22: 1, 26: 0}})
        key = ur.qa_items(r, self.scan, {})[0]["key"]
        items = ur.qa_items(r, self.scan, {key: {"unused": "Nothing calls it."}})
        page = ur.render_qa("x", items, None, r, "")
        self.assertNotIn("Integration test |", page)
        self.assertIn("the developers should delete", page)

    def test_changes_since_the_last_list_are_marked(self):
        r = self.analyse({ORDER: {22: 1, 26: 0}})
        items = ur.qa_items(r, self.scan, {})
        page = ur.render_qa("x", items, {"date": "2026-01-01", "items": [{"key": "old", "title": "Gone", "app": "App"}]}, r, "")
        self.assertIn("**New:**", page)
        self.assertIn("**No longer needed:** Gone", page)


if __name__ == "__main__":
    unittest.main()
