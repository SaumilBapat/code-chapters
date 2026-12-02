"""Exercise the editorial decisions that source and chapter checks cannot answer."""

from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_live_book import Model, chapter, change_paragraph
from test_map_workflow import TwoPartEvidence, architecture, map_approval, outline
from live_book import ALGORITHM, Run, signed_edition, whole_guide_candidate
import live_editorial as editorial


OUTLINE_FINDING = "Explain why a caller can reuse a greeting. Running it is just an illustration."
GUIDE_FINDING = "Explain how the sender passes through the result without building a second greeting."
WHOLE_GUIDE_FINDING = "Make the relationship between the sender and builder the guide's main question."
REVISED_BODY = "The sender passes the fixed greeting from the builder directly back to the caller."
REVISED_OPENING = "Different callers can reuse one fixed greeting through the sender."


def approval():
    return {"decision": "approve", "findings": [], "checks": {
        "purpose": "Shows why two callers can use one greeting function.",
        "mechanism": "The sender passes through what the greeting function returns.",
        "designChoice": "Keeping message creation in one function gives callers one shared result.",
    }}


def revise(decision, issue, chapter_id=None):
    return {"decision": decision, "findings": [{"chapterId": chapter_id, "issue": issue}], "checks": {}}


class ExpositionResponseTests(unittest.TestCase):
    def test_outline_must_replan_when_the_wrong_lesson_was_chosen(self):
        finding = revise("replan", OUTLINE_FINDING)
        self.assertEqual(editorial.exposition_review(finding, {"hello"}, outline=True), finding)
        with self.assertRaises(editorial.Rejected):
            editorial.exposition_review(revise("revise", OUTLINE_FINDING, "hello"), {"hello"}, outline=True)

    def test_review_cannot_approve_without_every_check_or_request_an_unknown_chapter(self):
        result = approval()
        self.assertEqual(editorial.exposition_review(result, {"hello"}), result)
        for key in result["checks"]:
            missing = deepcopy(result)
            del missing["checks"][key]
            with self.subTest(check=key), self.assertRaises(editorial.Rejected):
                editorial.exposition_review(missing, {"hello"})
        with self.assertRaises(editorial.Rejected):
            editorial.exposition_review(revise("revise", GUIDE_FINDING, "missing"), {"hello"})

    def test_large_review_keeps_every_chapter_inside_the_model_request_budget(self):
        chapters = []
        for number in range(100):
            sections = [{"title": f"{section} " + "工程" * 65, "blocks": [
                {"type": "paragraph", "text": "说明" * 240} for _ in range(3)
            ]} for section in range(8)]
            chapters.append({"id": f"chapter-{number}", "title": "工程" * 55,
                             "question": "工程" * 130, "depth": "mechanism",
                             "summary": "工程" * 225, "recap": "工程" * 225,
                             "evidence": [], "sections": sections})
        book = {"title": "A larger system", "introduction": ["A whole-system introduction."], "chapters": chapters}
        candidate = whole_guide_candidate(book)
        self.assertLess(len(json.dumps(candidate, ensure_ascii=False).encode()), 600_000)
        self.assertEqual([row["id"] for row in candidate["chapters"]], [row["id"] for row in chapters])
        self.assertTrue(all(len(row["sections"]) == 8 for row in candidate["chapters"]))


