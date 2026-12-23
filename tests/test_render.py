"""Offline: every spec renders to Python that holds the spec's values, and unknown spec keys are errors."""

import ast
import copy
import unittest

from loopgen import render
from loopgen.__main__ import grade, load_specs

LOOP = load_specs()


def constants(src: str) -> dict:
    return {
        n.targets[0].id: n.value.value
        for n in ast.parse(src).body
        if isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant)
    }


class LeafTest(unittest.TestCase):
    def test_instruction_is_the_spec_text(self):
        for name, spec in LOOP["leaves"].items():
            got = constants(render.leaf_agent(spec))
            self.assertEqual(got["INSTRUCTION"], spec["instruction"], name)
            self.assertEqual(got["MODEL"], spec["model"], name)

    def test_nothing_from_google_is_generated(self):
        for name, spec in LOOP["leaves"].items():
            src = render.leaf_agent(spec)
            self.assertIn('MODEL = "us.amazon.nova-2-lite-v1:0"', src, name)
            self.assertNotIn("gemini", src.lower(), name)

    def test_quotes_and_backslashes_survive(self):
        text = 'Say """hi""" and \\n and end with a quote"\n'
        self.assertEqual(constants(render.leaf_agent({**LOOP["leaves"]["researcher"], "instruction": text}))["INSTRUCTION"], text)

    def test_tools_and_schema(self):
        self.assertIn("Bedrock(MODEL, builtin_tools=[nova_grounding])", render.leaf_agent(LOOP["leaves"]["researcher"]))
        judge = render.leaf_agent(LOOP["leaves"]["judge"])
        self.assertIn('status: Literal["pass", "fail"]', judge)
        self.assertIn("structured_output_model=JudgeFeedback", judge)

    def test_unsupported_spec_is_an_error(self):
        spec = LOOP["leaves"]["researcher"]
        for bad in ({"tools": ["bigquery"]}, {"temperature": 0}, {"output_schema": LOOP["leaves"]["judge"]["output_schema"]}):
            with self.assertRaises(render.SpecError):
                render.leaf_agent({**spec, **bad})


class OrchestratorTest(unittest.TestCase):
    def rendered(self, change):
        orch = copy.deepcopy(LOOP["orchestrator"])
        change(orch["pipeline"]["steps"])
        return render.orchestrator_agent(orch, LOOP["leaves"], LOOP["local_ports"])

    def test_plain_pipeline(self):
        src = self.rendered(lambda steps: steps.pop(0))
        ast.parse(src)
        self.assertNotIn("Loop", src)

    def test_unsupported_pipelines_are_errors(self):
        def unknown(steps):
            steps[1]["agent"] = "nobody"

        def twice(steps):
            steps.append({"agent": "researcher"})

        def nested(steps):
            steps[0]["loop"]["steps"].append({"loop": {}})

        def no_state(steps):
            steps[0]["loop"]["exit_when"]["state"] = "elsewhere"

        for change in (unknown, twice, nested, no_state):
            with self.assertRaises(render.SpecError, msg=change.__name__):
                self.rendered(change)


class MetricTest(unittest.TestCase):
    def test_judge_metric_reads_the_label(self):
        spec = LOOP["leaves"]["judge"]
        case = {"conversation": [{"user_content": {}, "final_response": {"parts": [{"text": '{"status": "fail"}'}]}}]}
        for status, passed in (("fail", True), ("pass", False)):
            got = grade(spec, case, {"text": f'{{"status":"{status}","feedback":""}}', "searches": []})
            self.assertEqual(got["judge_verdict_match"]["passed"], passed)

    def test_searched(self):
        case = {"conversation": [{"user_content": {}}]}
        for searches in ([], ["tokyo population"]):
            got = grade(LOOP["leaves"]["researcher"], case, {"text": "x", "searches": searches})
            self.assertEqual(got["searched"]["passed"], bool(searches))


if __name__ == "__main__":
    unittest.main()
