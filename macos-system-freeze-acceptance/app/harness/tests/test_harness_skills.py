from io import BytesIO, StringIO
import json
import os
from dataclasses import replace
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from evidence_harness.core.contracts import HarnessError
from evidence_harness.service import VERIFY_PATH
from evidence_harness.runtime.skill_runner import forward_events
from evidence_harness.runtime.skill_runtime import Skill, preload_skills, read_skill
import test_service as fixtures
from test_unified import FakeMCP, PUBLIC_LEGAL


ROOT = Path(__file__).resolve().parents[1]
SKILLS = ROOT / "evidence_harness" / "skills"


def read_json(path):
    return json.loads(path.read_text(encoding="utf8"))


def without_run_ids(value):
    if isinstance(value, list):
        return [without_run_ids(row) for row in value]
    if isinstance(value, dict):
        return {key: without_run_ids(item) for key, item in value.items() if key != "run_id"}
    return value


class HarnessSkillTests(unittest.TestCase):
    selected_skill = None

    def test_builtin_packages_load_standard_files_and_trusted_handlers(self):
        skills = preload_skills()
        self.assertEqual([skill.skill_id for skill in skills], [f"S{i}" for i in range(1, 9)])
        for skill in skills:
            with self.subTest(skill=skill.name):
                directory = SKILLS / skill.name
                self.assertTrue(skill.description)
                self.assertIn("POST /v2/verify", skill.instructions)
                for path in ("scripts/actions.py", "scripts/run.py", "references/verification.md",
                             "assets/request.json", "evals/cases.json"):
                    self.assertTrue((directory / path).is_file(), path)
                    self.assertIn(path, skill.instructions)
                self.assertFalse((directory / "skill.toml").exists())
                self.assertTrue(all(handler.__module__.startswith(f"evidence_harness.skills.{skill.name}.scripts.")
                                    for handler in skill.handlers.values()))

    def test_missing_package_and_unapproved_action_are_rejected(self):
        name = "harness-recalculate-amount"
        installed = SKILLS / name
        with TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaisesRegex(HarnessError, "INVALID_BUILTIN_SKILL"):
                read_skill(name, root)
            (root / "SKILL.md").write_bytes((installed / "SKILL.md").read_bytes())
            (root / "scripts").mkdir()
            (root / "scripts" / "actions.py").write_text("raise AssertionError('unexpected script execution')\n",
                                                       encoding="utf8")
            with self.assertRaisesRegex(HarnessError, "INVALID_BUILTIN_SKILL"):
                read_skill(name, root)
        registered = next(skill for skill in preload_skills() if skill.name == name)
        actions = dict(registered.handlers) | {"loan": open}
        with patch("evidence_harness.runtime.skill_runtime.read_actions", return_value=actions):
            with self.assertRaisesRegex(HarnessError, "INVALID_BUILTIN_SKILL"):
                read_skill(name, installed)

    def test_each_skill_runs_through_verify(self):
        original = Skill.handler
        http_call = fixtures.call
        packages = [skill for skill in preload_skills() if self.selected_skill in {None, skill.name}]
        self.assertTrue(packages)
        for skill in packages:
            with self.subTest(skill=skill.name):
                directory = SKILLS / skill.name
                evaluation = read_json(directory / "evals/cases.json")
                expected_asset = read_json(directory / evaluation["sample_asset"])
                self.assertEqual(evaluation["skill_id"], skill.skill_id)
                self.assertIn(evaluation["sample_test"], evaluation["tests"])
                calls, sample, sample_results = [], [], []

                def traced(skill, action):
                    handler = original(skill, action)

                    def run(*args, **kwargs):
                        calls.append((skill.skill_id, action))
                        return handler(*args, **kwargs)

                    return run

                def capture(port, method, path, **options):
                    result = http_call(port, method, path, **options)
                    if method == "POST" and path == VERIFY_PATH and options.get("payload") is not None:
                        sample.append(options["payload"])
                        sample_results.append(without_run_ids(result[1]))
                    return result

                with patch.object(Skill, "handler", traced):
                    for case in evaluation["tests"]:
                        scenario = unittest.defaultTestLoader.loadTestsFromName(case)
                        if case == evaluation["sample_test"]:
                            with patch.object(fixtures, "call", capture):
                                scenario.debug()
                                first = list(sample_results)
                                unittest.defaultTestLoader.loadTestsFromName(case).debug()
                                self.assertEqual(first, sample_results[len(first):], "identical fixture input must yield identical skill result")
                        else:
                            scenario.debug()
                self.assertTrue(sample)
                self.assertEqual(sample[0], expected_asset)
                self.assertTrue(set(evaluation["assert_actions"]) <= {action for owner, action in calls
                                                                     if owner == skill.skill_id}, calls)
                if self.selected_skill:
                    print(f"{skill.skill_id} {skill.name}: {len(evaluation['tests'])} scenarios", flush=True)

    def test_stream_runner_distinguishes_error_and_missing_terminal(self):
        for data, expected, code in (
            (b"event: error\ndata: {}\n\n", 1, "VERIFY_STREAM_ERROR"),
            (b"event: result\ndata: {}", 2, "VERIFY_STREAM_INCOMPLETE"),
        ):
            with self.subTest(exit_code=expected):
                out, err = BytesIO(), StringIO()
                with patch("sys.stdout", SimpleNamespace(buffer=out)), patch("sys.stderr", err):
                    self.assertEqual(forward_events(BytesIO(data)), expected)
                self.assertEqual(out.getvalue(), data)
                self.assertEqual(err.getvalue().strip(), code)

    def test_standalone_script_preserves_http_json_sse_and_authentication(self):
        skill = SKILLS / "harness-verify-statute-citation"
        fixture = fixtures.ServiceTests()
        fixture.setUp()
        body = fixture.payload | {"fragment": "依据《测试条例》第十二条。"}
        authority = replace(fixture.authority, text=body["fragment"])
        settings = replace(fixture.settings, allow_model_transfer=False)
        verifier = fixtures.Verification(settings, fixtures.Model(), fixtures.Retrieval())
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "config.toml").write_text(
                '[service]\napi_key_env = "HARNESS_SKILL_TEST_TOKEN"\n', encoding="utf8")
            request = root / "request.json"
            request.write_text(json.dumps(body, ensure_ascii=False), encoding="utf8")
            with fixtures.listen(verifier, authority, fixture.token, review_profile=PUBLIC_LEGAL,
                                 legal_sources=FakeMCP()) as port:
                status, baseline = fixtures.call(port, "POST", VERIFY_PATH, payload=body, token=fixture.token)
                self.assertEqual(status, 200)
                command = [sys.executable, "-B", str(skill / "scripts/run.py"), str(request),
                           "--config", str(root / "config.toml"), "--url", f"http://127.0.0.1:{port}{VERIFY_PATH}"]

                def invoke(token, *extra):
                    return subprocess.run(command + list(extra), cwd=root, capture_output=True, timeout=12,
                                          env=os.environ | {"HARNESS_SKILL_TEST_TOKEN": token}, check=False)

                plain = invoke(fixture.token)
                self.assertEqual(plain.returncode, 0, plain.stderr)
                self.assertEqual(without_run_ids(json.loads(plain.stdout)), without_run_ids(baseline))
                stream = invoke(fixture.token, "--stream")
                self.assertEqual(stream.returncode, 0, stream.stderr)
                frames = stream.stdout.decode("utf8").strip().split("\n\n")
                self.assertTrue(frames[0].startswith("event: progress"))
                final, = (json.loads(frame.split("\n", 1)[1].removeprefix("data: ")) for frame in frames
                          if frame.startswith("event: result\n"))
                self.assertEqual(without_run_ids(final["result"]), without_run_ids(baseline))
                denied = invoke("wrong-token")
                self.assertEqual((denied.returncode, json.loads(denied.stdout)), (1, {"error": "UNAUTHORIZED"}))
