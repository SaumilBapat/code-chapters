import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from test_live_book import COVER, Evidence, FIRST, SECOND, Model, change_paragraph, chapter, example
from live_book import MAX_ARCHITECTURE_REVIEW_PASSES, Run as CurrentRun, overview_diagram, signed_edition
from live_editorial import Rejected, architecture_map


class TwoPartEvidence(Evidence):
    text = ("def greet():", "    return 'hello'", "", "def send():", "    return greet()")

    def context(self):
        record = super().context()
        record["operations"].append(self.anchor("main.py", 4, 5))
        return record


class Run(CurrentRun):
    """Keep the v15 map and resume protocol covered."""

    def load(self):
        super().load()
        if self.requires_signoff:
            self.book["algorithm"] = "live-book-v15"


class SignedV16Run(CurrentRun):
    """Exercise existing signed checkpoints without the v17 exposition gates."""

    def load(self):
        super().load()
        if self.requires_exposition:
            self.book["algorithm"] = "live-book-v16"


def architecture():
    return {
        "purpose": "Give callers a fixed greeting.",
        "boundary": "The code returns a value for another program to use. It sends nothing over a network.",
        "boxes": [
            {"id": "call", "title": "Serve the caller", "responsibility": "Request a greeting for the caller.",
             "evidenceIds": ["source-4-5"]},
            {"id": "format", "title": "Build the greeting", "responsibility": "Return the fixed greeting.",
             "evidenceIds": ["source-1-2"]},
        ],
        "connections": [{"from": "call", "to": "format", "handoff": "Call greet",
                         "evidenceIds": ["source-4-5"]}],
    }


def outline(*, tiny=False):
    value = example()
    value.pop("example")
    value["cover"] = None
    value["chapters"] = [{**FIRST, "mapPartIds": []}]
    if not tiny:
        value["chapters"].append({**SECOND, "mapPartIds": ["call", "format"]})
    return value


def review(*, tiny=False):
    return {
        "opening": {"issues": [], "introduction": []},
        "chapters": [{"id": name, "issues": []} for name in (
            [FIRST["id"]] if tiny else [FIRST["id"], SECOND["id"]]
        )],
    }


def map_approval(value):
    return {"issues": [], "checks": [
        *({"target": "box:" + box["id"], "evidenceId": box["evidenceIds"][0], "explanation": box["responsibility"]}
          for box in value["boxes"]),
        *({"target": f'edge:{edge["from"]}->{edge["to"]}', "evidenceId": edge["evidenceIds"][0],
           "explanation": "send() returns the result of calling greet() directly."}
          for edge in value["connections"]),
    ]}