class ExpositionModel:
    def __init__(self, *, guide_decision="approve"):
        self.calls = []
        self.guide_decision = guide_decision
        self.outline_drafts = 0
        self.outline_reviews = 0
        self.guide_reviews = 0

    def complete(self, system, user, max_tokens):
        instructions, raw = user.split("context follow.\n", 1)
        payload = json.loads(raw)

        if editorial.OUTLINE_REVIEW_FORMAT in instructions:
            self.calls.append(("outline review", payload))
            self.outline_reviews += 1
            result = revise("replan", OUTLINE_FINDING) if self.outline_reviews == 1 else approval()
        elif editorial.GUIDE_REVIEW_FORMAT in instructions:
            self.calls.append(("guide review", payload))
            self.guide_reviews += 1
            result = approval()
            if self.guide_reviews == 1 and self.guide_decision == "revise":
                result = revise("revise", GUIDE_FINDING, "implementation")
            if self.guide_reviews == 1 and self.guide_decision == "replan":
                result = revise("replan", WHOLE_GUIDE_FINDING)
            if self.guide_reviews == 1 and self.guide_decision == "revise opening":
                result = revise("revise", "Explain why callers share a greeting in the opening.")
        elif editorial.MAP_REVIEW_FORMAT in instructions:
            self.calls.append(("map review", payload))
            result = map_approval(architecture())
        elif editorial.MAP_FORMAT in instructions:
            self.calls.append(("map draft", payload))
            result = architecture()
        elif editorial.PLAN_FORMAT in instructions:
            self.calls.append(("outline draft", payload))
            self.outline_drafts += 1
            result = outline()
            if self.outline_drafts == 1:
                result["chapters"][0]["question"] = "What command runs the greeting example?"
            elif self.outline_drafts == 2:
                result["chapters"][0]["question"] = "Why can different callers share one greeting?"
            else:
                result["chapters"][0]["question"] = "How does the sender deliver the builder's greeting?"
        elif editorial.SIGNOFF_FORMAT in instructions:
            self.calls.append(("unit signoff", payload))
            candidate = payload["candidate"]
            passage = (candidate["introduction"][0] if "introduction" in candidate
                       else candidate["sections"][0]["blocks"][0]["text"])
            result = {"findings": [], "checks": [
                {"criterion": name, "passage": passage, "reason": "Explains the fixed greeting response.",
                 **({"evidenceId": "source-1-2"} if name in payload["criteriaNeedingSource"] else {})}
                for name in payload["requiredCriteria"]
            ]}
        elif editorial.PATCH_FORMAT in instructions:
            self.calls.append(("chapter revision", payload))
            result = change_paragraph(REVISED_BODY)
        elif editorial.OPENING_REVISION_FORMAT in instructions:
            self.calls.append(("opening revision", payload))
            result = {"title": payload["candidate"]["title"], "subtitle": "One result for different callers.",
                      "introduction": [REVISED_OPENING, "The greeting function owns the message itself."]}
        elif editorial.CHAPTER_FORMAT in instructions:
            self.calls.append(("chapter draft", payload))
            result = chapter("Both callers receive the same greeting from the program.")
        else:
            raise AssertionError(f"Unexpected author step: {instructions[:120]}")
        return json.dumps(result)


