import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import check_drift  # noqa: E402
from check_drift import Check, Repo, SetupError  # noqa: E402

KOTLIN = Repo("kotlin", "owner/kotlin", "src/main/resources/openapi/todo.yaml")
GO = Repo("go", "owner/go", "api/openapi/todo.yaml")
RUST = Repo("rust", "owner/rust", "api/openapi/todo.yaml")
REPOS = {"kotlin": KOTLIN, "go": GO, "rust": RUST}


def check(**options) -> Check:
    return Check(name="test", paths=["x"], repos=["kotlin", "go"], **options)


class NormalizeTest(unittest.TestCase):
    def test_replace_spec_hides_each_repos_spec_path(self):
        c = check(replace_spec=True)
        kotlin = check_drift.normalize("bundle -o src/main/resources/openapi/todo.yaml\n", c, KOTLIN)
        go = check_drift.normalize("bundle -o api/openapi/todo.yaml\n", c, GO)
        self.assertEqual(kotlin, go)
        self.assertEqual(go, ["bundle -o {spec}\n"])

    def test_ignore_lines_drops_matching_lines(self):
        c = check(ignore_lines=re.compile(r"^-- Dumped (from|by) "))
        text = "-- Dumped from database version 18.6\n-- Dumped by pg_dump version 18.7\nCREATE TABLE t;\n"
        self.assertEqual(check_drift.normalize(text, c, GO), ["CREATE TABLE t;\n"])

    def test_compose_compares_services_images_and_networks(self):
        c = check(compare="compose")
        a = (
            "services:\n  db:\n    image: postgres:18\n    networks:\n    - todo\n"
            "  fga:\n    image: openfga:1\n  fga-migrate:\n    image: openfga:1\n"
            "networks:\n  todo:\n    name: todo\n"
        )
        b = (
            "services:\n  fga:\n    image: openfga:1\n    ports: [8081]\n  fga-migrate:\n    image: openfga:1\n"
            "  db:\n    image: postgres:18\nnetworks:\n  todo:\n    name: todo\n"
        )
        self.assertEqual(check_drift.normalize(a, c, KOTLIN), check_drift.normalize(b, c, GO))
        self.assertEqual(
            check_drift.normalize(a, c, KOTLIN),
            [
                "service: db\n",
                "service: fga\n",
                "service: fga-migrate\n",
                "image: openfga:1\n",
                "image: postgres:18\n",
                "network: todo\n",
            ],
        )

    def test_compose_reads_past_a_comment_at_the_start_of_a_line(self):
        c = check(compare="compose")
        text = "services:\n  db:\n    image: postgres:18\n# the frontend\n  web:\n    image: nginx:1\n"
        self.assertEqual(
            check_drift.normalize(text, c, KOTLIN),
            ["service: db\n", "service: web\n", "image: nginx:1\n", "image: postgres:18\n"],
        )

    def test_compose_notices_a_renamed_service(self):
        c = check(compare="compose")
        a = "services:\n  db:\n    image: postgres:18\n"
        b = "services:\n  postgres:\n    image: postgres:18\n"
        self.assertNotEqual(check_drift.normalize(a, c, KOTLIN), check_drift.normalize(b, c, GO))

    def test_networks_compares_only_top_level_network_names(self):
        c = check(compare="networks")
        backend = "services:\n  app:\n    image: app\n    container_name: x\nnetworks:\n  todo:\n    name: todo\n"
        frontend = "services:\n  web:\n    image: nginx\nnetworks:\n  todo:\n    external: true\n    name: todo\n"
        other = "services:\n  web:\n    image: nginx\nnetworks:\n  ktor:\n    external: true\n    name: ktor\n"
        self.assertEqual(check_drift.normalize(backend, c, KOTLIN), check_drift.normalize(frontend, c, GO))
        self.assertNotEqual(check_drift.normalize(backend, c, KOTLIN), check_drift.normalize(other, c, GO))


class CompareTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.checkouts = {name: Path(self.tmp.name) / name for name in REPOS}

    def write(self, repo: str, path: str, text: str):
        file = self.checkouts[repo] / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)

    def commit(self):
        for checkout in self.checkouts.values():
            checkout.mkdir(exist_ok=True)
            subprocess.run(["git", "init", "-q", str(checkout)], check=True)
            subprocess.run(["git", "-C", str(checkout), "add", "-A"], check=True)

    def compare(self, path: str, repos: tuple[str, ...] = ("kotlin", "go"), **options) -> list[str]:
        c = Check(name="test", paths=[path], repos=list(repos), **options)
        return check_drift.compare_path(c, path, REPOS, self.checkouts)

    def test_identical_directories_match(self):
        for repo in REPOS:
            self.write(repo, "fga/model.fga", "model\n")
        self.commit()
        self.assertEqual(self.compare("fga"), [])

    def test_a_changed_file_is_shown_as_a_diff(self):
        self.write("kotlin", "fga/model.fga", "model\n")
        self.write("go", "fga/model.fga", "model 2\n")
        self.commit()
        [finding] = self.compare("fga")
        self.assertIn("`fga/model.fga` in go differs from kotlin", finding)
        self.assertIn("-model\n+model 2\n", finding)

    def test_a_file_in_only_one_repo_is_drift(self):
        for repo in REPOS:
            self.write(repo, "fga/model.fga", "model\n")
        self.write("go", "fga/extra.fga", "extra\n")
        self.commit()
        [finding] = self.compare("fga")
        self.assertIn("`fga/extra.fga` is in go but not kotlin", finding)

    def test_ignored_files_are_left_out(self):
        for repo in REPOS:
            self.write(repo, "e2e/script.js", "k6\n")
            self.write(repo, ".gitignore", "node_modules/\n")
        self.commit()
        self.write("go", "e2e/node_modules/x.js", "x\n")
        self.assertEqual(self.compare("e2e"), [])

    def test_a_file_deleted_but_not_committed_is_missing(self):
        for repo in REPOS:
            self.write(repo, "db/migrations/1.sql", "create\n")
            self.write(repo, "db/migrations/2.sql", "alter\n")
        self.commit()
        (self.checkouts["go"] / "db/migrations/2.sql").unlink()
        [finding] = self.compare("db/migrations")
        self.assertIn("`db/migrations/2.sql` is in kotlin but not go", finding)

    def test_a_new_file_not_yet_committed_counts(self):
        for repo in REPOS:
            self.write(repo, "db/migrations/1.sql", "create\n")
        self.commit()
        self.write("go", "db/migrations/2.sql", "alter\n")
        [finding] = self.compare("db/migrations")
        self.assertIn("`db/migrations/2.sql` is in go but not kotlin", finding)

    def test_spec_paths_resolve_per_repo(self):
        self.write("kotlin", KOTLIN.spec, "openapi: 3.0.3\n")
        self.write("go", GO.spec, "openapi: 3.0.3\n")
        self.commit()
        self.assertEqual(self.compare("{spec}"), [])

    def test_a_path_missing_from_one_repo_is_drift(self):
        self.write("kotlin", "fga/model.fga", "model\n")
        self.write("go", "other", "x\n")
        self.commit()
        self.assertEqual(self.compare("fga"), ["- `fga` is missing from go.\n"])

    def test_files_missing_among_the_repos_that_have_the_path_are_reported(self):
        self.write("kotlin", "contracts/a.yaml", "a\n")
        self.write("kotlin", "contracts/b.yaml", "b\n")
        self.write("go", "contracts/a.yaml", "a\n")
        self.write("rust", "other", "x\n")
        self.commit()
        self.assertEqual(
            self.compare("contracts", repos=("kotlin", "go", "rust")),
            [
                "- `contracts` is missing from rust.\n",
                "- `contracts/b.yaml` is in kotlin but not go.\n",
            ],
        )

    def test_a_path_missing_from_every_repo_is_a_setup_error(self):
        for repo in REPOS:
            self.write(repo, "other", "x\n")
        self.commit()
        with self.assertRaises(SetupError):
            self.compare("fga")


class ReportTest(unittest.TestCase):
    def test_no_drift(self):
        self.assertEqual(check_drift.report([]), "No drift: every shared file matches.\n")

    def test_a_limit_leaves_out_whole_findings(self):
        drift = check_drift.Drift("Migrations", ["- a\n" + "x" * 50, "- b\n" + "y" * 50])
        full = check_drift.report([drift])
        self.assertIn("- b", full)
        cut = check_drift.report([drift], limit=100)
        self.assertIn("- a", cut)
        self.assertNotIn("- b", cut)
        self.assertIn("1 more not shown here", cut)


class MainTest(unittest.TestCase):
    def test_an_unexpected_error_means_the_check_couldnt_run(self):
        def fail(*args):
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

        with tempfile.TemporaryDirectory() as parent:
            for repo in ("ktor-koin-template", "go-service-template", "rust-service-template", "svelte-template"):
                (Path(parent) / repo / ".git").mkdir(parents=True)
            with mock.patch.object(check_drift, "run_checks", fail):
                self.assertEqual(check_drift.main(["--local", parent]), 2)


class ManifestTest(unittest.TestCase):
    def test_the_manifest_loads(self):
        repos, checks = check_drift.load_manifest(check_drift.ROOT / "drift.toml")
        self.assertEqual(next(iter(repos)), "kotlin")
        self.assertTrue(all(c.repos[0] in repos for c in checks))

    def test_an_unknown_repo_is_a_setup_error(self):
        with tempfile.NamedTemporaryFile("w", suffix=".toml") as f:
            f.write('[repos.a]\ngithub = "o/a"\nspec = "s"\n\n[[check]]\nname = "n"\npaths = ["p"]\nrepos = ["b"]\n')
            f.flush()
            with self.assertRaises(SetupError):
                check_drift.load_manifest(Path(f.name))


if __name__ == "__main__":
    unittest.main()