class ArchitectureBookTests(unittest.TestCase):
    def test_opening_diagram_can_show_the_main_route_without_crossing_side_branches(self):
        value = architecture()
        value["boxes"].append({"id": "log", "title": "Log requests", "responsibility": "Record the request.",
                               "evidenceIds": ["source-4-5"]})
        value["connections"].append({"from": "call", "to": "log", "handoff": "Request metadata",
                                      "evidenceIds": ["source-4-5"]})
        evidence = {"source-1-2", "source-4-5"}
        value["mainRoute"] = ["call", "format"]
        verified = architecture_map(value, evidence)
        diagram = overview_diagram(verified)
        self.assertEqual([row["id"] for row in diagram["nodes"]], ["call", "format"])
        self.assertEqual(len(diagram["edges"]), 1)
        exposition = overview_diagram(verified, include_branches=True)
        self.assertEqual([row["id"] for row in exposition["nodes"]], ["call", "format", "log"])
        self.assertEqual(exposition["edges"], [
            {"from": "call", "to": "format", "label": "Call greet"},
            {"from": "call", "to": "log", "label": "Request metadata"},
        ])
        self.assertEqual(len(verified["boxes"]), 3)
        value["mainRoute"] = ["call", "format", "log"]
        with self.assertRaisesRegex(Rejected, "follow existing handoffs"):
            architecture_map(value, evidence)

    def test_saved_map_drives_outline_overview_chapters_and_content_review(self):
        with tempfile.TemporaryDirectory() as temp, patch("live_book.RepositoryEvidence", return_value=TwoPartEvidence()):
            root = Path(temp)
            pinned_map = architecture()
            invalid_map = architecture()
            invalid_map["connections"][0]["evidenceIds"] = ["unknown"]
            wrong_map = architecture()
            wrong_map["connections"][0]["handoff"] = "Queue a network request"
            mapping = Model([invalid_map, wrong_map])
            run = Run(root, root, mapping, 2)
            self.assertEqual(run.execute(), 75)
            self.assertEqual(run.book["resumeReason"], "work_slice")
            self.assertIn("exact supplied source evidence", mapping.requests[1]["correction"])
            self.assertEqual(run.state["architectureMap"], wrong_map)
            self.assertIsNone(run.state["brief"])
            # A permissive pre-outline checkpoint must not bypass the new proof.
            run.state["architectureReviewed"] = True
            run.state["architectureReviewPasses"] = 1
            run.checkpoint_path.write_text(json.dumps(run.state))

            finding = "send() calls greet() directly. The code does not create a network request."
            reviewer = Model([{"issues": []},
                              {"requests": [{"op": "read", "path": "main.py", "start": 5, "end": 5}]},
                              {"issues": [finding]}])
            reviewed_map = Run(root, root, reviewer, 3)
            self.assertEqual(reviewed_map.execute(), 75)
            self.assertEqual(reviewed_map.book["resumeReason"], "work_slice")
            self.assertEqual(reviewer.requests[0]["architectureMap"], wrong_map)
            self.assertEqual(reviewer.requests[0]["architectureSources"][0]["excerpt"], "def send():\n    return greet()")
            self.assertEqual(reviewer.requests[0]["reviewTargets"], ["box:call", "box:format", "edge:call->format"])
            self.assertTrue(reviewer.requests[1]["correction"])
            self.assertEqual(reviewed_map.state["architectureFindings"], [finding])
            self.assertIsNone(reviewed_map.state["brief"])

            pinned_map["connections"][0]["evidenceIds"] = ["source-5-5"]
            unsupported = map_approval(pinned_map)
            unsupported["checks"][0]["evidenceId"] = "unknown"
            mapper = Model([pinned_map, unsupported, map_approval(pinned_map)])
            revised_map = Run(root, root, mapper, 3)
            self.assertEqual(revised_map.execute(), 75)
            self.assertEqual(revised_map.book["resumeReason"], "work_slice")
            self.assertEqual(mapper.requests[0]["architectureMap"], wrong_map)
            self.assertEqual(mapper.requests[0]["earlierMapFindings"], [finding])
            self.assertEqual(mapper.requests[0]["mapReviewResearch"][0][0]["result"]["id"], "source-5-5")
            self.assertEqual(mapper.requests[1]["architectureMap"], pinned_map)
            self.assertTrue(mapper.requests[2]["correction"])
            self.assertTrue(revised_map.state["architectureReviewed"])
            self.assertEqual(revised_map.state["architectureApproval"]["checks"], map_approval(pinned_map)["checks"])
            self.assertIsNone(revised_map.state["brief"])

            invalid_outline = outline()
            invalid_outline["chapters"][1]["mapPartIds"] = ["call"]
            linked_outline = outline()
            linked_outline["introduction"][0] = "See [source](https://example.com/blob/main/main.py)."
            model = Model([invalid_outline, linked_outline, outline(), chapter("A caller asks this program for a greeting."),
                           chapter("The greeting function returns the string hello."), review()])
            completed = Run(root, root, model, 12)
            self.assertEqual(completed.execute(), 0)
            self.assertEqual(completed.book["runId"], run.book["runId"])
            self.assertEqual(model.requests[0]["architectureMap"], pinned_map)
            self.assertIn("every mapped job", model.requests[1]["correction"])
            self.assertIn("plain opening paragraphs", model.requests[2]["correction"])
            first, second = model.requests[3:5]
            self.assertEqual(first["readerJourney"]["next"]["question"], SECOND["question"])
            self.assertEqual(second["readerJourney"]["mapPartIds"], ["call", "format"])
            self.assertEqual(second["readerJourney"]["previous"]["result"], "A caller asks this program for a greeting.")
            reviewed = model.requests[-1]
            self.assertEqual(reviewed["book"]["architectureMap"], pinned_map)
            self.assertIn("return greet()", reviewed["citedSources"]["source-5-5"]["excerpt"])
            self.assertEqual(model.lesson_requests, [])
            published = json.loads(completed.public_path.read_bytes())
            self.assertEqual(published["schema"], "code-crawl-live-book-v1")
            self.assertNotIn("readerTest", published)
            self.assertNotIn("architectureMap", published)
            self.assertNotIn("architectureApproval", published)
            self.assertNotIn("readerReview", published["chapters"][0])
            blocks = published["chapters"][0]["sections"][0]["blocks"]
            self.assertEqual([block["type"] for block in blocks], ["paragraph", "diagram", "source"])
            self.assertEqual(blocks[1]["edges"], [{"from": "call", "to": "format", "label": "Call greet"}])
            self.assertIn("source-5-5", blocks[1]["evidenceIds"])

    def test_small_repo_finishes_with_one_job_and_without_invented_arrows(self):
        with tempfile.TemporaryDirectory() as temp, patch("live_book.RepositoryEvidence", return_value=Evidence()):
            root = Path(temp)
            tiny_map = architecture()
            tiny_map["boxes"] = tiny_map["boxes"][1:]
            tiny_map["connections"] = []
            model = Model([tiny_map, map_approval(tiny_map), outline(tiny=True),
                           chapter("Get a fixed greeting."), review(tiny=True)])
            run = Run(root, root, model, 12)
            self.assertEqual(run.execute(), 0)
            self.assertEqual(len(run.book["chapters"]), 1)
            self.assertEqual([block["type"] for block in run.book["chapters"][0]["sections"][0]["blocks"]],
                             ["paragraph", "source"])

    def test_map_with_persistent_source_findings_pauses_without_outlining(self):
        with tempfile.TemporaryDirectory() as temp, patch("live_book.RepositoryEvidence", return_value=TwoPartEvidence()):
            root = Path(temp)
            responses = [architecture(), {"issues": ["Correct the handoff to match the call."]}]
            model = Model(responses * MAX_ARCHITECTURE_REVIEW_PASSES)
            run = Run(root, root, model, 30)
            self.assertEqual(run.execute(), 75)
            self.assertEqual(run.state["architectureReviewPasses"], MAX_ARCHITECTURE_REVIEW_PASSES)
            self.assertIsNone(run.state["brief"])
            self.assertNotIn("resumeReason", run.book)
            self.assertIn("map still has source findings", run.book["activity"]["detail"])


