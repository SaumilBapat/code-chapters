"""Regression checks for source tool clipping, public checkpoints, edits and artwork."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from live_book import Paused, Run as ArchitectureRun, context_evidence, review_chapters
import live_editorial as editorial
from live_provider import ProviderError


FIRST = {"id": "hello", "title": "Print a greeting", "question": "What is it for?",
         "summary": "Run the smallest example.", "depth": "orientation", "research": "Read the entry point."}
SECOND = {"id": "implementation", "title": "Inside the greeting", "question": "Where is the text built?",
          "summary": "See how the greeting is assembled.", "depth": "implementation", "research": "Read the format function."}
COVER = {"prompt": "A small greeting sent from a terminal", "alt": "A greeting", "caption": "A conceptual illustration."}


class Run(ArchitectureRun):
    """Build pre-map checkpoint fixtures for the legacy resume and repair tests."""

    def load(self):
        super().load()
        if self.book.get("algorithm") == "live-book-v16":
            self.book["algorithm"] = "live-book-v14"

    def map_architecture(self, primer):
        pass


class Evidence:
    meta = {"repo": "owner/project", "name": "Project", "commit": "a" * 40, "snapshotSha256": "b" * 64,
            "sourceUrl": "https://github.com/owner/project"}
    text = ("def greet():", "    return 'hello'")
    files = {"main.py": {"sha256": "c" * 64, "size": 32}}
    symbols = [{"file": "main.py", "name": "greet", "line": 1}]

    def source_lines(self, path):
        return self.text if path == "main.py" else None

    def anchor(self, path, start, end):
        if path == "main.py" and 1 <= start <= end <= len(self.text):
            return {"id": f"source-{start}-{end}", "path": path, "line": start, "endLine": end,
                    "excerpt": "\n".join(self.text[start - 1:end]), "sha256": "c" * 64}
        return None

    def context(self):
        result = {name: [] for name in ("areas", "roles", "documentation", "manifestEntrypoints",
                                        "documentedExamples", "referencedSources", "entrypoints", "operations",
                                        "relatedOperations", "relationships")}
        result.update(repository="owner/project", coverage={"files": 1}, operations=[self.anchor("main.py", 1, 2)])
        return result


class Model:
    def __init__(self, responses, image=b"\xff\xd8\xff\xd9", judge_findings=None, reader_patch=None):
        self.responses = iter(responses)
        self.image_bytes = image
        self.requests = []
        self.lesson_requests = []
        self.judge_findings = judge_findings or {}
        self.reader_patch = reader_patch

    def complete(self, system, user, max_tokens):
        payload = json.loads(user.split("context follow.\n", 1)[1])
        if "Find the smallest source-backed case" in user:
            self.lesson_requests.append(("plan", payload))
            return json.dumps({
                "example": "Call greet() once.",
                "steps": [{"before": "Call starts.", "action": "Read the return statement.",
                           "after": "The caller gets hello.", "evidenceId": "source-1-2"}],
                "challenge": {"question": "What would a second call return?", "expected": "hello",
                              "evidenceIds": ["source-1-2"]},
            })
        if user.startswith("You are a new reader who can code a little. Answer the exercise"):
            self.lesson_requests.append(("read", payload))
            return json.dumps({"answer": "A fixed greeting is returned again.", "taughtBy": "It returns hello.",
                               "issues": []})
        if user.startswith("Check whether the chapter genuinely teaches"):
            self.lesson_requests.append(("judge", payload))
            findings = self.judge_findings.get(payload["lesson"]["id"], [])
            verdict = findings.pop(0) if findings else []
            return json.dumps(verdict if isinstance(verdict, dict) else {"issues": verdict})
        if "readerExercise" in payload:
            self.lesson_requests.append(("repair", payload))
            return json.dumps(self.reader_patch or {"rewriteChapter": True})
        if payload.get("editStage") == "editorial":
            return json.dumps({"rewriteChapter": True})
        self.requests.append(payload)
        return json.dumps(next(self.responses))

    def image(self, prompt):
        if isinstance(self.image_bytes, Exception):
            raise self.image_bytes
        return self.image_bytes, "image/jpeg"


def example():
    return {"title": "A tiny greeting program", "subtitle": "Follow one response from start to finish.",
            "introduction": ["This program returns a greeting.", "It gives callers a single fixed message."],
            "premise": "Read a minimal program.", "example": "Call greet() and get hello.",
            "glossary": [], "chapters": [FIRST, SECOND], "cover": COVER}


def chapter(text):
    return {"sections": [{"id": "work", "title": "The greeting", "blocks": [
        {"type": "paragraph", "text": text, "evidenceIds": ["source-1-2"]},
        {"type": "source", "evidenceId": "source-1-2", "title": "Read greet", "explanation": "It returns hello."},
    ]}], "recap": text, "definitions": []}


def cold_read():
    return {"understanding": [
        {"answer": "A small greeting program.", "taughtBy": "This program returns a greeting."},
        {"answer": "greet() returns hello.", "taughtBy": "It returns hello."},
        {"answer": "A second call returns the same value.", "taughtBy": "It gives callers a single fixed message."},
        {"answer": "The example supports the greeting operation.", "taughtBy": "This program returns a greeting."},
    ], "issues": [], "primaryExample": "Call greet() without inputs. It returns hello."}


def change_paragraph(text):
    return {"changes": [{"sectionId": "work", "blockIndex": 0, "field": "text", "text": text}]}


class LiveBookTests(unittest.TestCase):
    def test_pilot_resume_and_editor_changes_publish_same_book(self):
        with tempfile.TemporaryDirectory() as temp, patch("live_book.RepositoryEvidence", return_value=Evidence()):
            root = Path(temp)
            model = Model([{"requests": [{"op": "read", "path": "main.py", "start": 1, "end": 170}]},
                           example(), chapter("First draft")])
            pilot = Run(root, root, model, 12, pilot=True)
            self.assertEqual(pilot.execute(), 75)
            before = json.loads(pilot.public_path.read_bytes())
            self.assertEqual(before["chapters"][0]["status"], "available")
            self.assertEqual(before["chapters"][1]["status"], "planned")
            result = model.requests[1]["research"][0][0]
            self.assertEqual(result["request"]["end"], 60)
            self.assertEqual(result["result"]["end"], 2)
            self.assertNotIn("research", before)
            self.assertEqual(pilot.checkpoint_path.stat().st_mode & 0o777, 0o600)

            fine = {"opening": {"issues": [], "introduction": []}, "chapters": [
                {"id": "hello", "issues": ["Show a concrete return value."]},
                {"id": "implementation", "issues": []},
            ]}
            recheck = {"opening": {"issues": [], "introduction": []},
                       "chapters": [{"id": "hello", "issues": []}]}
            model = Model([cold_read(), chapter("Read the code"), fine, chapter("The exact returned value is hello."), recheck])
            resumed = Run(root, root, model, 30)
            self.assertEqual(resumed.execute(), 0)
            after = json.loads(resumed.public_path.read_bytes())
            self.assertEqual(after["runId"], before["runId"])
            self.assertGreater(after["revision"], before["revision"])
            self.assertEqual(after["status"], "complete")
            self.assertEqual(after["chapters"][0]["revision"], 2)
            self.assertEqual(after["editorialReview"]["chaptersRechecked"], 1)
            self.assertEqual(after["readerTest"], {"issues": 0, "revised": False})
            self.assertTrue((resumed.folder / "assets" / after["cover"]["src"].split("/")[-1]).is_file())
            self.assertIn("Chapter revised", [event["label"] for event in after["history"]])

    def test_optional_image_failure_preserves_book(self):
        with tempfile.TemporaryDirectory() as temp, patch("live_book.RepositoryEvidence", return_value=Evidence()):
            root = Path(temp)
            clean_review = {"opening": {"issues": [], "introduction": []},
                            "chapters": [{"id": "hello", "issues": []}, {"id": "implementation", "issues": []}]}
            model = Model([example(), chapter("First draft"), cold_read(), chapter("Second draft"), clean_review],
                          image=ProviderError("Temporary failure"))
            run = Run(root, root, model, 30)
            self.assertEqual(run.execute(), 0)
            self.assertEqual(run.book["cover"]["status"], "failed")
            self.assertEqual(run.book["status"], "complete")

    def test_cold_read_revises_first_chapter_and_brief_before_continuing(self):
        with tempfile.TemporaryDirectory() as temp, patch("live_book.RepositoryEvidence", return_value=Evidence()):
            root = Path(temp)
            reader = cold_read()
            reader["understanding"][2]["taughtBy"] = "A fabricated sentence that isn't in the lesson"
            clean_review = {"opening": {"issues": [], "introduction": []},
                            "chapters": [{"id": "hello", "issues": []}, {"id": "implementation", "issues": []}]}
            model = Model([example(), chapter("First draft"), reader, chapter("The greeting always returns hello."),
                           chapter("Second draft"), cold_read(), clean_review])
            run = Run(root, root, model, 30)
            self.assertEqual(run.execute(), 0)
            self.assertEqual(run.book["readerTest"], {"issues": 1, "revised": True, "followupIssues": 0})
            self.assertEqual(run.book["chapters"][0]["revision"], 2)
            self.assertEqual(model.requests[4]["brief"]["example"], example()["example"])
            self.assertEqual(model.requests[-1]["firstLessonReaderIssues"], [])

    def test_next_chapter_carries_the_planned_case_and_previous_reader_result(self):
        with tempfile.TemporaryDirectory() as temp, patch("live_book.RepositoryEvidence", return_value=Evidence()):
            root = Path(temp)
            outline = example()
            reader = cold_read()
            previous_result = "The caller gets the fixed string hello."
            clean_review = {"opening": {"issues": [], "introduction": []},
                            "chapters": [{"id": "hello", "issues": []}, {"id": "implementation", "issues": []}]}
            model = Model([outline, chapter(previous_result), reader, chapter("Read the return statement."), clean_review])
            run = Run(root, root, model, 30)
            self.assertEqual(run.execute(), 0)
            plans = [payload["readerJourney"] for kind, payload in model.lesson_requests if kind == "plan"]
            drafts = [payload["readerJourney"] for payload in model.requests if "lessonPlan" in payload]
            self.assertEqual(plans, drafts)
            self.assertEqual(drafts[0]["next"]["question"], SECOND["question"])
            self.assertEqual(drafts[1]["previous"], {"question": FIRST["question"], "result": previous_result})
            self.assertNotEqual(reader["primaryExample"], outline["example"])
            self.assertEqual(drafts[1]["bookExample"], outline["example"])
            self.assertEqual(model.requests[-1]["book"]["bookExample"], outline["example"])

    def test_citation_scope_requires_an_excerpt_in_this_model_call(self):
        evidence = {"a": {"path": "a.py"}, "b": {"path": "b.py"}}
        self.assertEqual(context_evidence([{"id": "a", "excerpt": "pinned"}, {"id": "b"}], evidence), {"a": evidence["a"]})

    def test_editor_reuses_exact_source_bytes_by_id(self):
        anchor = {"id": "example", "path": "main.py", "startLine": 1, "endLine": 1,
                  "sha256": "c" * 64, "excerpt": "print('hello')"}
        block = {"type": "source", "explanation": "Print the greeting.", **anchor}
        value = {**FIRST, "evidence": [anchor], "sections": [{"blocks": [block, block]}]}
        chapters, sources = review_chapters([value])
        self.assertEqual(list(sources), ["example"])
        self.assertEqual(sources["example"]["excerpt"], anchor["excerpt"])
        self.assertNotIn("excerpt", chapters[0]["sections"][0]["blocks"][0])
        self.assertEqual(chapters[0]["sections"][0]["blocks"][1]["id"], "example")

    def test_review_resumes_only_unreviewed_chapters(self):
        with tempfile.TemporaryDirectory() as temp, patch("live_book.RepositoryEvidence", return_value=Evidence()):
            root = Path(temp)
            chapters = [{**FIRST, "id": f"lesson-{index}", "recap": "A lesson.",
                         "evidence": [], "sections": []} for index in range(5)]
            records = [{"id": row["id"], "issues": []} for row in chapters]
            opening = {"issues": [], "introduction": []}
            run = Run(root, root, Model([{"opening": opening, "chapters": records[:4]}]), 1)
            run.folder.mkdir()
            run.load()
            run.book["chapters"] = chapters
            with self.assertRaises(Paused):
                run.editorial_review(chapters)
            self.assertEqual(len(json.loads(run.checkpoint_path.read_bytes())["editorialProgress"]["chapters"]), 4)

            model = Model([{"opening": opening, "chapters": records[4:]}])
            resumed = Run(root, root, model, 1)
            resumed.load()
            result = resumed.editorial_review(chapters)
            self.assertEqual(len(result["chapters"]), 5)
            self.assertEqual(model.requests[0]["reviewChapterIds"], ["lesson-4"])
            self.assertFalse(model.requests[0]["reviewOpening"])

    def test_remaining_verification_claim_gets_a_bounded_final_edit(self):
        with tempfile.TemporaryDirectory() as temp, patch("live_book.RepositoryEvidence", return_value=Evidence()):
            root = Path(temp)
            opening = {"issues": [], "introduction": []}
            initial = {"opening": opening, "chapters": [
                {"id": "hello", "issues": ["Clarify what was observed."]}, {"id": "implementation", "issues": []},
            ]}
            recheck = {"opening": opening,
                       "chapters": [{"id": "hello", "issues": ["Label the example as illustrative."]}]}
            final = {"opening": opening, "chapters": [{"id": "hello", "issues": []}]}
            model = Model([example(), chapter("First draft"), cold_read(), chapter("Implementation"),
                           initial, chapter("Clarified"), recheck, change_paragraph("Illustrative use"), final])
            run = Run(root, root, model, 30)
            self.assertEqual(run.execute(), 0)
            self.assertEqual(run.book["editorialReview"]["finalFollowup"], 1)
            self.assertEqual(run.book["editorialReview"]["remainingIssues"], [])
            self.assertEqual(run.book["chapters"][0]["revision"], 3)
            self.assertEqual(run.book["chapters"][1]["revision"], 1)
            self.assertIn("Label the example as illustrative.", model.requests[-2]["findings"])

    def test_reader_critique_can_reopen_a_complete_book_once(self):
        with tempfile.TemporaryDirectory() as temp, patch("live_book.RepositoryEvidence", return_value=Evidence()):
            root = Path(temp)
            opening = {"issues": [], "introduction": []}
            initial = {"opening": opening, "chapters": [
                {"id": "hello", "issues": []}, {"id": "implementation", "issues": []},
            ]}
            first = Run(root, root, Model([example(), chapter("First draft"), cold_read(),
                                           chapter("Implementation"), initial]), 30)
            self.assertEqual(first.execute(), 0)
            ready = first.book["revision"]
            feedback = {"hello": ["Keep the example focused."]}
            resumed = Run(root, root, Model([{"issues": []}], reader_patch=change_paragraph("Improved example")),
                          8, reader_feedback=feedback)
            self.assertEqual(resumed.execute(), 0)
            self.assertGreater(resumed.book["revision"], ready)
            self.assertEqual(resumed.book["runId"], first.book["runId"])
            self.assertEqual(resumed.book["cover"], first.book["cover"])
            self.assertEqual(resumed.book["chapters"][0]["revision"], 2)
            self.assertEqual(resumed.book["chapters"][0]["evidence"], first.book["chapters"][0]["evidence"])
            replay = Run(root, root, Model([]), 8, reader_feedback=feedback)
            self.assertEqual(replay.execute(), 0)
            self.assertEqual(replay.book["revision"], resumed.book["revision"])

    def test_outline_accepts_one_to_one_hundred_repo_specific_chapters(self):
        outline = example()
        for length in (1, 100):
            outline["chapters"] = [{**FIRST, "id": f"topic-{index}"} for index in range(length)]
            self.assertEqual(len(editorial.outline(outline)["chapters"]), length)
        outline["chapters"].append(SECOND)
        with self.assertRaises(editorial.Rejected):
            editorial.outline(outline)

    def test_reader_check_revises_later_chapter_against_exact_source(self):
        with tempfile.TemporaryDirectory() as temp, patch("live_book.RepositoryEvidence", return_value=Evidence()):
            root = Path(temp)
            clean_review = {"opening": {"issues": [], "introduction": []},
                            "chapters": [{"id": "hello", "issues": []}, {"id": "implementation", "issues": []}]}
            model = Model([example(), chapter("First draft"), cold_read(), chapter("Implementation draft"),
                           clean_review],
                          judge_findings={"implementation": [["Show why a second call returns the same value."]]},
                          reader_patch=change_paragraph("The return stays the same on every call."))
            run = Run(root, root, model, 30)
            self.assertEqual(run.execute(), 0)
            later = run.book["chapters"][1]
            self.assertEqual(later["revision"], 2)
            self.assertEqual(later["readerReview"], {"status": "checked", "issues": []})
            self.assertEqual(later["sections"][0]["blocks"][0]["text"], "The return stays the same on every call.")
            self.assertEqual(len(later["evidence"]), 1)
            self.assertEqual([kind for kind, data in model.lesson_requests if kind == "judge"], ["judge"] * 3)
            for kind, payload in model.lesson_requests:
                if kind == "read":
                    self.assertNotIn("expected", json.dumps(payload))
                    self.assertNotIn("citedSources", payload)
                if kind == "judge":
                    self.assertIn("source-1-2", payload["citedSources"])
            self.assertNotIn("challenge", json.dumps(run.book))

    def test_work_slice_saves_reader_answer_and_resumes_with_judge(self):
        with tempfile.TemporaryDirectory() as temp, patch("live_book.RepositoryEvidence", return_value=Evidence()):
            root = Path(temp)
            initial = Model([example(), chapter("First draft"), cold_read()])
            first = Run(root, root, initial, 5)
            self.assertEqual(first.execute(), 75)
            self.assertEqual(first.book["resumeReason"], "work_slice")
            self.assertEqual(first.book["chapters"][0]["readerReview"]["status"], "checking")
            clean_review = {"opening": {"issues": [], "introduction": []},
                            "chapters": [{"id": "hello", "issues": []}, {"id": "implementation", "issues": []}]}
            resumed_model = Model([chapter("Implementation"), clean_review])
            resumed = Run(root, root, resumed_model, 20)
            self.assertEqual(resumed.execute(), 0)
            self.assertNotIn("resumeReason", resumed.book)
            self.assertEqual(resumed_model.lesson_requests[0][0], "judge")

    def test_revision_with_identical_lesson_restores_the_checked_status(self):
        with tempfile.TemporaryDirectory() as temp, patch("live_book.RepositoryEvidence", return_value=Evidence()):
            root = Path(temp)
            initial = {"opening": {"issues": [], "introduction": []},
                       "chapters": [{"id": "hello", "issues": []},
                                    {"id": "implementation", "issues": ["Review this example."]}]}
            clean = {"opening": initial["opening"], "chapters": [{"id": "implementation", "issues": []}]}
            model = Model([example(), chapter("First"), cold_read(), chapter("Second"),
                           initial, chapter("Second"), clean])
            run = Run(root, root, model, 30)
            self.assertEqual(run.execute(), 0)
            self.assertEqual(run.book["chapters"][1]["readerReview"], {"status": "checked", "issues": []})
            self.assertEqual(sum(kind == "judge" for kind, _ in model.lesson_requests), 2)

    def test_incorrect_exercise_key_is_repaired_without_rewriting_the_lesson(self):
        with tempfile.TemporaryDirectory() as temp, patch("live_book.RepositoryEvidence", return_value=Evidence()):
            root = Path(temp)
            clean_review = {"opening": {"issues": [], "introduction": []},
                            "chapters": [{"id": "hello", "issues": []}, {"id": "implementation", "issues": []}]}
            model = Model([example(), chapter("First draft"), cold_read(), chapter("Implementation"), clean_review],
                          judge_findings={"implementation": [{"issues": [], "exerciseIssue": "Recheck the answer key."}]})
            run = Run(root, root, model, 30)
            self.assertEqual(run.execute(), 0)
            self.assertEqual(run.book["chapters"][1]["revision"], 1)
            self.assertEqual(run.book["chapters"][1]["readerReview"]["status"], "checked")
            self.assertEqual(sum(kind == "read" for kind, _ in model.lesson_requests), 2)
            self.assertEqual(sum("exerciseCorrection" in payload for _, payload in model.lesson_requests), 1)

    def test_malformed_passage_edits_fall_back_to_a_chapter_rewrite(self):
        with tempfile.TemporaryDirectory() as temp, patch("live_book.RepositoryEvidence", return_value=Evidence()):
            root = Path(temp)
            clean_review = {"opening": {"issues": [], "introduction": []},
                            "chapters": [{"id": "hello", "issues": []}, {"id": "implementation", "issues": []}]}
            bad_patch = change_paragraph("A correction.")
            bad_patch["changes"][0]["blockIndex"] = 999
            model = Model([example(), chapter("First draft"), cold_read(), chapter("Implementation"),
                           chapter("The corrected implementation."), clean_review],
                          judge_findings={"implementation": [["Make the outcome explicit."]]}, reader_patch=bad_patch)
            run = Run(root, root, model, 35)
            self.assertEqual(run.execute(), 0)
            self.assertEqual(sum(kind == "repair" for kind, _ in model.lesson_requests), 3)
            self.assertEqual(run.book["chapters"][1]["recap"], "The corrected implementation.")

    def test_recheck_older_book_keeps_edition_and_chapter_links(self):
        with tempfile.TemporaryDirectory() as temp, patch("live_book.RepositoryEvidence", return_value=Evidence()):
            root = Path(temp)
            clean_review = {"opening": {"issues": [], "introduction": []},
                            "chapters": [{"id": "hello", "issues": []}, {"id": "implementation", "issues": []}]}
            old = Run(root, root, Model([example(), chapter("First"), cold_read(), chapter("Second"), clean_review]), 30)
            self.assertEqual(old.execute(), 0)
            old.book["algorithm"] = "live-book-v10"
            for key in ("initialLessonChecksDone", "lessonPlans", "lessonChecks", "lessonResearch"):
                old.state.pop(key)
            for row in old.book["chapters"]:
                row.pop("readerReview")
            old.checkpoint_path.write_text(json.dumps(old.state))
            model = Model([clean_review])
            reopened = Run(root, root, model, 30, review_existing=True)
            self.assertEqual(reopened.execute(), 0)
            self.assertEqual(reopened.book["runId"], old.book["runId"])
            self.assertEqual([row["id"] for row in reopened.book["chapters"]], ["hello", "implementation"])
            self.assertEqual([row["readerReview"]["status"] for row in reopened.book["chapters"]], ["checked"] * 2)
            self.assertEqual(sum(kind == "judge" for kind, _ in model.lesson_requests), 2)
            reopened.book["chapters"][1]["status"] = "revising"
            reopened.checkpoint_path.write_text(json.dumps(reopened.state))
            refreshed = Run(root, root, Model([]), 12, review_existing=True)
            self.assertEqual(refreshed.execute(), 0)
            self.assertEqual(refreshed.book["chapters"][1]["status"], "available")


if __name__ == "__main__":
    unittest.main()
