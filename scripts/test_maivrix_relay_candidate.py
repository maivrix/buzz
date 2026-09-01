#!/usr/bin/env python3
"""Offline contract tests for the Maivrix relay candidate builder."""

from __future__ import annotations

import copy
import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path


SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
WORKFLOW_PATH = REPO_ROOT / ".github/workflows/maivrix-relay-candidate.yml"
MODULE_PATH = SCRIPT_DIR / "maivrix_relay_candidate.py"

SPEC = importlib.util.spec_from_file_location("maivrix_relay_candidate", MODULE_PATH)
if SPEC is None or SPEC.loader is None:  # pragma: no cover - import setup guard.
    raise RuntimeError(f"could not load {MODULE_PATH}")
CANDIDATE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CANDIDATE)


class WorkflowContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.workflow = WORKFLOW_PATH.read_text(encoding="utf-8")

    def assert_invalid(self, mutated: str, expected_fragment: str) -> None:
        errors = CANDIDATE.workflow_contract_errors(mutated)
        self.assertTrue(
            any(expected_fragment in error for error in errors),
            f"expected an error containing {expected_fragment!r}; got {errors!r}",
        )

    def test_repository_workflow_satisfies_contract(self) -> None:
        self.assertEqual(CANDIDATE.workflow_contract_errors(self.workflow), [])

    def test_mutable_tag_is_rejected(self) -> None:
        mutated = self.workflow.replace(
            'image_tag="candidate-run-${GITHUB_RUN_ID}-attempt-${GITHUB_RUN_ATTEMPT}-sha-${source_sha}"',
            'image_tag="latest"',
            1,
        )
        self.assert_invalid(mutated, "mutable image tag")

    def test_unpinned_action_is_rejected(self) -> None:
        mutated = self.workflow.replace(
            "actions/checkout@df4cb1c069e1874edd31b4311f1884172cec0e10",
            "actions/checkout@v6",
            1,
        )
        self.assert_invalid(mutated, "not pinned to a full commit SHA")

    def test_wrong_repository_is_rejected(self) -> None:
        mutated = self.workflow.replace(
            '$REPOSITORY" != "maivrix/buzz"', '$REPOSITORY" != "block/buzz"', 1
        )
        self.assert_invalid(mutated, "maivrix/buzz")

    def test_missing_provenance_action_is_rejected(self) -> None:
        mutated = self.workflow.replace(
            "uses: actions/attest-build-provenance@0f67c3f4856b2e3261c31976d6725780e5e4c373",
            "run: echo provenance-removed",
            1,
        )
        self.assert_invalid(mutated, "actions/attest-build-provenance")

    def test_missing_build_arguments_are_rejected(self) -> None:
        required_arguments = (
            "BUZZ_SOURCE_SHA=${{ needs.gate.outputs.source_sha }}",
            "BUZZ_BUILD_ID=github-actions:${{ github.run_id }}:${{ github.run_attempt }}",
            "BUZZ_BUILD_URL=https://github.com/${{ github.repository }}/actions/runs/${{ github.run_id }}/attempts/${{ github.run_attempt }}",
        )
        for argument in required_arguments:
            with self.subTest(argument=argument):
                self.assert_invalid(self.workflow.replace(argument, "", 1), argument)

    def test_wrong_upstream_desktop_source_is_rejected(self) -> None:
        mutated = self.workflow.replace(
            "UPSTREAM_DESKTOP_SHA: 95154bee4034ca7a40b33095c2ddbde8c9aa1614",
            "UPSTREAM_DESKTOP_SHA: 0000000000000000000000000000000000000000",
            1,
        )
        self.assert_invalid(mutated, "UPSTREAM_DESKTOP_SHA")

    def test_production_secret_is_rejected(self) -> None:
        mutated = (
            self.workflow
            + "\n      - name: forbidden\n"
            + "        run: echo '${{ secrets.HETZNER_API_TOKEN }}'\n"
        )
        self.assert_invalid(mutated, "may not read repository or environment secrets")

    def test_deployment_trigger_is_rejected(self) -> None:
        mutated = self.workflow.replace(
            "  workflow_dispatch:\n", "  workflow_dispatch:\n  push:\n    branches: [main]\n", 1
        )
        self.assert_invalid(mutated, "trigger must contain only workflow_dispatch")


