"""Check repeated terminal review repairs through the durable book writer."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_live_book import Evidence, FIRST, Model, SECOND, change_paragraph, chapter, cold_read, example
import live_book


FIRST_ID = FIRST["id"]
TARGET_ID = SECOND["id"]
EDITOR_NOTE = "Explain where the greeting comes from."
READER_NOTE = "Show how the caller gets the returned value."
CLEAN_OPENING = {"issues": [], "introduction": []}


class ReviewModel(Model):
    def __init__(self, editorial_findings, *, reader_findings=None):
        super().__init__([], judge_findings={TARGET_ID: list(reader_findings or [])})
        self.editorial_findings = iter(editorial_findings)
        self.patches = []
        self.rechecks = []

    def complete(self, system, user, max_tokens):
        payload = json.loads(user.split("context follow.\n", 1)[1])
        if "chapter" in payload and "findings" in payload:
            self.patches.append(payload)
            return json.dumps(change_paragraph(
                f"The caller receives the fixed greeting. Explanation revision {len(self.patches)}."
            ))
        if "chapter" in payload and "earlierIssues" in payload:
            self.rechecks.append(payload)
            return json.dumps({"issues": next(self.editorial_findings)})
        return super().complete(system, user, max_tokens)


class ReviewRepairTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        evidence = patch("live_book.RepositoryEvidence", return_value=Evidence())
        evidence.start()
        self.addCleanup(evidence.stop)

    def legacy_checkpoint(self, *, prior_repair=False):
        clean_review = {
            "opening": CLEAN_OPENING,
            "chapters": [{"id": FIRST_ID, "issues": []}, {"id": TARGET_ID, "issues": []}],
        }
        baseline = live_book.Run(
            self.root, self.root,
            Model([example(), chapter("First chapter"), cold_read(), chapter("Second chapter"), clean_review]),
            30,
        )
        self.assertEqual(baseline.execute(), 0)
        baseline.book["algorithm"] = "live-book-v12"
        baseline.book["editorialReview"]["remainingIssues"] = [{"chapterId": TARGET_ID, "count": 1}]
        baseline.book["chapters"][1]["readerReview"] = {"status": "needs_review", "issues": [READER_NOTE]}
        lesson = baseline.state["lessonChecks"][TARGET_ID]
        lesson["issues"] = [READER_NOTE]
        lesson["judgment"]["issues"] = [READER_NOTE]
        baseline.state["finalReview"] = {"opening": CLEAN_OPENING, "chapters": {TARGET_ID: [EDITOR_NOTE]}}
        if prior_repair:
            baseline.state["finalFixes"] = [TARGET_ID]
        baseline.state.pop("reviewRepair", None)
        baseline.checkpoint_path.write_text(json.dumps(baseline.state))
        baseline.public_path.write_text(json.dumps(baseline.book))
        return baseline.book

    def run_repair(self, provider, *, max_calls=60):
        run = live_book.Run(self.root, self.root, provider, max_calls, repair_existing=True)
        result = run.execute()
        public = json.loads(run.public_path.read_bytes())
        self.assertEqual(public, run.book)
        return result, public

    def assert_keeps_identity(self, before, after):
        for key in ("runId", "sourceCommit", "snapshotSha256", "cover"):
            self.assertEqual(after[key], before[key], key)
        self.assertEqual([value["id"] for value in after["chapters"]], [FIRST_ID, TARGET_ID])
        self.assertEqual(after["chapters"][0], before["chapters"][0])
        self.assertGreater(after["revision"], before["revision"])

    def test_repeats_targeted_repairs_until_both_reviewers_clear_the_chapter(self):
        before = self.legacy_checkpoint()
        outstanding_reader = "Show how a second call gets the same result."
        model = ReviewModel([[EDITOR_NOTE], []], reader_findings=[[outstanding_reader], []])

        result, after = self.run_repair(model)

        self.assertEqual(result, 0)
        self.assert_keeps_identity(before, after)
        self.assertEqual(after["status"], "complete")
        self.assertEqual(after["editorialReview"]["remainingIssues"], [])
        self.assertEqual(after["chapters"][1]["readerReview"], {"status": "checked", "issues": []})
        self.assertEqual(after["chapters"][1]["revision"], before["chapters"][1]["revision"] + 2)
        self.assertEqual([payload["chapter"]["id"] for payload in model.patches], [TARGET_ID, TARGET_ID])
        self.assertEqual([payload["chapter"]["id"] for payload in model.rechecks], [TARGET_ID, TARGET_ID])
        self.assertTrue({EDITOR_NOTE, READER_NOTE} <= set(model.patches[0]["findings"]))
        self.assertTrue({EDITOR_NOTE, outstanding_reader} <= set(model.patches[1]["findings"]))
        self.assertTrue(all("source-1-2" in payload["citedSources"] for payload in model.rechecks))

    def test_keeps_unresolved_editorial_findings_at_thirty_pass_limit(self):
        before = self.legacy_checkpoint(prior_repair=True)
        self.assertEqual(live_book.MAX_CHAPTER_REPAIR_PASSES, 30)
        model = ReviewModel([[EDITOR_NOTE]] * 29)

        result, after = self.run_repair(model, max_calls=120)
        if result == 75:
            self.assertEqual(after.get("resumeReason"), "work_slice")
            result, after = self.run_repair(model, max_calls=120)

        self.assertEqual(result, 0)
        self.assert_keeps_identity(before, after)
        self.assertEqual(after["status"], "complete")
        self.assertEqual(after["editorialReview"]["remainingIssues"], [{"chapterId": TARGET_ID, "count": 1}])
        self.assertEqual(after["chapters"][1]["status"], "available")
        self.assertEqual(after["editorialReview"]["repairPassesByChapter"], {TARGET_ID: 30})
        self.assertEqual(len(model.patches), 29)
        self.assertEqual(len(model.rechecks), 29)

    def test_work_slice_keeps_findings_and_resumes_without_repeating_saved_patch(self):
        before = self.legacy_checkpoint()
        first_model = ReviewModel([])

        result, paused = self.run_repair(first_model, max_calls=1)

        self.assertEqual(result, 75)
        self.assert_keeps_identity(before, paused)
        self.assertEqual(paused["status"], "paused")
        self.assertEqual(paused.get("resumeReason"), "work_slice")
        self.assertEqual(paused["editorialReview"]["remainingIssues"], [{"chapterId": TARGET_ID, "count": 1}])
        self.assertEqual(paused["chapters"][1]["revision"], before["chapters"][1]["revision"] + 1)
        self.assertEqual(len(first_model.patches), 1)
        self.assertEqual(first_model.rechecks, [])

        resumed_model = ReviewModel([[]])
        result, ready = self.run_repair(resumed_model)

        self.assertEqual(result, 0)
        self.assert_keeps_identity(before, ready)
        self.assertEqual(resumed_model.patches, [])
        self.assertEqual(len(resumed_model.rechecks), 1)
        self.assertEqual(ready["status"], "complete")
        self.assertEqual(ready["editorialReview"]["remainingIssues"], [])
        self.assertEqual(ready["chapters"][1]["readerReview"], {"status": "checked", "issues": []})
        self.assertEqual(ready["chapters"][1]["revision"], paused["chapters"][1]["revision"])

    def test_source_judge_can_locate_a_passage_without_rewriting_correct_prose(self):
        before = self.legacy_checkpoint()
        key = before["sourceRepository"].encode().hex()
        checkpoint = self.root / key / "checkpoint.json"
        state = json.loads(checkpoint.read_bytes())
        state["finalReview"]["chapters"] = {TARGET_ID: []}
        state["lessonChecks"].pop(TARGET_ID)
        checkpoint.write_text(json.dumps(state))

        class CitationModel(ReviewModel):
            def complete(self, system, user, max_tokens):
                payload = json.loads(user.split("context follow.\n", 1)[1])
                if user.startswith("You are a new reader who can code a little. Answer the exercise"):
                    return json.dumps({"answer": "The second call still returns hello.", "passageId": None, "issues": []})
                if user.startswith("Check whether the chapter genuinely teaches"):
                    passage_id = next(key for key, text in payload["passages"].items() if text == "It returns hello.")
                    return json.dumps({"issues": [], "exerciseIssue": None, "supportingPassageId": passage_id})
                return super().complete(system, user, max_tokens)

        model = CitationModel([])
        result, after = self.run_repair(model)
        self.assertEqual(result, 0)
        self.assertEqual(after["chapters"][1]["readerReview"], {"status": "checked", "issues": []})
        self.assertEqual(after["chapters"][1]["revision"], before["chapters"][1]["revision"])
        self.assertEqual(model.patches, [])

    def test_focused_repair_can_correct_the_visible_chapter_question(self):
        before = self.legacy_checkpoint()
        question = "Why does greet() always return hello?"

        class QuestionModel(ReviewModel):
            def complete(self, system, user, max_tokens):
                payload = json.loads(user.split("context follow.\n", 1)[1])
                if "chapter" in payload and "findings" in payload:
                    return json.dumps({"chapterQuestion": question})
                return super().complete(system, user, max_tokens)

        result, after = self.run_repair(QuestionModel([[]]))
        self.assertEqual(result, 0)
        self.assertEqual(after["chapters"][1]["question"], question)
        self.assertEqual(after["chapters"][1]["sections"], before["chapters"][1]["sections"])


if __name__ == "__main__":
    unittest.main()