class SignoffModel(Model):
    def __init__(self, public_path, *, reject_every_opening=False):
        tiny = architecture()
        tiny["boxes"] = tiny["boxes"][1:]
        tiny["connections"] = []
        short_excerpt = chapter("The function returns a short greeting.")
        short_excerpt["sections"][0]["blocks"][1].update(startLine=2, endLine=2)
        super().__init__([tiny, map_approval(tiny), outline(tiny=True),
                          chapter("The function returns a short greeting. [Evidence: source-1-2]"),
                          short_excerpt])
        self.public_path = public_path
        self.reject_every_opening = reject_every_opening
        self.opening_edits = 0
        self.chapter_edits = 0
        self.invalid_chapter_approval_returned = False
        self.reads = []

    def complete(self, system, user, max_tokens):
        payload = json.loads(user.split("context follow.\n", 1)[1])
        if "Revise the book's opening" in user:
            self.opening_edits += 1
            return json.dumps({"title": payload["candidate"]["title"], "subtitle": "A caller gets one response.",
                               "introduction": [f"A caller receives a fixed message in revision {self.opening_edits}.",
                                                "The function itself chooses the greeting."]})
        if payload.get("editStage") == "followup" and "findings" in payload:
            public = json.loads(self.public_path.read_bytes())
            assert public["chapters"][0]["status"] == "revising" and public["chapters"][0]["sections"]
            assert "editionSignoff" not in public and "editorialReview" not in public
            self.chapter_edits += 1
            return json.dumps(change_paragraph("The caller receives the fixed string returned by the function."))
        if "Independently review this final candidate" not in user:
            return super().complete(system, user, max_tokens)
        public = json.loads(self.public_path.read_bytes())
        assert public["status"] == "running" and public["introduction"]
        assert public["chapters"][0]["status"] == "available" and public["chapters"][0]["sections"]
        assert "editionSignoff" not in public and "editorialReview" not in public
        candidate = payload["candidate"]
        is_opening = "introduction" in candidate
        self.reads.append((is_opening, bool(payload["correction"])))
        if is_opening and (self.reject_every_opening or not self.opening_edits):
            return json.dumps({"findings": ["Explain the caller's result before discussing the code."]})
        if not is_opening and not self.invalid_chapter_approval_returned:
            self.invalid_chapter_approval_returned = True
            return json.dumps({"findings": [], "checks": []})
        if not is_opening and not self.chapter_edits:
            return json.dumps({"findings": ["Explain who receives the string returned by the function."]})
        text = candidate["introduction"][0] if is_opening else candidate["sections"][0]["blocks"][0]["text"]
        return json.dumps({"findings": [], "checks": [
            {"criterion": name, "passage": text, "reason": "This sentence describes the actual fixed greeting.",
             **({"evidenceId": "source-1-2"} if name in payload["criteriaNeedingSource"] else {})}
            for name in payload["requiredCriteria"]
        ]})