class CandidateManifestTests(unittest.TestCase):
    def _git(self, root: Path, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(root), *args],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        ).stdout.strip()

    def _fixture(self, root: Path) -> tuple[str, dict]:
        (root / ".github/workflows").mkdir(parents=True)
        (root / "migrations").mkdir()
        (root / ".github/workflows/maivrix-relay-candidate.yml").write_text(
            "name: fixture\n", encoding="utf-8"
        )
        (root / "Cargo.lock").write_text("cargo\n", encoding="utf-8")
        (root / "pnpm-lock.yaml").write_text("pnpm\n", encoding="utf-8")
        (root / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
        (root / "migrations/0002_second.sql").write_text("select 2;\n", encoding="utf-8")
        (root / "migrations/0001_first.sql").write_text("select 1;\n", encoding="utf-8")

        self._git(root, "init", "-q")
        self._git(root, "config", "user.name", "Candidate Test")
        self._git(root, "config", "user.email", "candidate@example.invalid")
        self._git(root, "add", ".")
        self._git(root, "commit", "-q", "-m", "fixture")
        source_sha = self._git(root, "rev-parse", "HEAD")
        run_id = 73
        run_attempt = 2
        candidate = CANDIDATE.create_candidate(
            repo_root=root,
            repository="maivrix/buzz",
            source_sha=source_sha,
            workflow_sha=source_sha,
            workflow_ref=(
                "maivrix/buzz/.github/workflows/maivrix-relay-candidate.yml"
                "@refs/heads/main"
            ),
            image_repository="ghcr.io/maivrix/buzz-relay-staging",
            image_tag=(
                f"candidate-run-{run_id}-attempt-{run_attempt}-sha-{source_sha}"
            ),
            image_digest=f"sha256:{'a' * 64}",
            run_id=run_id,
            run_attempt=run_attempt,
            run_url=(
                "https://github.com/maivrix/buzz/actions/runs/73/attempts/2"
            ),
            compatibility_status="passed",
            compatibility_source_sha=(
                "95154bee4034ca7a40b33095c2ddbde8c9aa1614"
            ),
        )
        return source_sha, candidate

    def test_manifest_binds_sorted_migrations_and_source_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source_sha, candidate = self._fixture(root)

            self.assertEqual(candidate["source"]["sha"], source_sha)
            self.assertEqual(
                [entry["filename"] for entry in candidate["build"]["migrations"]],
                ["0001_first.sql", "0002_second.sql"],
            )
            self.assertEqual(
                [entry["path"] for entry in candidate["build"]["migrations"]],
                ["migrations/0001_first.sql", "migrations/0002_second.sql"],
            )
            self.assertEqual(
                [entry["path"] for entry in candidate["build"]["inputs"]],
                ["Cargo.lock", "pnpm-lock.yaml", "Dockerfile"],
            )
            self.assertFalse(candidate["assurance"]["byte_for_byte_reproducible"])
            self.assertEqual(candidate["compatibility"]["status"], "passed")
            self.assertEqual(
                candidate["compatibility"]["source_sha"],
                "95154bee4034ca7a40b33095c2ddbde8c9aa1614",
            )
            CANDIDATE.validate_candidate(candidate, root)

    def test_changed_migration_invalidates_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _, candidate = self._fixture(root)
            (root / "migrations/0001_first.sql").write_text(
                "select 'changed';\n", encoding="utf-8"
            )

            with self.assertRaisesRegex(
                CANDIDATE.ContractError, "tracked source files changed"
            ):
                CANDIDATE.validate_candidate(candidate, root)

    def test_tampered_digest_binding_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _, candidate = self._fixture(root)
            tampered = copy.deepcopy(candidate)
            tampered["attestation"]["subject_digest"] = f"sha256:{'b' * 64}"

            with self.assertRaisesRegex(
                CANDIDATE.ContractError, "do not match the checked-out source tree"
            ):
                CANDIDATE.validate_candidate(tampered, root)

    def test_serialized_manifest_is_stable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _, candidate = self._fixture(root)
            first = json.dumps(candidate, indent=2, sort_keys=True) + "\n"
            second = json.dumps(candidate, indent=2, sort_keys=True) + "\n"
            self.assertEqual(first, second)


if __name__ == "__main__":
    unittest.main(verbosity=2)
