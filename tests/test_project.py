"""Catch lost task IDs, dependency cycles and broken local handoff links."""

import re
import unittest
from collections import Counter
from pathlib import Path
from urllib.parse import unquote

ACTIVE = Path("TASKS.md")
ARCHIVE = Path("docs/TASK_ARCHIVE.md")
ID = re.compile(r"T-\d{3,}")


class ProjectTests(unittest.TestCase):
    def test_tasks_have_one_home_and_resolvable_dependencies(self):
        rows = {}
        for path in (ACTIVE, ARCHIVE):
            rows[path] = [line for line in path.read_text(encoding="utf-8").splitlines()
                          if line.startswith("| T-")]
            self.assertTrue(rows[path])
        ids = Counter()
        for lines in rows.values():
            for line in lines:
                key = line.split("|")[1].strip()
                self.assertRegex(key, r"^T-\d{3,}$")
                ids[key] += 1
        self.assertTrue(all(count == 1 for count in ids.values()), ids)
        deps = {}
        for row in rows[ACTIVE]:
            key = row.split("|")[1].strip()
            deps[key] = set(ID.findall(row.split("|")[-2]))
            self.assertFalse(deps[key] - ids.keys(), row)
        pending = set(deps)
        while pending:
            ready = {key for key in pending if not deps[key] & pending}
            self.assertTrue(ready, f"Dependency cycle: {sorted(pending)}")
            pending -= ready

    def test_project_links(self):
        for path in (ACTIVE, Path("README.md"), Path("CONTRIBUTING.md"), *Path("docs").glob("*.md"),
                     *Path("reports").glob("*.md"), Path("tracking/README.md"), Path("primary/README.md"),
                     Path("acts/README.md"), Path("findings/README.md")):
            for href in re.findall(r"\]\(([^)]+)\)", path.read_text(encoding="utf-8")):
                if href.startswith(("https://", "http://", "#")):
                    continue
                target = path.parent / unquote(href.split("#", 1)[0].split("?", 1)[0])
                self.assertTrue(target.is_file(), f"{path} -> {target}")