class EditionSignoffTests(unittest.TestCase):
    def test_revises_then_checks_exact_candidate_and_shows_saved_draft_as_it_evolves(self):
        with tempfile.TemporaryDirectory() as temp, patch("live_book.RepositoryEvidence", return_value=Evidence()):
            root = Path(temp)
            public = root / "owner/project".encode().hex() / "book.json"
            model = SignoffModel(public)
            run = SignedV16Run(root, root, model, 7)
            self.assertEqual(run.execute(), 75)
            self.assertEqual(run.book["resumeReason"], "work_slice")
            self.assertIn("visible citation placeholders", run.state["decisions"][-1]["reason"])
            self.assertIn("revision 1", run.book["introduction"][0])
            draft = json.loads(public.read_bytes())
            self.assertEqual(draft, run.book)
            self.assertEqual(draft["status"], "paused")
            self.assertEqual(draft["chapters"][0]["status"], "available")
            run.state["brief"]["cover"] = COVER
            run.images(cover_only=True)
            cover = json.loads(public.read_bytes())["cover"]
            self.assertEqual(cover["status"], "available")
            self.assertTrue((run.folder / "assets" / Path(cover["src"]).name).is_file())
            resumed = SignedV16Run(root, root, model, 15)
            self.assertEqual(resumed.execute(), 0)
            self.assertEqual(model.opening_edits, 1)
            self.assertEqual(model.chapter_edits, 1)
            self.assertEqual(resumed.book["editorialReview"]["revisions"], 2)
            block = resumed.book["chapters"][0]["sections"][0]["blocks"][1]
            self.assertEqual((block["id"], block["startLine"], block["endLine"], block["excerpt"]),
                             ("source-2-2", 2, 2, "    return 'hello'"))
            self.assertTrue(signed_edition(resumed.book, resumed.state))
            self.assertEqual(json.loads(public.read_bytes()), resumed.book)
            self.assertIn((False, True), model.reads)
            resumed.book["introduction"][0] = "This appeared after sign-off."
            self.assertFalse(signed_edition(resumed.book, resumed.state))
            with self.assertRaisesRegex(ValueError, "without current sign-off"):
                resumed.snapshot("Book ready", "Invalid changes", status="complete")
            self.assertNotIn("This appeared after sign-off.", json.loads(public.read_bytes())["introduction"])

    def test_persistent_findings_pause_with_a_visible_draft_and_no_approval(self):
        with (tempfile.TemporaryDirectory() as temp,
              patch("live_book.RepositoryEvidence", return_value=Evidence()),
              patch("live_book.MAX_SIGNOFF_REVISIONS", 1)):
            root = Path(temp)
            public = root / "owner/project".encode().hex() / "book.json"
            model = SignoffModel(public, reject_every_opening=True)
            run = SignedV16Run(root, root, model, 15)
            self.assertEqual(run.execute(), 75)
            self.assertIn("after 1 revisions", run.book["activity"]["detail"])
            self.assertFalse(signed_edition(run.book, run.state))
            draft = json.loads(public.read_bytes())
            self.assertEqual(draft["introduction"], run.book["introduction"])
            self.assertTrue(draft["chapters"][0]["sections"])
            self.assertNotIn("editionSignoff", draft)
            self.assertEqual(run.state["signoff"]["units"]["opening"]["revisions"], 1)

    def test_new_run_replaces_visible_edition_even_when_the_clock_does_not_advance(self):
        fixed_time = "2026-12-02T01:00:00.000300+00:00"
        with (tempfile.TemporaryDirectory() as temp,
              patch("live_book.RepositoryEvidence", return_value=Evidence()),
              patch("live_book.now", return_value=fixed_time)):
            root = Path(temp)
            public = root / "owner/project".encode().hex() / "book.json"
            first = SignedV16Run(root, root, SignoffModel(public), 30)
            self.assertEqual(first.execute(), 0)
            edition = json.loads(public.read_bytes())
            replacement = SignedV16Run(root, root, SignoffModel(public), 7, new_run=True)
            self.assertEqual(replacement.execute(), 75)
            draft = json.loads(public.read_bytes())
            self.assertNotEqual(draft["runId"], edition["runId"])
            self.assertEqual(draft["status"], "paused")
            self.assertEqual(draft["introduction"], replacement.book["introduction"])
            self.assertGreater(draft["revision"], edition["revision"])
            self.assertGreaterEqual(datetime.fromisoformat(draft["updatedAt"]),
                                    datetime.fromisoformat(edition["updatedAt"]) + timedelta(milliseconds=1))
            self.assertNotIn("editionSignoff", draft)

    def test_reopen_hides_prior_approval_and_recovers_after_worker_failure(self):
        fixed_time = "2026-12-02T01:00:00.000300+00:00"
        with (tempfile.TemporaryDirectory() as temp,
              patch("live_book.RepositoryEvidence", return_value=Evidence()),
              patch("live_book.now", return_value=fixed_time)):
            root = Path(temp)
            public = root / "owner/project".encode().hex() / "book.json"
            model = SignoffModel(public)
            first = SignedV16Run(root, root, model, 30)
            self.assertEqual(first.execute(), 0)
            previous = json.loads(public.read_bytes())

            pending = SignedV16Run(root, root, model, 0, review_existing=True)
            self.assertEqual(pending.execute(), 75)
            draft = json.loads(public.read_bytes())
            self.assertEqual(draft["runId"], previous["runId"])
            self.assertEqual(draft["introduction"], previous["introduction"])
            self.assertNotIn("editionSignoff", draft)
            self.assertNotIn("editorialReview", draft)
            self.assertEqual(pending.book["editionSignoff"], previous["editionSignoff"])
            self.assertEqual(pending.book["editorialReview"], previous["editorialReview"])

            # The book worker can advance the public cursor without changing the checkpoint.
            failure_time = (datetime.fromisoformat(draft["updatedAt"]) + timedelta(minutes=1)).isoformat()
            failed = {**draft, "status": "failed", "revision": draft["revision"] + 1, "updatedAt": failure_time}
            public.write_text(json.dumps(failed))
            resumed = SignedV16Run(root, root, model, 10)
            self.assertEqual(resumed.execute(), 0)
            edition = json.loads(public.read_bytes())
            self.assertEqual(edition, resumed.book)
            self.assertEqual(edition["runId"], previous["runId"])
            self.assertGreater(edition["revision"], failed["revision"])
            self.assertGreater(edition["updatedAt"], failure_time)
            self.assertTrue(signed_edition(edition, resumed.state))

            failed["revision"] = edition["revision"] + 1
            public.write_text(json.dumps(failed))
            recovered = SignedV16Run(root, root, model, 0)
            self.assertEqual(recovered.execute(), 0)
            republished = json.loads(public.read_bytes())
            self.assertGreater(republished["revision"], failed["revision"])
            self.assertEqual(republished["editionSignoff"], edition["editionSignoff"])
            self.assertTrue(signed_edition(republished, recovered.state))


if __name__ == "__main__":
    unittest.main()
