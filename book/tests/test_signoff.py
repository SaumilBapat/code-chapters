"""Require an independently reviewable receipt for each required final check."""

from copy import deepcopy
import unittest

import live_editorial as editorial


PASSAGES = [
    "A maintainer submits a repository to make a guided tour for contributors.",
    "The queue records the request. A worker reads the pinned source and prepares the tour.",
]
REQUIRED = {"purpose": False, "source": True}
SOURCE_ID = "worker.py:12-19"
APPROVAL = {"findings": [], "checks": [
    {"criterion": "source", "passage": "A worker reads the pinned source",
     "reason": "The linked lines load source from the request's saved commit.", "evidenceId": SOURCE_ID},
    {"criterion": "purpose", "passage": "make a guided tour for contributors",
     "reason": "The opening names the reader and what the maintainer makes for them."},
]}


class SignoffTests(unittest.TestCase):
    def validate(self, response):
        return editorial.signoff(response, REQUIRED, PASSAGES, {SOURCE_ID})

    def test_normalizes_verbatim_approval_in_criterion_order(self):
        self.assertEqual(self.validate(APPROVAL), {"findings": [], "checks": APPROVAL["checks"][::-1]})

    def test_actionable_findings_do_not_need_approval_proofs(self):
        finding = "Explain what readers can open after the worker finishes."
        self.assertEqual(self.validate({"findings": [finding, finding]}), {"findings": [finding], "checks": []})

    def test_only_full_approval_with_distinct_criterion_names_passes(self):
        for checks in (None, [], APPROVAL["checks"][:1], [APPROVAL["checks"][0]] * 2):
            with self.subTest(checks=checks), self.assertRaises(editorial.Rejected):
                self.validate({"findings": [], "checks": checks})

    def test_each_quote_must_be_a_meaningful_verbatim_part_of_one_prose_passage(self):
        for quote in ("worker", "A worker reads the pinned checkout", "contributors. The queue records the request."):
            with self.subTest(quote=quote), self.assertRaises(editorial.Rejected):
                changed = deepcopy(APPROVAL)
                changed["checks"][0]["passage"] = quote
                self.validate(changed)

    def test_source_criterion_requires_an_exact_eligible_source_id(self):
        for source_id in (None, "worker.py:1-5", [SOURCE_ID]):
            with self.subTest(source_id=source_id), self.assertRaises(editorial.Rejected):
                changed = deepcopy(APPROVAL)
                changed["checks"][0]["evidenceId"] = source_id
                self.validate(changed)


class OpeningRevisionTests(unittest.TestCase):
    def setUp(self):
        self.opening = {"title": "A guide from your source code", "subtitle": "How the repository tour is made",
                        "introduction": PASSAGES}

    def test_accepts_a_full_plain_prose_replacement(self):
        self.assertEqual(editorial.opening_revision(self.opening), self.opening)

    def test_rejects_partial_or_formatted_replacement(self):
        for key, value in (("title", "# Guide"), ("subtitle", "[Visit](https://example.org)"),
                           ("introduction", PASSAGES[:1]), ("introduction", [PASSAGES[0], "Read `worker`."]),
                           ("introduction", [PASSAGES[0], "Read the *format* first."])):
            with self.subTest(field=key, value=value), self.assertRaises(editorial.Rejected):
                editorial.opening_revision({**self.opening, key: value})


if __name__ == "__main__":
    unittest.main()
