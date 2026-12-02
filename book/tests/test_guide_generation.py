import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from guide_generation import baseline, build_walkthrough, digest, relevant_documentation


class GuideGenerationTests(unittest.TestCase):
    def test_prefers_purpose_to_usage_flags(self):
        docs = [
            {"section": "Release Notes", "text": "A previous release"},
            {"section": "Usage", "text": "`--verbose` emits more output"},
            {"section": "Overview", "text": "Sorts the selected work items"},
        ]
        self.assertEqual(relevant_documentation(docs), docs[-1:])
        self.assertIsNone(baseline({"name": "No text"}, {}))

    def test_walkthrough_requires_pinned_anchor_and_highlights(self):
        evidence = {"link": {"line": 2, "endLine": 4}}
        step = {"title": "Read value", "explanation": "Read the current value.", "state": [],
                "sourceEvidenceId": "link", "focusLines": [3]}
        case = {"label": "Read", "provenance": "illustrative", "evidenceIds": ["link"], "input": [],
                "steps": [step], "outcome": "Read succeeds", "choices": []}
        lesson = {"title": "Read", "introduction": "Follow the check", "cases": [case]}
        self.assertEqual(build_walkthrough(lesson, evidence)["cases"][0]["steps"][0]["focusLines"], [3])
        step["focusLines"] = [1]
        with self.assertRaisesRegex(ValueError, "outside the pinned excerpt"):
            build_walkthrough(lesson, evidence)
        step["sourceEvidenceId"] = "unknown"
        with self.assertRaisesRegex(ValueError, "outside its source packet"):
            build_walkthrough(lesson, evidence)
        case["provenance"] = "observed"
        with self.assertRaisesRegex(ValueError, "cannot claim observed"):
            build_walkthrough(lesson, evidence)

    def test_revision_and_source_identity_affect_replay(self):
        base = {"snapshotSha256": "first", "excerpts": ["original"]}
        self.assertNotEqual(digest(base), digest(dict(base, snapshotSha256="second")))
        self.assertNotEqual(digest(base), digest(dict(base, operatorReview="revisit the main operation")))
        self.assertEqual(digest(base), digest(dict(reversed(list(base.items())))))