class ExpositionFlowTests(unittest.TestCase):
    def test_a_retry_keeps_the_bounded_candidate_and_recent_distinct_checks(self):
        responses = [
            {"fail": "Keep the overview short.", "text": "A long overview."},
            {"fail": "Use a short source window."},
            {"fail": "Keep the overview short."},
            {"fail": "Show a meaningful diagram.", "text": "示例" * 4000},
            {"fail": "Use a known source ID."},
            {"text": "A concise guide."},
        ]

        def validate(value):
            if "fail" in value:
                value["text"] = "Validation narrowed the source represented in this field."
                raise editorial.Rejected(value["fail"])
            return value

        for algorithm in (ALGORITHM, "live-book-v16"):
            with (self.subTest(algorithm=algorithm), tempfile.TemporaryDirectory() as temp,
                  patch("live_book.RepositoryEvidence", return_value=TwoPartEvidence())):
                root = Path(temp)
                model = Model(responses)
                run = Run(root, root, model, 10)
                run.folder.mkdir()
                run.load()
                run.book["algorithm"] = algorithm
                self.assertEqual(run.draft("Write the overview.", {}, [], "Overview", validate, 1000), responses[-1])
                self.assertEqual(model.requests[1]["correction"], responses[0]["fail"])
                if algorithm == ALGORITHM:
                    self.assertEqual(model.requests[1]["repairThisCandidate"], responses[0])
                    self.assertNotIn("repairThisCandidate", model.requests[4])
                    self.assertEqual(model.requests[4]["keepTheseChecksInMind"],
                                     [responses[index]["fail"] for index in (3, 2, 1)])
                    self.assertEqual(model.requests[5]["keepTheseChecksInMind"],
                                     [responses[index]["fail"] for index in (4, 3, 2)])
                else:
                    self.assertTrue(all("repairThisCandidate" not in payload and "keepTheseChecksInMind" not in payload
                                        for payload in model.requests))

    def test_a_source_valid_quick_start_is_returned_to_planning_before_chapter_writing(self):
        with tempfile.TemporaryDirectory() as temp, patch("live_book.RepositoryEvidence", return_value=TwoPartEvidence()):
            root = Path(temp)
            model = ExpositionModel()
            partial = Run(root, root, model, 4)
            self.assertEqual(partial.execute(), 75)
            self.assertEqual([label for label, _ in model.calls],
                             ["map draft", "map review", "outline draft", "outline review"])
            self.assertFalse(any(chapter.get("sections") for chapter in partial.book["chapters"]))
            self.assertFalse(signed_edition(partial.book, partial.state))

            resumed = Run(root, root, model, 30)
            self.assertEqual(resumed.execute(), 0)
            stages = [label for label, _ in model.calls]
            self.assertEqual(stages[4:7], ["outline draft", "outline review", "chapter draft"])
            self.assertIn(OUTLINE_FINDING, json.dumps(model.calls[4][1]))
            self.assertEqual(resumed.book["chapters"][0]["question"], "Why can different callers share one greeting?")
            self.assertTrue(signed_edition(resumed.book, resumed.state))
            self.assertEqual(resumed.state["exposition"]["outline"]["approval"]["checks"], approval()["checks"])

    def test_the_whole_guide_reviewer_reads_the_revised_prose_before_completion(self):
        with tempfile.TemporaryDirectory() as temp, patch("live_book.RepositoryEvidence", return_value=TwoPartEvidence()):
            root = Path(temp)
            model = ExpositionModel(guide_decision="revise")
            awaiting_edits = Run(root, root, model, 12)
            self.assertEqual(awaiting_edits.execute(), 75)
            self.assertEqual(model.calls[-1][0], "guide review")
            draft = json.loads(awaiting_edits.public_path.read_text())
            self.assertNotIn("editionSignoff", draft)
            self.assertTrue(all(chapter["sections"] for chapter in draft["chapters"]))
            self.assertEqual(awaiting_edits.state["exposition"]["guide"]["pending"]["decision"], "revise")

            run = Run(root, root, model, 40)
            self.assertEqual(run.execute(), 0)
            self.assertEqual(model.calls[12][0], "chapter revision")
            whole_guide_reads = [payload for label, payload in model.calls if label == "guide review"]
            self.assertEqual(len(whole_guide_reads), 2)
            self.assertIn("Both callers receive the same greeting", json.dumps(whole_guide_reads[0]))
            self.assertNotIn(REVISED_BODY, json.dumps(whole_guide_reads[0]))
            self.assertIn(REVISED_BODY, json.dumps(whole_guide_reads[1]))
            self.assertTrue(signed_edition(run.book, run.state))
            self.assertEqual(run.state["exposition"]["guide"]["approval"]["checks"], approval()["checks"])

            for required in ("outline", "guide"):
                stale_state = deepcopy(run.state)
                stale_state["exposition"][required]["approval"]["sha256"] = "stale digest"
                with self.subTest(receipt=required):
                    self.assertFalse(signed_edition(run.book, stale_state))

            candidate = deepcopy(run.book)
            candidate["chapters"][1]["sections"][0]["blocks"][0]["text"] = "Inserted after both reviews."
            self.assertFalse(signed_edition(candidate, run.state))

    def test_the_whole_guide_can_return_to_the_outline_after_individual_approval(self):
        with tempfile.TemporaryDirectory() as temp, patch("live_book.RepositoryEvidence", return_value=TwoPartEvidence()):
            root = Path(temp)
            model = ExpositionModel(guide_decision="replan")
            run = Run(root, root, model, 45)
            self.assertEqual(run.execute(), 0)
            stages = [label for label, _ in model.calls]
            first_guide_review = stages.index("guide review")
            self.assertIn("unit signoff", stages[:first_guide_review])
            self.assertEqual(stages[first_guide_review + 1:first_guide_review + 4],
                             ["outline draft", "outline review", "chapter draft"])
            self.assertIn(WHOLE_GUIDE_FINDING, json.dumps(model.calls[first_guide_review + 1][1]))
            self.assertEqual(stages.count("guide review"), 2)
            self.assertEqual(run.book["chapters"][0]["question"], "How does the sender deliver the builder's greeting?")
            self.assertTrue(signed_edition(run.book, run.state))

    def test_an_opening_revision_during_whole_guide_review_can_finish_with_current_approval(self):
        with tempfile.TemporaryDirectory() as temp, patch("live_book.RepositoryEvidence", return_value=TwoPartEvidence()):
            root = Path(temp)
            model = ExpositionModel(guide_decision="revise opening")
            run = Run(root, root, model, 45)
            self.assertEqual(run.execute(), 0)
            self.assertEqual(run.book["introduction"][0], REVISED_OPENING)
            whole_guide_reads = [payload for label, payload in model.calls if label == "guide review"]
            self.assertEqual(len(whole_guide_reads), 2)
            self.assertIn(REVISED_OPENING, json.dumps(whole_guide_reads[-1]["candidate"]))
            self.assertEqual([label for label, _ in model.calls].count("outline review"), 2)
            self.assertTrue(signed_edition(run.book, run.state))


if __name__ == "__main__":
    unittest.main()
