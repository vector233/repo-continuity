#!/usr/bin/env python3
"""Exercise archival in bootstrapped projects; instrument I/O, not just output filters."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills/repo-continuity/scripts"
sys.path.insert(0, str(SCRIPTS))
import workflow_archive as archive
import workflow_doctor as doctor
import workflow_task as task


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="repo-continuity-lifecycle-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "project"
        self.call("bootstrap_template.py", "--source", str(ROOT), "--target", str(self.root), root=ROOT)
        replacements = {
            "{{PROJECT_NAME}}": "ExampleSaaS", "{{PROJECT_DESCRIPTION}}": "Fictional lifecycle fixture",
            "{{TECH_STACK}}": "Python", "{{DOMAINS}}": "Local only", "{{REPOS}}": "ExampleSaaS",
            "YYYY-MM-DD": date.today().isoformat(), "Routing status: pending": "Routing status: ready",
        }
        for path in (self.root / "zettelkasten").rglob("*.md"):
            text = path.read_text()
            for old, new in replacements.items():
                text = text.replace(old, new)
            path.write_text(text)
        (self.root / "INIT.md").unlink()
        (self.root / ".repo-continuity-template").unlink()
        self.git("init", "--initial-branch", "main")
        self.git("add", ".")
        self.git("-c", "user.name=Validator", "-c", "user.email=validator@example.invalid", "commit", "-m", "test: initialize")
        self.git("switch", "-c", "task/lifecycle")

    def git(self, *args):
        result = subprocess.run(["git", "-C", str(self.root), *args], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def call(self, script, *args, expected=0, root=None):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        result = subprocess.run([sys.executable, "-B", str(SCRIPTS / script), *args],
                                cwd=root or self.root, capture_output=True, text=True, env=env)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result

    def make_work(self, slug="finished", *, close=True, route="tracked"):
        identifier = f"WORK-20260905120000-{slug}"
        self.call("workflow_task.py", "new", slug, "--id", identifier, "--route", route,
                  "--owned-path", f"src/{slug}")
        path = self.root / archive.WORK_ROOT / f"{identifier}.md"
        text = path.read_text().replace("- [ ] Criterion 1", "- [x] Criterion 1").replace("- [ ] Criterion 2", "- [x] Criterion 2")
        text += "\n## Investigation Detail\n\n" + ("Historical experiment already superseded.\n" * 150)
        archive.write_artifact(self.root, path, text)
        if close:
            self.call("workflow_task.py", "learn-none", identifier, "--reason", "No additional reusable lesson")
            if route == "governed":
                text = path.read_text().replace("|  |  |  | pending |", "| Review | owner | evidence | approved |")
                archive.write_artifact(self.root, path, text)
            self.call("workflow_task.py", "close", identifier, "--acceptance-complete", "--gates-closed",
                      "--promotion-complete", "--writeback-complete", "--integration-result", "Verified fixture")
        return path

    def archive(self, path, *args, expected=0):
        return self.call("workflow_archive.py", "archive", str(path.relative_to(self.root)),
                         "--summary", "Completed; current constraints remain in architecture.md",
                         "--reason", "Historical experiments are no longer needed for routine work",
                         *args, expected=expected)

    def snapshot(self, path):
        return self.root / doctor.field_value(path.read_text(), "archive_ref")

    def check(self, full=False):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            code = doctor.run_checks(argparse.Namespace(root=self.root, full=full, strict=True,
                                                        status=False, all_worktrees=False, json=False))
        return code, output.getvalue()

    def test_round_trip_dry_run_idempotence_and_stable_anchors(self):
        path = self.make_work()
        original = path.read_bytes()
        self.assertFalse(archive.route_path(self.root, path).exists())
        before = self.git("status", "--porcelain").stdout
        self.archive(path, "--dry-run")
        self.assertEqual(original, path.read_bytes())
        self.assertEqual(before, self.git("status", "--porcelain").stdout)
        self.archive(path)
        snapshot = self.snapshot(path)
        self.assertEqual(original, snapshot.read_bytes())
        self.assertEqual(hashlib.sha256(original).hexdigest(), doctor.field_value(path.read_text(), "archive_sha256"))
        self.assertLess(len(path.read_bytes()), len(original))
        self.assertIn("## Investigation Detail", path.read_text())
        self.assertIn("status: \"done\"", path.read_text())
        archived = path.read_bytes()
        self.archive(path)
        self.assertEqual(archived, path.read_bytes())
        self.assertEqual(self.check(full=True)[0], 0, self.check(full=True)[1])
        self.call("workflow_archive.py", "restore", path.stem, "--dry-run")
        self.assertEqual(archived, path.read_bytes())
        self.call("workflow_archive.py", "restore", path.stem)
        self.assertEqual(original, path.read_bytes())
        self.assertTrue(snapshot.exists())
        self.assertFalse(archive.route_path(self.root, path).exists())

    def test_default_discovery_and_validation_never_open_history(self):
        historical = self.make_work("old")
        self.archive(historical)
        snapshot = self.snapshot(historical)
        current = self.make_work("current", close=False)
        unrelated = self.root / archive.WORK_ROOT / "WORK-20260904120000-unrelated.md"
        unrelated.write_text("Historical body must never be opened by default.\n" * 100)
        original_text, original_bytes, original_iterdir = Path.read_text, Path.read_bytes, Path.iterdir

        def guard(path):
            if path in {historical, unrelated, snapshot} or path.is_relative_to(self.root / archive.ARCHIVE_ROOT):
                raise AssertionError(f"default path read history: {path}")

        def read_text(path, *args, **kwargs):
            guard(path)
            return original_text(path, *args, **kwargs)

        def read_bytes(path, *args, **kwargs):
            guard(path)
            return original_bytes(path, *args, **kwargs)

        def iterdir(path):
            if path == self.root / archive.WORK_ROOT or path.is_relative_to(self.root / archive.ARCHIVE_ROOT):
                raise AssertionError(f"default path enumerated historical storage: {path}")
            return original_iterdir(path)

        with patch.object(Path, "read_text", read_text), patch.object(Path, "read_bytes", read_bytes), patch.object(Path, "iterdir", iterdir):
            result = doctor.status_payload(self.root, False)
            self.assertEqual([row["work_id"] for row in result["active_work"]], [current.stem])
            code, output = self.check()
            self.assertEqual(code, 0, output)

    def test_exact_archived_dependency_uses_summary_without_snapshot(self):
        dependency = self.make_work("dependency")
        self.archive(dependency)
        current = self.make_work("dependent", close=False)
        text = task.set_frontmatter_field(current.read_text(), "depends_on", [dependency.stem])
        archive.write_artifact(self.root, current, text)
        original = Path.read_bytes

        def read_bytes(path, *args, **kwargs):
            self.assertFalse(path.is_relative_to(self.root / archive.ARCHIVE_ROOT), "dependency loaded archive body")
            return original(path, *args, **kwargs)

        with patch.object(Path, "read_bytes", read_bytes):
            code, output = self.check()
            self.assertEqual(code, 0, output)
        self.snapshot(dependency).write_text("tampered")
        code, output = self.check(full=True)
        self.assertEqual(code, 1)
        self.assertIn("archive checksum mismatch", output)
        original_summary = dependency.read_bytes()
        self.call("workflow_archive.py", "restore", dependency.stem, expected=1)
        self.assertEqual(dependency.read_bytes(), original_summary)

    def test_active_and_unresolved_work_cannot_be_archived(self):
        path = self.make_work(close=False)
        original = path.read_bytes()
        self.archive(path, expected=1)
        self.assertEqual(original, path.read_bytes())
        path.write_text(task.set_frontmatter_field(path.read_text(), "status", "cancelled"))
        result = self.archive(path, expected=1)
        self.assertIn("Learning Check", result.stderr)

    def test_pending_governed_gate_cannot_be_hidden(self):
        path = self.make_work(route="governed")
        text = path.read_text().replace("| Review | owner | evidence | approved |", "| Review | owner | evidence | pending |")
        path.write_text(text)
        result = self.archive(path, expected=1)
        self.assertIn("pending governed gates", result.stderr)

    def test_retired_note_archives_but_current_fact_does_not(self):
        note = self.root / "zettelkasten/old-decision.md"
        note.write_text("---\ntitle: Old decision\nstatus: active\n---\n\n# Old decision\n\n" + "Old details.\n" * 100)
        self.archive(note, expected=1)
        note.write_text(note.read_text().replace("status: active", "status: superseded"))
        original = note.read_bytes()
        self.archive(note)
        self.assertEqual(self.snapshot(note).read_bytes(), original)
        self.assertIn("architecture.md", note.read_text())
        self.call("workflow_archive.py", "restore", str(note.relative_to(self.root)))
        self.assertEqual(note.read_bytes(), original)

    def test_missing_routes_require_explicit_migration(self):
        path = self.make_work(close=False)
        shutil.rmtree(self.root / archive.ACTIVE_ROOT)
        result = self.call("workflow_doctor.py", "--status", expected=1)
        self.assertIn("reindex --dry-run", result.stderr)
        original = path.read_bytes()
        self.call("workflow_archive.py", "reindex", "--dry-run")
        self.assertFalse((self.root / archive.ACTIVE_ROOT).exists())
        self.call("workflow_archive.py", "reindex")
        self.assertEqual(original, path.read_bytes())
        self.assertTrue(archive.route_path(self.root, path).is_file())
        self.call("workflow_doctor.py", "--status")
        self.assertEqual(self.check(full=True)[0], 0, self.check(full=True)[1])

    def test_full_audit_detects_omitted_or_stale_route(self):
        path = self.make_work(close=False)
        route = archive.route_path(self.root, path)
        route.unlink()
        code, output = self.check(full=True)
        self.assertEqual(code, 1)
        self.assertIn("route disagrees", output)
        self.call("workflow_archive.py", "reindex")
        route.write_text(route.read_text().replace("task/lifecycle", "task/stale"))
        code, output = self.check()
        self.assertEqual(code, 1)
        self.assertIn("stale work routing hint", output)

    def test_copied_but_uninitialized_routes_cannot_hide_existing_work(self):
        path = self.make_work(close=False)
        shutil.rmtree(self.root / archive.ACTIVE_ROOT)
        shutil.copytree(ROOT / "template" / archive.ACTIVE_ROOT, self.root / archive.ACTIVE_ROOT)
        result = self.call("workflow_doctor.py", "--status", expected=1)
        self.assertIn("routing is missing", result.stderr)
        self.call("workflow_archive.py", "reindex", "--dry-run")
        self.assertIn("Routing status: pending", (self.root / archive.ACTIVE_ROOT / "README.md").read_text())
        self.call("workflow_archive.py", "reindex")
        self.assertTrue(archive.route_path(self.root, path).exists())
        self.call("workflow_doctor.py", "--status")

    def test_independent_work_routes_do_not_share_a_write_target(self):
        first = self.make_work("one", close=False)
        pointer = archive.route_path(self.root, first)
        before = pointer.read_bytes()
        second = self.make_work("two", close=False)
        self.assertEqual(before, pointer.read_bytes())
        self.assertNotEqual(pointer, archive.route_path(self.root, second))

    def test_symlinks_and_path_escape_are_rejected_without_mutation(self):
        path = self.make_work()
        original = path.read_bytes()
        external = Path(self.temporary.name) / "external"
        external.mkdir()
        shutil.rmtree(self.root / archive.ARCHIVE_ROOT)
        (self.root / archive.ARCHIVE_ROOT).symlink_to(external, target_is_directory=True)
        self.archive(path, expected=1)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(list(external.iterdir()), [])
        self.call("workflow_archive.py", "archive", "zettelkasten/../AGENTS.md", "--summary", "x", "--reason", "x", expected=1)

    def test_write_failure_restores_source_and_route(self):
        path = self.make_work()
        original = path.read_bytes()
        changes = archive.archive_plan(self.root, path, "Completed", "Historical")
        replace = os.replace

        def fail_source(source, target):
            if target == path:
                raise OSError("injected write failure")
            return replace(source, target)

        with patch.object(os, "replace", fail_source):
            with self.assertRaises(OSError):
                archive.apply_changes(self.root, changes, False)
        self.assertEqual(path.read_bytes(), original)
        self.assertFalse(any(p.exists() for p in changes if p.is_relative_to(self.root / archive.ARCHIVE_ROOT)))

    def test_archived_work_cannot_be_mutated_without_restoring(self):
        path = self.make_work()
        self.archive(path)
        original = path.read_bytes()
        result = self.call("workflow_task.py", "learn-none", path.stem, "--reason", "new lesson", expected=1)
        self.assertIn("restore", result.stderr)
        self.assertEqual(path.read_bytes(), original)

    def test_unchecked_acceptance_cannot_be_hidden_by_closure_flags(self):
        path = self.make_work()
        path.write_text(path.read_text().replace("- [x] Criterion 2", "- [ ] Criterion 2"))
        result = self.archive(path, expected=1)
        self.assertIn("unchecked acceptance", result.stderr)

    def test_repeated_headings_keep_their_original_anchor_order(self):
        note = self.root / "zettelkasten/old-details.md"
        note.write_text("---\ntitle: Old details\nstatus: retired\n---\n\n# Old details\n\n## Detail\n\nOld A\n\n## Detail\n\nOld B\n")
        self.archive(note)
        self.assertEqual(note.read_text().count("\n## Detail\n"), 2)

    def test_cancelled_initiative_cannot_hide_an_open_child(self):
        identifier = "INITIATIVE-20260905120000-migration"
        self.call("workflow_task.py", "initiative-new", "migration", "--id", identifier)
        parent = self.root / archive.WORK_ROOT / f"{identifier}.md"
        child = self.make_work("child", close=False)
        archive.write_artifact(self.root, child, task.set_frontmatter_field(child.read_text(), "initiative_id", identifier))
        text = task.set_frontmatter_field(parent.read_text(), "status", "cancelled")
        text = text.replace("- Final outcome:", "- Final outcome: Cancelled; partial work needs disposition.")
        archive.write_artifact(self.root, parent, text)
        result = self.archive(parent, expected=1)
        self.assertIn("open children", result.stderr)

    def test_terminal_initiative_archives_and_retains_child_membership(self):
        identifier = "INITIATIVE-20260905120000-migration"
        self.call("workflow_task.py", "initiative-new", "migration", "--id", identifier)
        parent = self.root / archive.WORK_ROOT / f"{identifier}.md"
        child = self.make_work("child")
        archive.write_artifact(self.root, child, task.set_frontmatter_field(child.read_text(), "initiative_id", identifier))
        text = task.set_frontmatter_field(parent.read_text(), "status", "done")
        text = text.replace("- [ ]", "- [x]").replace("- Final outcome:", "- Final outcome: Independent child accepted.")
        archive.write_artifact(self.root, parent, text)
        self.archive(parent)
        self.assertFalse(archive.route_path(self.root, parent).exists())
        code, output = self.check(full=True)
        self.assertEqual(code, 0, output)
        payload = doctor.status_payload(self.root, False, full=True)
        self.assertEqual(payload["initiatives"][0]["children"][0]["work_id"], child.stem)

    def test_tampered_evidence_is_rejected_even_on_repeated_archive(self):
        path = self.make_work()
        self.archive(path)
        self.snapshot(path).write_text("tampered")
        result = self.archive(path, expected=1)
        self.assertIn("checksum mismatch", result.stderr)

    def test_main_allows_preview_but_requires_a_task_branch_to_apply(self):
        path = self.make_work()
        self.git("switch", "main")
        self.archive(path, "--dry-run")
        result = self.archive(path, expected=1)
        self.assertIn("task branch", result.stderr)

    def test_terminal_dependency_does_not_expand_into_a_historical_chain(self):
        ancient = self.make_work("ancient")
        dependency = self.make_work("dependency")
        archive.write_artifact(self.root, dependency, task.set_frontmatter_field(dependency.read_text(), "depends_on", [ancient.stem]))
        self.archive(dependency)
        current = self.make_work("current", close=False)
        archive.write_artifact(self.root, current, task.set_frontmatter_field(current.read_text(), "depends_on", [dependency.stem]))
        original = Path.read_text

        def read_text(path, *args, **kwargs):
            self.assertNotEqual(path, ancient, "resume expanded a completed prerequisite's history")
            return original(path, *args, **kwargs)

        with patch.object(Path, "read_text", read_text):
            code, output = self.check()
            self.assertEqual(code, 0, output)
            self.assertEqual(len(doctor.status_payload(self.root, False)["active_work"]), 1)
        self.assertEqual(self.check(full=True)[0], 0, self.check(full=True)[1])

    def test_restore_and_repeated_archive_refuse_a_reopened_or_diverged_source(self):
        note = self.root / "zettelkasten/old-guidance.md"
        note.write_text("---\ntitle: Old guidance\nstatus: retired\n---\n\n# Old guidance\n\n" + "Old details.\n" * 100)
        self.archive(note)
        snapshot = self.snapshot(note)
        evidence = snapshot.read_bytes()
        relative = str(note.relative_to(self.root))
        note.write_text(note.read_text().replace("status: retired", "status: active") + "\nNew current guidance.\n")
        live = note.read_bytes()
        for arguments in (("restore", relative, "--dry-run"), ("restore", relative)):
            result = self.call("workflow_archive.py", *arguments, expected=1)
            self.assertIn("remove its archive fields", result.stderr)
        self.assertIn("remove its archive fields", self.archive(note, expected=1).stderr)
        self.assertEqual(note.read_bytes(), live)
        self.assertEqual(snapshot.read_bytes(), evidence)
        code, output = self.check()
        self.assertEqual(code, 1)
        self.assertIn("remove its archive fields", output)
        note.write_text(note.read_text().replace("status: active", "status: deprecated"))
        diverged = note.read_bytes()
        result = self.call("workflow_archive.py", "restore", relative, expected=1)
        self.assertIn("archived status differs from the snapshot", result.stderr)
        self.assertEqual(note.read_bytes(), diverged)
        self.assertEqual(snapshot.read_bytes(), evidence)

    def test_restore_refuses_a_changed_parent_or_dependency_and_accepts_a_reformatted_list(self):
        prerequisite = self.make_work("prerequisite")
        work = self.make_work("dependent")
        block = f"depends_on:\n  - {prerequisite.stem}\n"
        text = task.set_frontmatter_field(work.read_text(), "external_parent", "TRACKER-1")
        work.write_text(text.replace("depends_on: []\n", block))
        self.archive(work)
        summary = work.read_text()
        evidence = self.snapshot(work).read_bytes()
        for changed, field in (
            (summary.replace('external_parent: "TRACKER-1"', 'external_parent: "TRACKER-2"'), "external_parent"),
            (summary.replace(block, "depends_on: []\n"), "depends_on"),
            (summary.replace(block, "depends_on:\n  - WORK-20260905120000-other\n"), "depends_on"),
        ):
            self.assertNotEqual(changed, summary)
            work.write_text(changed)
            result = self.call("workflow_archive.py", "restore", work.stem, expected=1)
            self.assertIn(f"archived {field} differs from the snapshot", result.stderr)
            self.assertEqual(work.read_text(), changed)
        inline = summary.replace(block, f'depends_on: ["{prerequisite.stem}"]\n')
        self.assertNotEqual(inline, summary)
        work.write_text(inline)
        self.call("workflow_archive.py", "restore", work.stem)
        self.assertEqual(work.read_bytes(), evidence)

    def test_status_matches_work_only_by_its_declared_branch(self):
        bound = self.make_work("bound", close=False)
        unbound = self.make_work("unbound", close=False)
        archive.write_artifact(self.root, unbound, task.set_frontmatter_field(unbound.read_text(), "branch", ""))
        payload = doctor.status_payload(self.root, False)
        self.assertEqual([row["work_id"] for row in payload["active_work"]], [bound.stem])
        self.assertEqual(payload["unbound_work"], [unbound.stem])
        self.assertEqual(payload["unmatched_checkouts"], [])
        self.git("switch", "-c", "task/unrelated")
        payload = doctor.status_payload(self.root, False)
        self.assertEqual(payload["active_work"], [])
        self.assertEqual(payload["unbound_work"], [unbound.stem])
        self.assertEqual([row["branch"] for row in payload["unmatched_checkouts"]], ["task/unrelated"])
        result = self.call("workflow_doctor.py", "--status")
        self.assertIn("No open work declares branch task/unrelated", result.stdout)
        self.assertIn(unbound.stem, result.stdout)

    def test_all_worktrees_reports_a_worktree_without_routes(self):
        current = self.make_work("current", close=False)
        other = Path(self.temporary.name) / "other"
        self.git("worktree", "add", "-q", str(other), "-b", "task/other", "main")
        shutil.rmtree(other / archive.ACTIVE_ROOT)
        payload = json.loads(self.call("workflow_doctor.py", "--status", "--all-worktrees", "--json").stdout)
        self.assertEqual([row["work_id"] for row in payload["active_work"]], [current.stem])
        self.assertEqual([Path(row["worktree"]).name for row in payload["unreadable_worktrees"]], ["other"])
        self.assertIn("routing is missing", payload["unreadable_worktrees"][0]["reason"])

    def close(self, path, expected=0):
        return self.call("workflow_task.py", "close", path.stem, "--acceptance-complete", "--gates-closed",
                         "--promotion-complete", "--writeback-complete", "--integration-result", "Verified fixture",
                         expected=expected)

    def test_close_refuses_unchecked_acceptance_and_keeps_the_route(self):
        path = self.make_work(close=False)
        self.call("workflow_task.py", "learn-none", path.stem, "--reason", "No additional reusable lesson")
        path.write_text(path.read_text().replace("- [x] Criterion 2", "- [ ] Criterion 2"))
        before = path.read_bytes()
        self.assertIn("unchecked", self.close(path, expected=1).stderr)
        self.assertEqual(path.read_bytes(), before)
        self.assertTrue(archive.route_path(self.root, path).is_file())
        path.write_text(path.read_text().replace("- [ ] Criterion 2", "- [x] Criterion 2"))
        self.close(path)
        self.assertFalse(archive.route_path(self.root, path).exists())

    def test_close_keeps_the_evidence_written_under_a_closure_label(self):
        path = self.make_work(close=False)
        self.call("workflow_task.py", "learn-none", path.stem, "--reason", "No additional reusable lesson")
        evidence = "  - Offline validation only; the production check stays with the release owner.\n"
        text = path.read_text()
        self.assertIn("- Acceptance complete: yes / no\n", text)
        path.write_text(text.replace("- Acceptance complete: yes / no\n", "- Acceptance complete: yes / no\n" + evidence))
        self.close(path)
        self.assertIn("- Acceptance complete: yes\n" + evidence + "- Required gates closed: yes\n", path.read_text())

    def test_invalid_learning_decision_is_not_a_completed_learning_check(self):
        self.assertEqual(doctor.EXPERIENCE_DECISIONS, {"pending", *task.EXPERIENCE_DECISIONS})
        path = self.make_work(close=False)
        self.call("workflow_task.py", "learn-none", path.stem, "--reason", "No additional reusable lesson")
        self.call("workflow_task.py", "learn-status", path.stem, "--require-complete")
        path.write_text(path.read_text().replace("| not-promoted |", "| not promoted |"))
        result = self.call("workflow_task.py", "learn-status", path.stem, "--require-complete", expected=1)
        self.assertIn("invalid experience decision 'not promoted'; use promoted, updated, no-op, not-promoted", result.stdout)
        reported = json.loads(self.call("workflow_task.py", "learn-status", path.stem, "--json").stdout)
        self.assertFalse(reported["complete"])
        self.assertEqual(reported["invalid_decisions"], ["not promoted"])
        before = path.read_bytes()
        self.assertIn("invalid experience decision", self.close(path, expected=1).stderr)
        self.assertEqual(path.read_bytes(), before)
        self.assertTrue(archive.route_path(self.root, path).is_file())

    def test_new_work_stays_backlog_until_its_dependency_is_done(self):
        unfinished = self.make_work("unfinished", close=False)
        finished = self.make_work("finished")
        self.git("switch", "-c", "task/dependent")
        created = json.loads(self.call(
            "workflow_task.py", "new", "dependent", "--id", "WORK-20260905130000-dependent",
            "--owned-path", "src/dependent", "--depends-on", unfinished.stem, "--json").stdout)
        self.assertEqual(created["status"], "backlog")
        dependent = self.root / archive.WORK_ROOT / "WORK-20260905130000-dependent.md"
        self.assertEqual(doctor.field_value(dependent.read_text(), "status"), "backlog")
        self.assertTrue(archive.route_path(self.root, dependent).is_file())
        self.assertEqual(self.check(full=True)[0], 0, self.check(full=True)[1])
        # Waiting work claims its branch without being reported as in progress.
        payload = doctor.status_payload(self.root, False)
        self.assertEqual((payload["active_work"], payload["unbound_work"], payload["unmatched_checkouts"]), ([], [], []))
        archive.write_artifact(self.root, dependent, task.set_frontmatter_field(dependent.read_text(), "branch", ""))
        payload = doctor.status_payload(self.root, False)
        self.assertEqual(payload["unbound_work"], [dependent.stem])
        self.assertEqual([row["branch"] for row in payload["unmatched_checkouts"]], ["task/dependent"])
        self.git("switch", "-c", "task/ready")
        created = json.loads(self.call(
            "workflow_task.py", "new", "ready", "--id", "WORK-20260905140000-ready",
            "--owned-path", "src/ready", "--depends-on", finished.stem, "--json").stdout)
        self.assertEqual(created["status"], "active")
        ready = self.root / archive.WORK_ROOT / "WORK-20260905140000-ready.md"
        self.assertEqual(doctor.field_value(ready.read_text(), "status"), "active")
        self.assertEqual(self.check(full=True)[0], 0, self.check(full=True)[1])

    def test_doctor_checks_a_project_skill_that_the_index_links_to(self):
        index = self.root / "project-skills/INDEX.md"
        original, empty, today = index.read_text(), "| None |  |  |  |  |  |", date.today().isoformat()
        self.assertIn(empty, original)
        linked = self.root / "modules/billing/skills/reconcile/SKILL.md"
        linked.parent.mkdir(parents=True)
        linked.write_text("# Reconcile\n\nKept beside the code it serves.\n")
        row = ("| [reconcile](../modules/billing/skills/reconcile/SKILL.md) | Reconcile a billing run "
               "| Outside billing | {status} | {verified} | 90 |")
        local = self.root / "project-skills/release-notes/SKILL.md"
        local.parent.mkdir()
        local.write_text((self.root / "zettelkasten/templates/project-skill.md").read_text().replace(
            "name: project-procedure-name", "name: release-notes"))
        local_row = f"| [release-notes](release-notes/SKILL.md) | Draft release notes | Hotfixes | active | {today} | 90 |\n"

        def rows(status, verified):
            index.write_text(original.replace(empty, local_row + row.format(status=status, verified=verified)))
            return self.check()

        self.assertEqual(rows("active", today)[0], 0, self.check()[1])
        self.assertIn("active project Skill needs a verification date", rows("active", "")[1])
        self.assertIn("invalid project Skill status 'draft'", rows("draft", today)[1])
        self.assertIn("WARN: modules/billing/skills/reconcile/SKILL.md: project Skill requires verification before use",
                      rows("needs-verification", today)[1])
        # A row named after a local Skill must lead to that Skill, not to another file that happens to exist.
        index.write_text(original.replace(empty, local_row.replace(
            "(release-notes/SKILL.md)", "(../modules/billing/skills/reconcile/SKILL.md)")))
        code, output = self.check()
        self.assertEqual(code, 1)
        self.assertEqual([line for line in output.splitlines() if line.startswith(("ERROR", "WARN"))], [
            "ERROR: project-skills/release-notes/SKILL.md: project Skill index row links another file: "
            "../modules/billing/skills/reconcile/SKILL.md"])
        # Every row named after a local Skill is checked, whichever comes first.
        wrong_row = ("| [release-notes](../modules/billing/skills/reconcile/SKILL.md) | Summarise a release "
                     f"| Hotfixes | draft | {today} | 90 |\n")
        for pair in (wrong_row + local_row, local_row + wrong_row):
            index.write_text(original.replace(empty, pair.rstrip("\n")))
            code, output = self.check()
            self.assertEqual((code, [line for line in output.splitlines() if line.startswith(("ERROR", "WARN"))]), (1, [
                "ERROR: project-skills/release-notes/SKILL.md: project Skill index row links another file: "
                "../modules/billing/skills/reconcile/SKILL.md",
                "ERROR: project-skills/INDEX.md: invalid project Skill status 'draft'"]))
        # A row that reaches a local Skill under another name is still checked as a row.
        index.write_text(original.replace(empty, local_row + local_row.replace("[release-notes]", "[notes]").replace(
            "Draft release notes", "Summarise a release").replace("| active |", "| draft |").rstrip("\n")))
        code, output = self.check()
        self.assertEqual((code, [line for line in output.splitlines() if line.startswith(("ERROR", "WARN"))]),
                         (1, ["ERROR: project-skills/INDEX.md: invalid project Skill status 'draft'"]))
        # A row quoted in a fenced block shows a format. It is not a row of the index.
        index.write_text(original.replace(empty, local_row.rstrip("\n")) + "\nThe earlier format:\n\n```markdown\n"
                         + local_row.replace("[release-notes]", "[notes]").replace("| active |", "| draft |") + "```\n")
        self.assertEqual(self.check()[0], 0, self.check()[1])
        linked.unlink()
        code, output = rows("active", today)
        self.assertEqual(code, 1)
        self.assertIn("project Skill index links a missing file: ../modules/billing/skills/reconcile/SKILL.md", output)
        self.assertNotIn("release-notes", output)

    def checkpoint(self, path, *args, expected=0):
        return self.call("workflow_task.py", "checkpoint", path.stem, "--completed-step", "slice one",
                         "--validation", r"tests pass in C:\new\1", "--next-action", "start slice two", *args,
                         expected=expected)

    def test_checkpoint_updates_a_record_that_keeps_its_own_labels(self):
        path = self.make_work(close=False)
        text = path.read_text().replace(
            "- Commit:\n", "- Project commit: abcdef1\n- Document commit: abcdef2\n").replace(
            "- Validation:\n", "- Validation: earlier run\n  - stale detail\n").replace(
            "- Risks or unresolved decisions:\n",
            "- Risks or unresolved decisions: do not delete the staging table\n  until the owner confirms\n").replace(
            "- Next allowed action:\n", "").replace(
            "- Goal:\n", "- Goal: keep the state under ## Context Checkpoint current\n")
        self.assertEqual((text.count("abcdef"), text.count("## Context Checkpoint")), (2, 2))
        path.write_text(text)
        self.checkpoint(path, "--commit", "abcdef3")
        section = doctor.section_body(path.read_text(), "Context Checkpoint")
        self.assertIn("- Project commit: abcdef1\n- Document commit: abcdef2\n", section)
        self.assertIn("- Commit: abcdef3\n", section)
        self.assertIn("- Validation: tests pass in C:\\new\\1\n", section)
        self.assertNotIn("stale detail", section)
        self.assertIn("- Risks or unresolved decisions: do not delete the staging table\n  until the owner confirms\n", section)
        self.assertNotIn("Next allowed action", section)
        self.assertEqual(doctor.field_value(path.read_text(), "next_action"), "start slice two")
        self.assertIn("- Goal: keep the state under ## Context Checkpoint current\n", path.read_text())
        self.checkpoint(path, "--risks", "none after the owner confirmed")
        self.assertIn("- Risks or unresolved decisions: none after the owner confirmed\n", path.read_text())
        self.assertNotIn("until the owner confirms", path.read_text())
        self.assertEqual(path.read_text().count("- Commit:"), 1)
        self.assertEqual(self.check()[0], 0, self.check()[1])

    def test_checkpoint_fills_the_template_labels_and_still_needs_the_section(self):
        path = self.make_work(close=False)
        self.checkpoint(path)
        section = doctor.section_body(path.read_text(), "Context Checkpoint")
        self.assertIn("- Risks or unresolved decisions: none known\n- Next allowed action: start slice two\n", section)
        path.write_text(path.read_text().replace("## Context Checkpoint", "## Notes"))
        before = path.read_bytes()
        result = self.call("workflow_task.py", "checkpoint", path.stem, "--completed-step", "x",
                           "--validation", "y", "--next-action", "z", expected=1)
        self.assertIn("missing ## Context Checkpoint", result.stderr)
        self.assertEqual(path.read_bytes(), before)

    def test_checkpoint_keeps_what_this_checkout_cannot_observe(self):
        path = self.make_work(close=False)
        kept = "- Worktree status: keep the ignored fixtures in the other worktree until they move back\n"
        open_point = "- Decide with the owner whether the specification changes.\n"
        text = path.read_text()
        self.assertEqual((text.count("- Worktree status:\n"), text.count("- Risks or unresolved decisions:\n")), (1, 1))
        path.write_text(text.replace("- Worktree status:\n", kept).replace("- Risks or unresolved decisions:\n", open_point))
        self.git("switch", "-c", "task/elsewhere")
        self.checkpoint(path)
        section = doctor.section_body(path.read_text(), "Context Checkpoint")
        self.assertIn("- Last completed step: slice one\n", section)
        self.assertIn(kept, section)
        self.assertIn(open_point, section)
        self.assertNotIn("Risks or unresolved decisions", section)
        self.checkpoint(path, "--worktree-status", "fixtures moved back")
        self.assertIn("- Worktree status: fixtures moved back\n", path.read_text())
        archive.write_artifact(self.root, path, task.set_frontmatter_field(path.read_text(), "branch", ""))
        self.checkpoint(path)
        self.assertIn("- Worktree status: fixtures moved back\n", path.read_text())
        archive.write_artifact(self.root, path, task.set_frontmatter_field(path.read_text(), "branch", "task/elsewhere"))
        self.checkpoint(path)
        self.assertNotIn("fixtures moved back", path.read_text())
        self.assertEqual(path.read_text().count("- Worktree status: "), 1)

    def test_helpers_keep_a_valid_route_and_never_drop_its_notes(self):
        path = self.make_work(close=False)
        route = archive.route_path(self.root, path)
        route.write_text(route.read_text() + "\nRelease window confirmed with the owner.\n")
        annotated = route.read_bytes()
        self.call("workflow_task.py", "checkpoint", path.stem, "--completed-step", "slice one",
                  "--validation", "unit tests pass", "--next-action", "start slice two")
        self.assertIn("- Last completed step: slice one", path.read_text())
        for arguments in (("reindex", "--dry-run"), ("reindex",)):
            self.call("workflow_archive.py", *arguments)
        self.assertEqual(route.read_bytes(), annotated)
        self.assertIn(f"WARN: {route.relative_to(self.root)}: open-work route holds notes beyond routing", self.check()[1])
        self.call("workflow_task.py", "learn-none", path.stem, "--reason", "No additional reusable lesson")
        before = path.read_bytes()
        self.assertIn("holds notes beyond routing", self.close(path, expected=1).stderr)
        with self.assertRaisesRegex(archive.ArchiveError, "holds notes beyond routing"):
            archive.write_artifact(self.root, path, task.set_frontmatter_field(path.read_text(), "branch", "task/renamed"))
        self.assertEqual((path.read_bytes(), route.read_bytes()), (before, annotated))
        path.write_text(path.read_text().replace("status: active", "status: done"))
        for arguments in (("reindex", "--dry-run"), ("reindex",)):
            self.assertIn("holds notes beyond routing", self.call("workflow_archive.py", *arguments, expected=1).stderr)
        self.assertEqual(route.read_bytes(), annotated)
        path.write_bytes(before)
        route.write_text(archive.route_text(path, path.read_text()))
        self.close(path)
        self.assertFalse(route.exists())

    def test_archive_refuses_to_remove_a_route_that_holds_notes(self):
        path = self.make_work()
        route = archive.route_path(self.root, path)
        route.write_text(archive.route_text(path, path.read_text()) + "\nRelease window confirmed with the owner.\n")
        before = (path.read_bytes(), route.read_bytes())
        for arguments in (("--dry-run",), ()):
            self.assertIn("holds notes beyond routing", self.archive(path, *arguments, expected=1).stderr)
        self.assertEqual((path.read_bytes(), route.read_bytes()), before)
        self.assertFalse((self.root / archive.ARCHIVE_ROOT / "work" / path.stem).exists())
        route.write_text(archive.route_text(path, path.read_text()))
        self.archive(path)
        self.assertFalse(route.exists())

    def test_a_source_line_that_carries_an_alias_is_a_note_and_is_not_dropped(self):
        path = self.make_work(close=False)
        route = archive.route_path(self.root, path)
        canonical = route.read_text()
        bare = f"Source: [[work/{path.stem}]]"
        self.assertEqual(canonical.count(bare), 1)
        annotated_routes = (
            canonical + "\nSource: [[work/WORK-20260101000000-old|keep the original fixtures until rollback]]\n",
            canonical.replace(bare, bare.replace("]]", "|waiting for the owner to confirm the window]]")),
        )
        before = path.read_bytes()
        for annotated in annotated_routes:
            with self.subTest(route=annotated):
                route.write_text(annotated)
                for arguments in (("reindex", "--dry-run"), ("reindex",)):
                    self.assertIn("holds notes beyond routing",
                                  self.call("workflow_archive.py", *arguments, expected=1).stderr)
                result = self.call("workflow_task.py", "checkpoint", path.stem, "--completed-step", "slice one",
                                   "--validation", "unit tests pass", "--next-action", "start slice two", expected=1)
                self.assertIn("holds notes beyond routing", result.stderr)
                self.assertEqual((path.read_bytes(), route.read_text()), (before, annotated))

    def test_reindex_rebuilds_a_route_whose_source_link_keeps_the_file_suffix(self):
        path = self.make_work(close=False)
        route = archive.route_path(self.root, path)
        canonical = route.read_text()
        bare = f"[[work/{path.stem}]]"
        self.assertEqual(canonical.count(bare), 1)
        route.write_text(canonical.replace(bare, f"[[work/{path.stem}.md]]"))
        code, output = self.check(full=True)
        self.assertEqual((code, [line for line in output.splitlines() if line.startswith(("ERROR", "WARN"))]), (1, [
            f"ERROR: {path.relative_to(self.root)}: stale work routing hint; update the route with its source"]))
        self.call("workflow_archive.py", "reindex")
        self.assertEqual(route.read_text(), canonical)

    def test_reindex_rebuilds_a_route_with_conflicting_routing_lines(self):
        finished = self.make_work("finished")
        path = self.make_work("current", close=False)
        route = archive.route_path(self.root, path)
        canonical = route.read_text()
        stale = f"ERROR: {path.relative_to(self.root)}: stale work routing hint; update the route with its source"
        # One conflicting line at a time, and a Source that resolves, so nothing else can explain the finding.
        for conflict in (f"Source: [[work/{finished.stem}]]", "Branch hint: `task/old`"):
            with self.subTest(conflict=conflict):
                route.write_text(canonical + "\n" + conflict + "\n")
                code, output = self.check(full=True)
                self.assertEqual((code, [line for line in output.splitlines() if line.startswith(("ERROR", "WARN"))]),
                                 (1, [stale]))
                self.call("workflow_archive.py", "reindex")
                self.assertEqual(route.read_text(), canonical)
                self.assertEqual(self.check(full=True)[0], 0, self.check(full=True)[1])

    def test_close_refuses_work_whose_dependency_is_not_done(self):
        prerequisite = self.make_work("prerequisite", close=False)
        self.git("switch", "-c", "task/dependent")
        dependent = self.root / archive.WORK_ROOT / "WORK-20260905130000-dependent.md"
        self.call("workflow_task.py", "new", "dependent", "--id", dependent.stem,
                  "--owned-path", "src/dependent", "--depends-on", prerequisite.stem)
        dependent.write_text(dependent.read_text().replace("- [ ] Criterion", "- [x] Criterion"))
        self.call("workflow_task.py", "learn-none", dependent.stem, "--reason", "No additional reusable lesson")
        before = dependent.read_bytes()
        self.assertIn(f"dependencies are not done: {prerequisite.stem}", self.close(dependent, expected=1).stderr)
        self.assertEqual(dependent.read_bytes(), before)
        self.assertTrue(archive.route_path(self.root, dependent).is_file())
        self.call("workflow_task.py", "learn-none", prerequisite.stem, "--reason", "No additional reusable lesson")
        self.close(prerequisite)
        self.close(dependent)
        self.assertEqual(self.check(full=True)[0], 0, self.check(full=True)[1])

    def test_close_and_learn_status_need_a_recorded_learning_check_and_acceptance(self):
        path = self.make_work(close=False)
        original = path.read_text()
        template_row = next(line for line in original.splitlines() if line.endswith("| pending |  |  |"))
        path.write_text(original.replace(template_row + "\n", ""))
        before = path.read_bytes()
        result = self.call("workflow_task.py", "learn-status", path.stem, "--require-complete", expected=1)
        self.assertIn("the Learning Check is incomplete", result.stdout)
        self.assertIn("the Learning Check is incomplete", self.close(path, expected=1).stderr)
        self.assertEqual(path.read_bytes(), before)
        self.assertTrue(archive.route_path(self.root, path).is_file())
        path.write_text(original)
        self.call("workflow_task.py", "learn-none", path.stem, "--reason", "No additional reusable lesson")
        self.call("workflow_task.py", "learn-status", path.stem, "--require-complete")
        complete = path.read_text()
        path.write_text(complete.replace("## Goal And Acceptance", "## Goal"))
        before = path.read_bytes()
        self.assertIn("missing ## Goal And Acceptance", self.close(path, expected=1).stderr)
        self.assertEqual(path.read_bytes(), before)
        path.write_text(complete)
        self.close(path)

    def test_close_reads_gates_from_the_section_and_not_from_prose_that_names_it(self):
        path = self.make_work(close=False, route="governed")
        self.call("workflow_task.py", "learn-none", path.stem, "--reason", "No additional reusable lesson")
        text = path.read_text()
        self.assertEqual(text.count("- Goal:\n"), 1)
        self.assertIn("|  |  |  | pending |", doctor.section_body(text, "Governed Gates"))
        path.write_text(text.replace(
            "- Goal:\n", "- Goal: settle every row under ## Governed Gates before ## Closure is filled in\n"))
        route = archive.route_path(self.root, path)
        before = (path.read_bytes(), route.read_bytes())
        self.assertIn("governed gates still contain a pending gate", self.close(path, expected=1).stderr)
        self.assertEqual((path.read_bytes(), route.read_bytes()), before)
        path.write_text(path.read_text().replace("|  |  |  | pending |", "| Review | owner | evidence | approved |"))
        self.close(path)
        self.assertEqual(self.check(full=True)[0], 0, self.check(full=True)[1])

    def test_learning_check_is_read_under_a_heading_with_a_suffix(self):
        path = self.make_work(close=False)
        text = path.read_text()
        self.assertEqual(text.count("## Experience Candidates\n"), 1)
        path.write_text(text.replace("## Experience Candidates\n", "## Experience Candidates — 2026-09-05\n"))
        self.assertEqual(self.check()[0], 0, self.check()[1])
        self.call("workflow_task.py", "learn-none", path.stem, "--reason", "No additional reusable lesson")
        reported = json.loads(self.call(
            "workflow_task.py", "learn-status", path.stem, "--require-complete", "--json").stdout)
        self.assertEqual((reported["complete"], reported["pending"], len(reported["candidates"])), (True, 0, 1))
        self.close(path)
        self.assertEqual(self.check(full=True)[0], 0, self.check(full=True)[1])

    def test_a_candidate_in_a_later_section_counts_for_every_check_and_command(self):
        path = self.make_work(close=False)
        self.call("workflow_task.py", "learn-none", path.stem, "--reason", "No additional reusable lesson")
        text = path.read_text()
        self.assertEqual((text.count("## Experience Candidates\n"), text.count("## Context Checkpoint\n")), (1, 1))
        # Another section sits between the two tables, with rows that would pass for candidates if it were read.
        later = ("## Release Steps\n\n"
                 "| Step | Owner | State | Where | Note |\n|---|---|---|---|---|\n"
                 "| Publish the package | owner | pending | registry | waits for the tag |\n\n"
                 "## Experience Candidates — 2026-09-06\n\n"
                 "| Candidate | Reuse shape | Decision | Destination | Evidence |\n|---|---|---|---|---|\n"
                 "| Pin the fixture clock | gotcha | pending |  | Evidence: second review |\n\n")
        path.write_text(text.replace("## Experience Candidates\n", "## Experience Candidates — 2026-09-05\n").replace(
            "## Context Checkpoint\n", later + "## Context Checkpoint\n"))
        before = path.read_bytes()
        reported = json.loads(self.call(
            "workflow_task.py", "learn-status", path.stem, "--require-complete", "--json", expected=1).stdout)
        self.assertEqual((reported["complete"], reported["pending"]), (False, 1))
        self.assertEqual([row["candidate"] for row in reported["candidates"]],
                         ["No reusable lesson", "Pin the fixture clock"])
        self.assertTrue(doctor.has_pending_experience_decision(path.read_text()))
        self.assertFalse(archive.learning_check_complete(path.read_text()))
        self.assertIn("pending decision", self.close(path, expected=1).stderr)
        self.assertEqual(path.read_bytes(), before)
        self.assertTrue(archive.route_path(self.root, path).is_file())
        self.call("workflow_task.py", "learn-add", path.stem, "--candidate", "Record the clock source",
                  "--shape", "fact", "--evidence", "third review")
        self.assertIn("| Evidence: second review |\n| Record the clock source | fact | pending |", path.read_text())
        for candidate in ("Pin the fixture clock", "Record the clock source"):
            self.call("workflow_task.py", "learn-decide", path.stem, "--candidate", candidate,
                      "--decision", "not-promoted", "--reason", "Covered by the fixture note")
        self.close(path)
        self.assertEqual(self.check(full=True)[0], 0, self.check(full=True)[1])

    def test_a_table_quoted_in_a_fenced_block_is_not_part_of_the_learning_check(self):
        # A blanked text keeps every position and, whatever a block contains, the line numbers that
        # str.splitlines() gives and the commands write by.
        breaks = "\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029\r"
        sample = "a\n```\n" + "".join(f"x{char}" for char in breaks) + "y\r\nz\n```\nb\n"
        shown = doctor.mask_code(sample)
        self.assertEqual((len(shown), [len(line) for line in shown.splitlines()], shown.split()),
                         (len(sample), [len(line) for line in sample.splitlines()], ["a", "b"]))
        path = self.make_work(close=False)
        text = path.read_text()
        placeholder = next(line for line in text.splitlines() if line.endswith("| pending |  |  |"))
        self.assertEqual((text.count(placeholder + "\n"), text.count("## Experience Candidates\n\n")), (1, 1))

        def quoted(row):
            # The example is followed by a table of the review itself, which belongs to no candidate section.
            return ("\n## Review\n\nThe shape a reviewer expects:\n\n~~~markdown\n## Experience Candidates\n\n"
                    "| Candidate | Reuse shape | Decision | Destination | Evidence |\n|---|---|---|---|---|\n"
                    + row + "\n~~~\n\n| Reviewer | Round | State | Where | Note |\n|---|---|---|---|---|\n"
                    "| second reviewer | 2 | pending | review notes | waits for the fix |\n")

        # A decided row in an example does not complete a real table that is still empty.
        path.write_text(text.replace(placeholder + "\n", "")
                        + quoted("| Sample lesson | fact | not-promoted | work item | Evidence: sample |"))
        before = path.read_bytes()
        self.assertFalse(archive.learning_check_complete(path.read_text()))
        self.assertIn("the Learning Check is incomplete", self.close(path, expected=1).stderr)
        self.assertIn("missing its writable row", self.call(
            "workflow_task.py", "learn-none", path.stem, "--reason", "No additional reusable lesson", expected=1).stderr)
        self.assertEqual(path.read_bytes(), before)
        # A pending row in an example neither blocks the real table nor takes what a command writes, whether the
        # example has a heading of its own or sits inside the real section, and a heading quoted above the real
        # table does not end its section.
        example = quoted("|  | fact | pending |  |  |")
        inner = "```text\n## how the rows were collected\n|  | fact | pending |  |  |\n```\n\n"
        path.write_text(text.replace("## Experience Candidates\n\n", "## Experience Candidates\n\n" + inner) + example)
        self.call("workflow_task.py", "learn-none", path.stem, "--reason", "No additional reusable lesson")
        self.assertFalse(doctor.has_pending_experience_decision(path.read_text()))
        self.call("workflow_task.py", "learn-add", path.stem, "--candidate", "Pin the fixture clock",
                  "--shape", "gotcha", "--evidence", "second review")
        written = path.read_text()
        self.assertTrue(written.endswith(example))
        self.assertIn("## Experience Candidates\n\n" + inner, written)
        self.assertIn("| Learning Check: No additional reusable lesson |\n| Pin the fixture clock | gotcha | pending |",
                      written)
        self.call("workflow_task.py", "learn-decide", path.stem, "--candidate", "Pin the fixture clock",
                  "--decision", "not-promoted", "--reason", "Covered by the fixture note")
        self.close(path)
        self.assertEqual(self.check(full=True)[0], 0, self.check(full=True)[1])

    def test_a_fence_marker_quoted_in_a_block_does_not_hide_the_real_table(self):
        path = self.make_work(close=False)
        text = path.read_text()
        header = next(line for line in text.splitlines() if line.startswith("| Candidate |"))
        placeholder = next(line for line in text.splitlines() if line.endswith("| pending |  |  |"))
        head = header + "\n|---|---|---|---|---|\n"
        self.assertEqual(text.count(head + placeholder + "\n"), 1)
        real = head + "| Budget the retries | rule | pending |  | Evidence: collect traces |\n"
        # The block quotes a document that opens a block of its own. Only the last line ends the outer one.
        example = ("~~~text\n~~~markdown\n" + head
                   + "| Pin the fixture clock | gotcha | not-promoted | work item | Evidence: verified |\n~~~\n\n")
        path.write_text(text.replace(head + placeholder + "\n", example + real))
        before = path.read_bytes()
        reported = json.loads(self.call(
            "workflow_task.py", "learn-status", path.stem, "--require-complete", "--json", expected=1).stdout)
        self.assertEqual([row["candidate"] for row in reported["candidates"]], ["Budget the retries"])
        self.assertFalse(archive.learning_check_complete(path.read_text()))
        self.assertIn("pending decision", self.close(path, expected=1).stderr)
        self.assertEqual(path.read_bytes(), before)
        self.call("workflow_task.py", "learn-add", path.stem, "--candidate", "Record the clock source",
                  "--shape", "fact", "--evidence", "third review")
        self.assertIn(example + real + "| Record the clock source | fact | pending |  | Evidence: third review |\n",
                      path.read_text())
        # A code span that starts a line opens no block, so the table after it is still read.
        path.write_text(text.replace(
            head + placeholder + "\n",
            head + "| Pin the fixture clock | gotcha | not-promoted | work item | Evidence: verified |\n\n"
            "```git status``` printed a clean tree before the second run.\n\n" + real))
        before = path.read_bytes()
        self.assertIn("pending decision", self.close(path, expected=1).stderr)
        self.assertEqual(path.read_bytes(), before)

    def test_a_record_quoted_in_a_review_is_not_read_or_written_as_the_record(self):
        fresh = (self.root / "zettelkasten/templates/work-item.md").read_text()
        # The review quotes the record as it stood: an undecided candidate and an unfilled closure.
        quoted = ("The record before this change:\n\n```markdown\n## Experience Candidates\n"
                  + doctor.section_body(fresh, "Experience Candidates") + "## Closure\n"
                  + doctor.section_body(fresh, "Closure").rstrip("\n") + "\n```\n\n")
        self.assertIn("| pending |  |  |\n", quoted)
        self.assertIn("- Acceptance complete: yes / no\n", quoted)
        path = self.make_work(close=False)
        self.call("workflow_task.py", "learn-none", path.stem, "--reason", "No additional reusable lesson")
        text = path.read_text()
        self.assertEqual(text.count("## Experience Candidates\n"), 1)
        path.write_text(text.replace("## Experience Candidates\n", quoted + "## Experience Candidates\n"))
        self.close(path)
        written = path.read_text()
        self.assertIn(quoted, written)
        closure = doctor.section_body(written, "Closure")
        for label in ("Acceptance complete", "Required gates closed", "Experience Promotion complete",
                      "Durable writeback complete"):
            self.assertIn(f"- {label}: yes\n", closure)
        self.assertIn("- Integration result: Verified fixture\n", closure)
        self.assertEqual(self.check(full=True)[0], 0, self.check(full=True)[1])
        # Closed by hand with only the quote filled in: the record itself still states nothing.
        filled = quoted.replace(": yes / no", ": yes").replace("- Integration result:", "- Integration result: merged")
        self.assertEqual(filled.count(": yes\n"), 4)
        path.write_text(task.set_frontmatter_field(text, "status", "done").replace(
            "## Experience Candidates\n", filled + "## Experience Candidates\n"))
        code, output = self.check(full=True)
        self.assertEqual(code, 1)
        self.assertIn("closed work has incomplete Experience Promotion", output)
        self.assertIn("finish the Learning Check", self.archive(path, expected=1).stderr)
        # A required section that exists only as a quote is missing, and the finding says why.
        path.write_text(text.replace("## Experience Candidates\n", quoted, 1))
        self.assertIn("work item is missing ## Experience Candidates: it appears only inside a fenced code block",
                      self.check(full=True)[1])
        before = path.read_bytes()
        result = self.call("workflow_task.py", "learn-add", path.stem, "--candidate", "Record the clock source",
                           "--shape", "fact", "--evidence", "third review", expected=1)
        self.assertIn("missing ## Experience Candidates: it appears only inside a fenced code block", result.stderr)
        self.assertEqual(path.read_bytes(), before)

    def test_quoted_acceptance_and_gates_do_not_stand_in_for_the_record(self):
        path = self.make_work(close=False, route="governed")
        self.call("workflow_task.py", "learn-none", path.stem, "--reason", "No additional reusable lesson")
        text = path.read_text()
        self.assertEqual((text.count("## Parent Coordination\n"), text.count("- [x] Criterion 2\n")), (1, 1))
        # An earlier draft, quoted ahead of the real sections, shows everything settled. In the record itself a
        # criterion is still open, after a note whose quoted heading must not end the section, and so is a gate.
        draft = ("## Earlier Draft\n\n```markdown\n## Goal And Acceptance\n\n- [x] Quoted criterion\n\n"
                 "## Governed Gates\n\n| Gate or decision | Owner or approver | Required evidence | Status |\n"
                 "|---|---|---|---|\n| Quoted review | owner | evidence | approved |\n```\n\n")
        note = "```markdown\n## Heading of the note this criterion refers to\n```\n\n"
        path.write_text(text.replace("## Parent Coordination\n", draft + "## Parent Coordination\n").replace(
            "- [x] Criterion 2\n", note + "- [ ] Criterion 2\n"))
        self.assertTrue(doctor.has_pending_governed_gate(path.read_text()))
        self.assertTrue(archive.has_unchecked_acceptance(path.read_text()))
        route = archive.route_path(self.root, path)
        before = (path.read_bytes(), route.read_bytes())
        self.assertIn("governed gates still contain a pending gate", self.close(path, expected=1).stderr)
        path.write_text(path.read_text().replace("|  |  |  | pending |", "| Review | owner | evidence | approved |"))
        self.assertIn("unchecked", self.close(path, expected=1).stderr)
        path.write_text(path.read_text().replace("| Review | owner | evidence | approved |", "|  |  |  | pending |"))
        self.assertEqual((path.read_bytes(), route.read_bytes()), before)
        path.write_text(path.read_text().replace("|  |  |  | pending |", "| Review | owner | evidence | approved |").replace(
            "- [ ] Criterion 2\n", "- [x] Criterion 2\n"))
        self.close(path)
        self.assertEqual(self.check(full=True)[0], 0, self.check(full=True)[1])

    def test_checkpoint_reads_and_writes_its_labels_outside_quoted_examples(self):
        path = self.make_work(close=False)
        text = path.read_text()
        labels = "- Last completed step:\n- Commit:\n- Validation:\n"
        self.assertEqual(text.count(labels), 1)
        quoted = "```markdown\n- Commit: abc1234, as the handoff note showed it\n- Validation: quoted run\n```\n"
        # The quote comes first. The record's own Validation carries its evidence as an indented block, and
        # the block goes with the value it belonged to as a whole, the part after its blank line too.
        path.write_text(text.replace(labels, quoted + "\n- Last completed step:\n- Commit:\n"
                                     "- Validation: earlier run\n  ```text\n  stale output\n\n  stale summary\n  ```\n"))
        for commit in ("abcdef2", "abcdef3"):
            self.checkpoint(path, "--commit", commit)
        written = path.read_text()
        self.assertIn(quoted + "\n- Last completed step: slice one\n- Commit: abcdef3\n"
                      "- Validation: tests pass in C:\\new\\1\n- Worktree status:", written)
        self.assertNotIn("stale", written)
        self.assertEqual([written.count(f"\n- {label}:") for label in ("Worktree status", "Risks or unresolved decisions",
                                                                       "Next allowed action")], [1, 1, 1])
        self.assertEqual(written[written.index("## Closure"):], text[text.index("## Closure"):])
        # A label the record lacks is added after its own last bullet and the block indented under it, blank
        # line included, and not inside a quote that ends the section.
        own = "- Last completed step:\n- Validation:\n- Worktree status:\n- Risks or unresolved decisions:\n- Next allowed action:\n"
        kept = "- Handoff note: as received\n  ```text\n  first line\n\n  - Commit: quoted under the last bullet\n  ```\n"
        self.assertEqual(text.replace("- Commit:\n", "").count(own), 1)
        path.write_text(text.replace("- Commit:\n", "").replace(own, own + kept + "\n" + quoted))
        for commit in ("abcdef3", "abcdef4"):
            self.checkpoint(path, "--commit", commit)
            self.assertIn("- Next allowed action: start slice two\n" + kept + f"- Commit: {commit}\n\n" + quoted,
                          path.read_text())
        self.assertEqual(self.check()[0], 0, self.check()[1])

    def test_a_block_that_never_closes_is_not_written_into(self):
        path = self.make_work(close=False)
        self.call("workflow_task.py", "learn-none", path.stem, "--reason", "No additional reusable lesson")
        text = path.read_text()
        labels = ("- Last completed step:\n- Commit:\n- Validation:\n- Worktree status:\n"
                  "- Risks or unresolved decisions:\n- Next allowed action:\n")
        last = "- Next allowed action:\n"
        self.assertEqual((text.count(labels), text.count("- Validation:\n")), (1, 1))
        # Pasted output is left open at the margin, so the rest of the file reads as code. A label the record
        # lacks goes in above the block, and the closure below is hidden, which the refusal says.
        path.write_text(text.replace("- Validation:\n", "").replace(last, last + "```text\nraw output\n"))
        self.checkpoint(path)
        self.assertIn(last.rstrip("\n") + " start slice two\n- Validation: tests pass in C:\\new\\1\n```text\n", path.read_text())
        before = path.read_bytes()
        result = self.close(path, expected=1)
        self.assertIn("missing ## Closure: it appears only inside a fenced code block", result.stderr)
        self.assertEqual(path.read_bytes(), before)
        # With no bullet above the block, the only place for a label is inside it, where it would never be read back.
        path.write_text(text.replace(labels, "```text\nraw output\n"))
        before = path.read_bytes()
        result = self.checkpoint(path, expected=1)
        self.assertIn("## Context Checkpoint holds a fenced code block that is never closed", result.stderr)
        self.assertIn("'- Last completed step:'", result.stderr)
        self.assertEqual(path.read_bytes(), before)
        # A label that stands inside the block is not read, and a second one is not added beside it. Closing
        # the block brings the first one back.
        path.write_text(text.replace("- Last completed step:\n- Commit:\n- Validation:\n",
                                     "- Last completed step: old\n- Commit: old commit\n\n~~~log\npasted output\n- Validation: old check\n"))
        before = path.read_bytes()
        result = self.checkpoint(path, expected=1)
        self.assertIn("holds a fenced code block that is never closed; close it before '- Validation:' is added", result.stderr)
        self.assertEqual(path.read_bytes(), before)
        path.write_text(path.read_text().replace("pasted output\n", "pasted output\n~~~\n"))
        self.checkpoint(path)
        self.assertEqual([line for line in path.read_text().splitlines() if line.startswith("- Validation:")],
                         ["- Validation: tests pass in C:\\new\\1"])
        # Left open under a label whose whole value is replaced, the block goes with the old value and nothing
        # below it is taken along.
        path.write_text(text.replace("- Validation:\n", "- Validation: see\n  ```text\n  raw output\n"))
        self.checkpoint(path)
        written = path.read_text()
        self.assertIn("- Validation: tests pass in C:\\new\\1\n- Worktree status:", written)
        self.assertNotIn("raw output", written)
        self.assertEqual(written[written.index("- Next allowed action:"):],
                         text[text.index("- Next allowed action:"):].replace(last, last.rstrip("\n") + " start slice two\n"))
        # Left open under the last bullet, the block ends with that bullet: the label the record lacks goes
        # after it, and the sections below are still read.
        opened = "- Handoff note: as received\n  ```text\n  raw output\n"
        path.write_text(text.replace("- Validation:\n", "").replace(last, last + opened))
        for _ in range(2):
            self.checkpoint(path)
        written = path.read_text()
        self.assertIn(opened + "- Validation: tests pass in C:\\new\\1\n", written)
        self.assertEqual(written.count("- Validation:"), 1)
        self.assertEqual(written[written.index("## Closure"):], text[text.index("## Closure"):])
        self.close(path)
        self.assertEqual(self.check(full=True)[0], 0, self.check(full=True)[1])

    def test_checkpoint_replaces_one_bullet_and_leaves_the_next_one_whole(self):
        path = self.make_work(close=False)
        text = path.read_text()
        self.assertEqual((text.count("- Validation:\n"), text.count("- Risks or unresolved decisions:\n")), (1, 1))
        kept = "- Handoff note: keep\n  ~~~sh\n  save_backup\n  ~~~\n"
        # The old value's block was never closed, or it sits in an item of its own. Either way the bullet
        # ends where the next one starts, and the next one has a block as well.
        for old in ("- Validation: old check\n  ~~~text\n  previous output\n",
                    "- Validation: old check\n  - ~~~text\n    previous output\n\n    its summary\n    ~~~\n"):
            path.write_text(text.replace("- Validation:\n", old + kept))
            self.checkpoint(path)
            written = path.read_text()
            self.assertIn("- Validation: tests pass in C:\\new\\1\n" + kept + "- Worktree status:", written)
            self.assertNotIn("previous output", written)
            self.assertNotIn("its summary", written)
        # A block that stands free under the label, its fence one column in, is no part of the old value. It
        # stays whole, the part after its blank line too.
        free = " ~~~text\n earlier output\n\n its summary\n ~~~\n"
        path.write_text(text.replace("- Validation:\n", "- Validation: old check\n" + free + kept))
        self.checkpoint(path)
        self.assertIn("- Validation: tests pass in C:\\new\\1\n" + free + kept + "- Worktree status:", path.read_text())
        # Text one column in continues the old value's paragraph and goes with it. An item one column in is
        # the next item: it stays, and so does the block under it, the part after its blank line too.
        sibling = " - Handoff note: keep\n   - ~~~sh\n     check\n\n     save_backup\n     ~~~\n"
        path.write_text(text.replace("- Validation:\n", "- Validation: old check\n and its second line\n" + sibling))
        self.checkpoint(path)
        self.assertIn("- Validation: tests pass in C:\\new\\1\n" + sibling + "- Worktree status:", path.read_text())
        # A block left open under the old value takes nothing from the sections below, whatever blocks they hold.
        tail = "\n## Review Notes\n\n~~~sh\nrun the suite\n~~~\n"
        path.write_text(text.replace("- Validation:\n", "- Validation: old check\n  ~~~text\n  previous output\n").replace(
            "- Risks or unresolved decisions:\n", "- Risks or unresolved decisions: keep this risk\n") + tail)
        self.checkpoint(path)
        written = path.read_text()
        self.assertNotIn("previous output", written)
        self.assertIn("- Validation: tests pass in C:\\new\\1\n- Worktree status:", written)
        self.assertIn("- Risks or unresolved decisions: keep this risk\n", written)
        self.assertEqual(written[written.index("## Closure"):], text[text.index("## Closure"):] + tail)
        self.assertEqual(self.check()[0], 0, self.check()[1])

    def test_a_fence_is_read_where_markdown_reads_it(self):
        path = self.make_work(close=False, route="governed")
        self.call("workflow_task.py", "learn-none", path.stem, "--reason", "No additional reusable lesson")
        text = path.read_text()
        gates = "| Gate or decision | Owner or approver | Required evidence | Status |\n|---|---|---|---|\n"
        self.assertEqual((text.count(gates + "|  |  |  | pending |\n"), text.count("- [x] Criterion 2\n"),
                          text.count("## Closure\n")), (1, 1, 1))
        approved = text.replace(gates + "|  |  |  | pending |\n", gates + "| Review | owner | evidence | approved |\n")
        listed = "- ~~~sh\n  make check\n  ~~~\n\n"
        route = archive.route_path(self.root, path)

        def pending_after(lead):
            # A fence in `lead` that is read as closing where it opens leaves the last block here to hide the gate.
            return text.replace(gates + "|  |  |  | pending |\n",
                                lead + gates + "| Review | owner | evidence | pending |\n\n~~~text\noutput\n~~~\n")

        # A block that opens after a list marker ends at its own closing fence, and fence markers shown as
        # indented code open nothing. Neither hides the gate or the criterion that follows.
        for changed, refusal in (
            (pending_after(listed), "governed gates still contain a pending gate"),
            # A table is no paragraph. The line at the margin after it ends the list item that holds it, so the
            # fence under that line stands free, and an item numbered 2 starts right under a table.
            (pending_after("- | a | b |\n  |---|---|\nSample run\n  ~~~sh\nmake check\n  ~~~\n\n"),
             "governed gates still contain a pending gate"),
            (pending_after("| a | b |\n|---|---|\n2. ~~~sh\n   make check\n   ~~~\n\n"),
             "governed gates still contain a pending gate"),
            # A digit that is not ASCII numbers no item, so the fence under this line is not inside one.
            (pending_after("\uff11. Evidence\n\n   ~~~sh\nmake check\n   ~~~\n\n"),
             "governed gates still contain a pending gate"),
            (text.replace(gates + "|  |  |  | pending |\n",
                          "Open it like this:\n\n    ~~~sh\n\n" + gates + "| Review | owner | evidence | pending |\n\n"
                          "and end it like this:\n\n    ~~~\n"),
             "governed gates still contain a pending gate"),
            (approved.replace("- [x] Criterion 2\n", "- [x] Criterion 2\n" + listed
                              + "- [ ] Criterion 3 is still open\n\n~~~text\noutput\n~~~\n"),
             "unchecked"),
        ):
            path.write_text(changed)
            before = (path.read_bytes(), route.read_bytes())
            self.assertIn(refusal, self.close(path, expected=1).stderr)
            self.assertEqual((path.read_bytes(), route.read_bytes()), before)
        # The closure that is filled is the record's own, not the one a review quotes after it.
        real = text[text.index("## Closure\n"):text.index("\n## Investigation Detail")]
        quoted = "\n## Review Notes\n\nThe closure should read:\n\n~~~\n" + real + "\n~~~\n"
        path.write_text(approved.replace("## Closure\n", "## Handoff\n\n" + listed + "## Closure\n") + quoted)
        self.close(path)
        written = path.read_text()
        self.assertTrue(written.endswith(quoted))
        self.assertIn("- Integration result: Verified fixture\n", doctor.section_body(written, "Closure"))
        self.assertEqual(self.check(full=True)[0], 0, self.check(full=True)[1])

    def test_a_write_that_changes_how_the_lines_after_it_are_read_is_refused(self):
        path = self.make_work(close=False, route="governed")
        self.call("workflow_task.py", "learn-none", path.stem, "--reason", "No additional reusable lesson")
        text = path.read_text()
        gates = text[text.index("## Governed Gates\n"):text.index("## Context Pack\n")]
        last = "- Next allowed action:\n"
        self.assertEqual((gates.count("|  |  |  | pending |\n"), text.count(last), text.count("- Validation:\n"),
                          text.count("- Last completed step:\n- Commit:\n")), (1, 1, 1, 1))
        # The gates follow the checkpoint, after an example whose fence is indented like the block under the old
        # value. Without that block `Example:` would continue the new bullet, the example's fence would lie inside
        # the bullet and end at `output`, and its closing fence would open a block over the gates.
        old = "  ~~~log\n  previous result\n  ~~~\n"
        example = "Example:\n  ~~~text\noutput\n  ~~~\n\n"
        pending = gates.replace("|  |  |  | pending |", "| Review | owner | trace | pending |") + "~~~text\nnotes\n~~~\n\n"
        moved = text.replace(gates, "")
        for record, label in (
            (moved.replace(last, "- Next allowed action: old\n" + old + example + pending), "Next allowed action"),
            # The same for a label the record lacks, which goes in after the last bullet and the block under it.
            (moved.replace("- Validation:\n", "").replace(last, last + "- Handoff note: keep\n" + old + example + pending),
             "Validation"),
        ):
            path.write_text(record)
            result = self.checkpoint(path, expected=1)
            self.assertIn(f"setting '- {label}:' in ## Context Checkpoint would change which of the lines after it "
                          "are read as code", result.stderr)
            self.assertEqual(path.read_text(), record)
            self.assertIn("governed gates still contain a pending gate", self.close(path, expected=1).stderr)
            # After a blank line the example is no part of the bullet, and the gate is still seen once it is written.
            path.write_text(record.replace(old + example, old + "\n" + example))
            self.checkpoint(path)
            self.assertIn("- Validation: tests pass in C:\\new\\1\n", path.read_text())
            self.assertIn("governed gates still contain a pending gate", self.close(path, expected=1).stderr)
        # A label that the example quotes is not taken for the record's own.
        quoted = "Example:\n  ~~~text\n- Commit: quoted\n  ~~~\n"
        record = text.replace("- Last completed step:\n- Commit:\n",
                              "- Last completed step: old\n" + old + quoted + "- Commit: abcdef0\n")
        path.write_text(record)
        self.assertIn("setting '- Last completed step:'", self.checkpoint(path, "--commit", "abcdef1", expected=1).stderr)
        self.assertEqual(path.read_text(), record)
        path.write_text(record.replace(old + quoted, old + "\n" + quoted))
        self.checkpoint(path, "--commit", "abcdef1")
        self.assertIn("- Last completed step: slice one\n\n" + quoted + "- Commit: abcdef1\n", path.read_text())
        # A row written at the margin would end the list item that holds the table, and the example under the
        # table would no longer be code: its row would be a candidate.
        header = next(line for line in text.splitlines() if line.startswith("| Candidate |"))
        section = text[text.index("## Experience Candidates\n"):text.index("## Context Checkpoint\n")]
        nested = ("## Experience Candidates\n\n- Collected so far:\n  - " + header + "\n    |---|---|---|---|---|\n"
                  "    | Pin the fixture clock | gotcha | pending |  | Evidence: second review |\n"
                  "    ~~~md\n    | Budget the retries | rule | pending |  | Evidence: an example |\n    ~~~\n\n")
        record = text.replace(section, nested)
        path.write_text(record)
        for command in (("learn-add", "--candidate", "Record the clock source", "--shape", "fact", "--evidence", "third review"),
                        ("learn-decide", "--candidate", "Pin the fixture clock", "--decision", "not-promoted",
                         "--reason", "Covered by the fixture note")):
            result = self.call("workflow_task.py", command[0], path.stem, *command[1:], expected=1)
            self.assertIn("writing the row would change which of the lines after it are read as code", result.stderr)
            self.assertEqual(path.read_text(), record)
        reported = json.loads(self.call("workflow_task.py", "learn-status", path.stem, "--json").stdout)
        self.assertEqual([row["candidate"] for row in reported["candidates"]], ["Pin the fixture clock"])

    def test_a_table_shown_as_indented_code_is_not_part_of_the_learning_check(self):
        path = self.make_work(close=False)
        text = path.read_text()
        header = next(line for line in text.splitlines() if line.startswith("| Candidate |"))
        placeholder = next(line for line in text.splitlines() if line.endswith("| pending |  |  |"))
        head = header + "\n|---|---|---|---|---|\n"
        self.assertEqual(text.count(head + placeholder + "\n"), 1)

        def indented(*rows):
            return "".join(f"    {line}\n" for line in (header, "|---|---|---|---|---|", *rows))

        def shown(row):
            # Four columns in after a blank line, the fence markers too: Markdown renders all of it as code.
            return "    ~~~md\n" + indented(row) + "    ~~~\n\n"

        # A decided row in the example does not complete a section that has no table of its own.
        path.write_text(text.replace(head + placeholder + "\n",
                                     shown("| Sample lesson | fact | not-promoted | work item | Evidence: sample |")))
        before = path.read_bytes()
        self.assertFalse(archive.learning_check_complete(path.read_text()))
        self.assertIn("the Learning Check is incomplete", self.close(path, expected=1).stderr)
        self.assertEqual(path.read_bytes(), before)
        # Its empty row does not take a new candidate, and its pending row is not decided as if it were a real one.
        example = shown("|  | fact | pending |  |  |") + shown("| Budget the retries | rule | pending |  | Evidence: collect traces |")
        path.write_text(text.replace(head + placeholder + "\n", example + head + placeholder + "\n"))
        self.call("workflow_task.py", "learn-add", path.stem, "--candidate", "Pin the fixture clock",
                  "--shape", "gotcha", "--evidence", "second review")
        result = self.call("workflow_task.py", "learn-decide", path.stem, "--candidate", "Budget the retries",
                           "--decision", "not-promoted", "--reason", "Covered elsewhere", expected=1)
        self.assertIn("experience candidate does not exist: Budget the retries", result.stderr)
        self.assertIn(example + head + "| Pin the fixture clock | gotcha | pending |  | Evidence: second review |\n",
                      path.read_text())
        # Under a list item the columns count from the item's text, so a table two columns into it is the record's own.
        path.write_text(text.replace(head + placeholder + "\n", "- Collected so far:\n\n" + indented(
            "| Budget the retries | rule | pending |  | Evidence: collect traces |")))
        reported = json.loads(self.call("workflow_task.py", "learn-status", path.stem, "--json").stdout)
        self.assertEqual([row["candidate"] for row in reported["candidates"]], ["Budget the retries"])
        self.assertIn("pending decision", self.close(path, expected=1).stderr)

    def test_a_record_with_crlf_line_endings_is_archived_by_the_same_reading(self):
        path = self.make_work()
        text = path.read_text()
        section = text[text.index("## Experience Candidates\n"):text.index("## Context Checkpoint\n")]
        head = next(line for line in section.splitlines() if line.startswith("| Candidate |")) + "\n|---|---|---|---|---|\n"
        decided = head + "| Pin the fixture clock | gotcha | not-promoted | work item | Evidence: verified |\n"
        block = "~~~log\nok\n~~~\n\n"
        # The candidates close the file, so a block that is read as never closed hides nothing but them.
        moved = text.replace(section, "") + "\n## Experience Candidates\n\n"
        # A candidate that is still pending after a closed block keeps the record out of the archive.
        for ending in ("\n", "\r\n"):
            path.write_bytes((moved + decided + "\n" + block + head
                              + "| Budget the retries | rule | pending |  | Evidence: collect traces |\n").replace("\n", ending).encode())
            before = path.read_bytes()
            self.assertIn("finish the Learning Check", self.archive(path, expected=1).stderr)
            self.assertEqual(path.read_bytes(), before)
        # A block ahead of a decided table does not hide the table, and the snapshot is checked by the same reading.
        original = (moved + block + decided).replace("\n", "\r\n").encode()
        path.write_bytes(original)
        self.archive(path)
        self.assertEqual(self.snapshot(path).read_bytes(), original)
        self.assertEqual(self.check(full=True)[0], 0, self.check(full=True)[1])

    def test_a_pending_row_that_already_holds_evidence_is_never_overwritten(self):
        path = self.make_work(close=False)
        text = path.read_text()
        placeholder = next(line for line in text.splitlines() if line.endswith("| pending |  |  |"))
        self.assertEqual((text.count(placeholder + "\n"), text.count("## Context Checkpoint\n")), (1, 1))
        # Either cell alone marks a row as started, and so do both.
        for destination, evidence in (("docs/rollback.md", ""), ("", "Save the trace before rollback"),
                                      ("docs/rollback.md", "Save the trace before rollback")):
            with self.subTest(destination=destination, evidence=evidence):
                started = f"|  | runbook | pending | {destination} | {evidence} |"
                later = ("## Experience Candidates — 2026-09-06\n\n"
                         "| Candidate | Reuse shape | Decision | Destination | Evidence |\n|---|---|---|---|---|\n"
                         + started + "\n\n")
                path.write_text(text.replace(placeholder + "\n", "").replace(
                    "## Context Checkpoint\n", later + "## Context Checkpoint\n"))
                before = path.read_bytes()
                result = self.call("workflow_task.py", "learn-none", path.stem,
                                   "--reason", "No additional reusable lesson", expected=1)
                self.assertIn("after candidates exist", result.stderr)
                self.assertEqual(path.read_bytes(), before)
                self.call("workflow_task.py", "learn-add", path.stem, "--candidate", "Budget the retries",
                          "--shape", "fact", "--evidence", "reviewed")
                self.assertIn(started + "\n| Budget the retries | fact | pending |  | Evidence: reviewed |\n",
                              path.read_text())

    def test_doctor_reports_closed_work_that_records_no_learning_check_outcome(self):
        path = self.make_work()
        text = path.read_text()
        decided = next(line for line in text.splitlines() if line.startswith("| No reusable lesson |"))
        self.assertEqual(text.count(decided + "\n"), 1)
        # An empty row beside a decided one is formatting, not a finding.
        path.write_text(text.replace(decided, decided + "\n|  |  |  |  |  |"))
        self.assertEqual(self.check(full=True)[0], 0, self.check(full=True)[1])
        missing = (f"ERROR: {path.relative_to(self.root)}: closed work has no experience candidate row; "
                   "record each lesson or an explicit not-promoted result")
        # Work closed by hand with nothing recorded: an empty row only, then a bare header.
        for table in ("|  |  |  |  |  |\n", ""):
            with self.subTest(table=table):
                path.write_text(text.replace(decided + "\n", table))
                code, output = self.check(full=True)
                self.assertEqual(code, 1)
                self.assertEqual([line for line in output.splitlines() if line.startswith(("ERROR", "WARN"))], [missing])

    def test_learning_commands_keep_the_columns_a_record_adds_to_its_table(self):
        path = self.make_work(close=False)
        text = path.read_text()
        header = next(line for line in text.splitlines() if line.startswith("| Candidate |"))
        placeholder = next(line for line in text.splitlines() if line.endswith("| pending |  |  |"))
        table = header + "\n|---|---|---|---|---|\n" + placeholder + "\n"
        self.assertEqual(text.count(table), 1)
        path.write_text(text.replace(
            table, header + " Record | Reviewer |\n|---|---|---|---|---|---|---|\n"
            + placeholder + " first run \\| kept | first reviewer |\n"
            "| Pin the fixture clock | gotcha | pending |  | Evidence: second review | second run | second reviewer |\n"))
        self.call("workflow_task.py", "learn-add", path.stem, "--candidate", "Record the clock source",
                  "--shape", "fact", "--evidence", "third review")
        self.assertIn("| Record the clock source | fact | pending |  | Evidence: third review "
                      "| first run \\| kept | first reviewer |\n", path.read_text())
        self.call("workflow_task.py", "learn-decide", path.stem, "--candidate", "Pin the fixture clock",
                  "--decision", "not-promoted", "--reason", "Covered by the fixture note")
        self.assertIn("| Pin the fixture clock | gotcha | not-promoted | work item "
                      "| Evidence: second review; Outcome: Covered by the fixture note | second run | second reviewer |\n",
                      path.read_text())
        self.assertEqual(self.check()[0], 0, self.check()[1])

    def test_separator_and_empty_rows_are_not_candidates_for_checks_or_commands(self):
        path = self.make_work(close=False)
        text = path.read_text()
        placeholder = next(line for line in text.splitlines() if line.endswith("| pending |  |  |"))
        table = "|---|---|---|---|---|\n" + placeholder + "\n"
        self.assertEqual(text.count(table), 1)
        path.write_text(text.replace(
            table, "| :--- | ---- | :---: | --- | ---: |\n" + placeholder + "\n|  |  |  |  |  |\n"))
        self.assertEqual(self.check()[0], 0, self.check()[1])
        self.call("workflow_task.py", "learn-none", path.stem, "--reason", "No additional reusable lesson")
        reported = json.loads(self.call(
            "workflow_task.py", "learn-status", path.stem, "--require-complete", "--json").stdout)
        self.assertEqual([row["candidate"] for row in reported["candidates"]], ["No reusable lesson"])
        self.close(path)
        self.assertEqual(self.check(full=True)[0], 0, self.check(full=True)[1])


if __name__ == "__main__":
    unittest.main()
