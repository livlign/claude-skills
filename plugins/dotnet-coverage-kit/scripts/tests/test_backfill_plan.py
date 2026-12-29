"""The planner splits gaps into chunks an agent can finish, without two agents sharing a test class."""
import importlib.util
import os
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("plan", os.path.join(HERE, "..", "backfill-plan.py"))
bp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bp)


def gap(path, **methods):
    total = sum(bp.count(v) for v in methods.values())
    return {"file": path, "missing": total, "methods": methods, "branches": []}


class PlanTests(unittest.TestCase):
    def test_small_files_of_one_folder_share_a_chunk(self):
        chunks = bp.plan([gap("src/A/X.cs", Run="1-10"), gap("src/A/Y.cs", Go="1-10")], [], 100)
        self.assertEqual(1, len(chunks))
        self.assertEqual(["src/A/X.cs", "src/A/Y.cs"], [i["file"] for i in chunks[0]["items"]])

    def test_a_chunk_closes_at_the_size_limit(self):
        chunks = bp.plan([gap("src/A/X.cs", Run="1-60"), gap("src/A/Y.cs", Go="1-60")], [], 100)
        self.assertEqual(2, len(chunks))

    def test_a_big_file_is_split_by_method_with_distinct_suffixes(self):
        chunks = bp.plan([gap("src/A/Big.cs", One="1-80", Two="100-180", Three="200-210")], [], 100)
        self.assertEqual(["Part1", "Part2"], [c["items"][0]["testClassSuffix"] for c in chunks])
        methods = [m for c in chunks for m in c["items"][0]["methods"]]
        self.assertEqual(sorted(["One", "Two", "Three"]), sorted(methods))

    def test_projects_no_test_loads_get_their_own_chunk(self):
        chunks = bp.plan([], [{"app": "Lambda.X", "path": "src/L/F.cs", "methods": 3}], 100)
        self.assertEqual([{"project": "Lambda.X", "files": ["src/L/F.cs"]}], chunks[-1]["unloaded"])

    def test_chunk_names_are_unique_and_numbered(self):
        chunks = bp.plan([gap("src/A/X.cs", Run="1-90"), gap("src/A/Y.cs", Go="1-90")], [], 100)
        names = [c["name"] for c in chunks]
        self.assertEqual(len(names), len(set(names)))
        self.assertTrue(all(n.startswith("c%02d-" % (i + 1)) for i, n in enumerate(names)))


if __name__ == "__main__":
    unittest.main()
