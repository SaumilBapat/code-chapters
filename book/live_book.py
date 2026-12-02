"""Write and revise a repository book incrementally from an audited native snapshot."""

import argparse
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from uuid import uuid4

import live_editorial as editorial
from live_provider import MiniMax, ProviderError
from repository_evidence import RepositoryEvidence


ALGORITHM = "live-book-v17"
SIGNED_ALGORITHMS = frozenset({ALGORITHM, "live-book-v16"})
LEGACY_REVIEW_ALGORITHM = "live-book-v15"
TEXT_MODEL = "MiniMax-M3.1-Flash"
IMAGE_MODEL = "MiniMax-H3-Image"
MAX_REQUESTS = 32
MAX_ASSET_BYTES = 8 * 1024 * 1024
PUBLIC_LIMIT = 8 * 1024 * 1024
PUBLIC_CURSOR_FIELDS = ("runId", "revision", "updatedAt", "status")
PRIVATE_LIMIT = 32 * 1024 * 1024
BOOK_CHAPTER_BYTES = 7_500_000
MAX_SINGLE_CHAPTER_BYTES = 200_000
MAX_ARCHITECTURE_REVIEW_PASSES = 4
MAX_SIGNOFF_MAP_REVISIONS = 8
MAX_SIGNOFF_REVISIONS = 6
MAX_OUTLINE_REPLANS = 4
MAX_GUIDE_REVIEWS = 6
WHOLE_GUIDE_TEXT_BUDGET = 300_000
MAX_CHAPTER_REPAIR_PASSES = 30
READER_CITATION_NOTE = "The automated reader and judge could not identify a passage supporting the reader's answer."


class Paused(RuntimeError):
    """A completed checkpoint can be resumed with another invocation."""


class WorkSlice(Paused):
    """The worker can continue this checkpoint without consuming a failure retry."""


class DraftRejected(Paused):
    """The model exhausted the corrections available for its current draft."""


class BadJson(ValueError):
    def __init__(self, message, draft):
        super().__init__(message)
        self.draft = draft


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def content_hash(value):
    return hashlib.sha256(encode(value)).hexdigest()


def opening_content(book):
    return {key: book[key] for key in ("title", "subtitle", "introduction", "cover") if key in book}


def chapter_content(chapter):
    return {key: value for key, value in chapter.items() if key not in ("revision", "status")}


def proof_passages(value):
    if isinstance(value, list):
        for part in value:
            yield from proof_passages(part)
    elif isinstance(value, dict):
        for key, part in value.items():
            if key in ("introduction", "summary", "opener", "text", "items", "question",
                       "explanation", "outcome", "answer", "recap", "caption"):
                yield from proof_passages(part)
            elif key in ("sections", "blocks", "steps", "nodes", "edges", "definitions", "cover", "illustration"):
                yield from proof_passages(part)
    elif isinstance(value, str):
        yield value


def source_records(value):
    if isinstance(value, list):
        for part in value:
            yield from source_records(part)
    elif isinstance(value, dict):
        if {"excerpt", "path", "startLine", "endLine"} <= value.keys():
            yield value
        for part in value.values():
            yield from source_records(part)


def edition_digest(book):
    identity = [book[key] for key in ("runId", "sourceRepository", "sourceCommit", "snapshotSha256")]
    return content_hash([identity, opening_content(book), [chapter_content(row) for row in book["chapters"]]])


def outline_digest(brief, architecture):
    # Opening prose is reviewed on its own and again as part of the whole guide.
    return content_hash([[brief[key] for key in ("premise", "glossary", "chapters")], architecture])


def has_exposition_approval(unit, digest, chapters, *, outline=False):
    approval = unit.get("approval", {})
    if unit.get("pending") or approval.get("sha256") != digest:
        return False
    try:
        editorial.exposition_review({"decision": "approve", "findings": [], "checks": approval.get("checks")},
                                    [chapter["id"] for chapter in chapters], outline=outline)
    except editorial.Rejected:
        return False
    return True


def reader_journey(book, brief, architecture, position):
    chapters = book["chapters"]
    journey = {"chapterNumber": position + 1, "chapterCount": len(chapters)}
    if architecture:
        journey["mapPartIds"] = brief["chapters"][position]["mapPartIds"]
    elif brief.get("example"):
        journey["bookExample"] = brief["example"]
    if position:
        previous = chapters[position - 1]
        journey["previous"] = {"question": previous["question"], "result": previous.get("recap")}
    if position + 1 < len(chapters):
        following = chapters[position + 1]
        journey["next"] = {"question": following["question"], "goal": following["summary"]}
    return journey


def signoff_requirements(chapter):
    if chapter is None:
        return {"purpose": False, "payoff": False, "scope": True}
    required = {"job": False, "mechanism": True, "source": True, "continuity": False}
    if any(block["type"] == "diagram" for section in chapter["sections"] for block in section["blocks"]):
        required["visual"] = True
    return required


def signoff_reading_context(book, state, position):
    if position is None:
        return None, {"firstChapter": book["chapters"][0]["question"]}
    return book["introduction"], reader_journey(book, state["brief"], state["architectureMap"], position)


def signoff_passages(candidate, chapter):
    return list(proof_passages(candidate)) if chapter is not None else candidate["introduction"]


def valid_signoff_receipt(unit, candidate, chapter, context_sha, evidence):
    receipt = unit.get("approval", {})
    if (unit.get("findings") or receipt.get("contentSha256") != content_hash(candidate)
            or receipt.get("contextSha256") != context_sha):
        return False
    try:
        editorial.signoff({"findings": [], "checks": receipt.get("checks")}, signoff_requirements(chapter),
                          signoff_passages(candidate, chapter), evidence)
    except editorial.Rejected:
        return False
    return True


def signed_edition(book, state):
    approval = book.get("editionSignoff", {})
    reviews = state.get("signoff", {}).get("units", {})
    chapters = book["chapters"]
    if (not chapters or approval.get("sha256") != edition_digest(book)
            or approval.get("chaptersChecked") != len(chapters)):
        return False
    if book.get("algorithm") == ALGORITHM:
        reviews_of_whole = state.get("exposition", {})
        if not has_exposition_approval(reviews_of_whole.get("outline", {}),
                                       outline_digest(state["brief"], state["architectureMap"]),
                                       chapters, outline=True):
            return False
        if not has_exposition_approval(reviews_of_whole.get("guide", {}), edition_digest(book), chapters):
            return False
    for position in [None, *range(len(chapters))]:
        chapter = chapters[position] if position is not None else None
        key = "chapter:" + chapter["id"] if chapter is not None else "opening"
        candidate = chapter_content(chapter) if chapter is not None else opening_content(book)
        opening, context = signoff_reading_context(book, state, position)
        context_sha = content_hash([opening, context, state["architectureMap"]])
        if not valid_signoff_receipt(reviews.get(key, {}), candidate, chapter, context_sha, state["evidence"]):
            return False
    return True


def atomic(path, data, mode=0o644):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".pending-", delete=False) as out:
        staged = Path(out.name)
        try:
            os.fchmod(out.fileno(), mode)
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
            os.replace(staged, path)
        finally:
            staged.unlink(missing_ok=True)


def context_evidence(payload, evidence):
    """Limit a model's references to anchors included in its current writing context."""
    ids = set()

    def collect(item):
        if isinstance(item, dict):
            key = item.get("id")
            if isinstance(key, str) and key in evidence and "excerpt" in item:
                ids.add(key)
            for part in item.values():
                collect(part)
        elif isinstance(item, list):
            for part in item:
                collect(part)

    collect(payload)
    return {key: evidence[key] for key in ids}


def review_chapters(chapters):
    """Send the complete teaching text and each exact excerpt once."""
    sources = {}

    def compact(item):
        if isinstance(item, list):
            return [compact(row) for row in item]
        if not isinstance(item, dict):
            return item
        if "excerpt" in item and "path" in item and "id" in item:
            key = item["id"]
            sources[key] = {field: item[field] for field in ("path", "startLine", "endLine", "excerpt")}
            return {field: value for field, value in item.items() if field not in ("excerpt", "sha256", "url")}
        return {key: compact(value) for key, value in item.items()
                if key not in ("src", "url") and (key != "code" or "source" not in item)}

    result = []
    for chapter in chapters:
        for source in chapter["evidence"]:
            compact(source)
        result.append(compact({key: chapter[key] for key in ("id", "title", "question", "depth", "sections")}))
    return result, sources


def whole_guide_candidate(book):
    chapters, _ = review_chapters(book["chapters"])
    for chapter, original in zip(chapters, book["chapters"]):
        chapter.update(summary=original["summary"], recap=original["recap"])
    if len(encode(chapters)) > WHOLE_GUIDE_TEXT_BUDGET:
        # Individual sign-off still reviews every passage. The whole-book pass needs
        # the topics, transitions, and representative teaching text from every section.
        def excerpt(text, limit):
            return text.encode()[:limit].decode(errors="ignore")

        for chapter in chapters:
            for field, limit in (("title", 180), ("question", 260), ("summary", 260), ("recap", 300)):
                chapter[field] = excerpt(chapter[field], limit)
            chapter["sections"] = [
                {"title": excerpt(section["title"], 160), "teachingSample": [
                    excerpt(text, 140) for text in list(proof_passages(section))[:2]
                ]} for section in chapter["sections"]
            ]
        scope = "Each section is represented by its heading and a prose sample."
    else:
        scope = "Full chapter prose with source excerpts omitted."
    return {**opening_content(book), "chapters": chapters, "readingScope": scope}


def lesson_passages(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            if key not in ("url", "sha256", "id", "evidenceIds", "path", "src"):
                yield from lesson_passages(item)
    elif isinstance(value, list):
        for item in value:
            yield from lesson_passages(item)


def trace_evidence_ids(plan):
    return list(dict.fromkeys([
        *(step["evidenceId"] for step in plan["steps"] if step["evidenceId"]),
        *plan["challenge"]["evidenceIds"],
    ]))


def architecture_evidence_ids(architecture):
    rows = [*architecture["connections"], *architecture["boxes"], architecture]
    return list(dict.fromkeys(key for row in rows for key in row.get("evidenceIds", [])))


def overview_diagram(architecture, *, include_branches=False):
    if len(architecture["boxes"]) < 2 or not architecture["connections"]:
        return None
    boxes = architecture["boxes"]
    connections = architecture["connections"]
    if not include_branches and (route := architecture.get("mainRoute")):
        boxes_by_id = {box["id"]: box for box in boxes}
        connections_by_pair = {(edge["from"], edge["to"]): edge for edge in connections}
        boxes = [boxes_by_id[key] for key in route]
        connections = [connections_by_pair[pair] for pair in zip(route, route[1:])]
    return {
        "type": "diagram", "title": "How the main pieces fit together",
        "nodes": [{"id": box["id"], "label": box["title"]} for box in boxes],
        "edges": [{"from": edge["from"], "to": edge["to"], "label": edge["handoff"]}
                  for edge in connections],
        "evidenceIds": architecture_evidence_ids({"boxes": boxes, "connections": connections})[:8],
    }


def recent_research(batches, max_bytes=60_000):
    retained = []
    used = 0
    for batch in reversed(batches):
        size = len(encode(batch))
        if used + size > max_bytes:
            break
        retained.append(batch)
        used += size
    return retained[::-1]


class Run:
    def __init__(self, bundle, root, provider, max_calls, pilot=False, new_run=False, reader_feedback=None,
                 review_existing=False, repair_existing=False):
        self.repo = RepositoryEvidence(bundle)
        coordinate = self.repo.meta["repo"]
        expected_url = f"https://github.com/{coordinate}"
        if (not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", coordinate)
                or self.repo.meta.get("sourceUrl", "").rstrip("/").lower() != expected_url.lower()):
            raise ValueError("Live book requires a pinned public GitHub snapshot bundle")
        self.key = coordinate.lower().encode("utf-8").hex()
        self.folder = root / self.key
        self.provider = provider
        self.max_calls = max_calls
        self.pilot = pilot
        self.new_run = new_run
        self.reader_feedback = reader_feedback
        self.review_existing = review_existing
        self.repair_existing = repair_existing
        self.calls = 0
        self.evidence = {}
        self.checkpoint_path = self.folder / "checkpoint.json"
        self.public_path = self.folder / "book.json"

    @property
    def book(self):
        return self.state["book"]

    @property
    def architecture(self):
        return self.state.get("architectureMap")

    @property
    def requires_signoff(self):
        return self.book.get("algorithm") in SIGNED_ALGORITHMS

    @property
    def requires_exposition(self):
        return self.book.get("algorithm") == ALGORITHM

    def load(self):
        state = json.loads(self.checkpoint_path.read_bytes()) if self.checkpoint_path.exists() and not self.new_run else None
        if state:
            if state["book"]["sourceCommit"] != self.repo.meta["commit"] or state["book"]["snapshotSha256"] != self.repo.meta["snapshotSha256"]:
                raise ValueError("This live book directory belongs to a different pinned snapshot")
            if state["book"]["schema"] != "code-crawl-live-book-v1":
                raise ValueError("Unsupported live book checkpoint")
            self.state = state
        else:
            self.state = {
                "brief": None, "planResearch": [], "chapterResearch": {}, "data": {},
                "editor": None, "edits": [], "artDone": [], "decisions": [],
                "book": {
                    "schema": "code-crawl-live-book-v1", "runId": uuid4().hex, "revision": 0,
                    "algorithm": ALGORITHM, "sourceRepository": self.repo.meta["repo"],
                    "sourceCommit": self.repo.meta["commit"], "snapshotSha256": self.repo.meta["snapshotSha256"],
                    "model": TEXT_MODEL, "imageModel": IMAGE_MODEL,
                    "title": self.repo.meta["name"], "introduction": [], "chapters": [], "history": [],
                    "status": "running",
                },
            }
        self.evidence = self.state.setdefault("evidence", {})
        self.public_cursor = {}
        if self.requires_signoff:
            try:
                with self.public_path.open("rb") as file:
                    raw = file.read(PUBLIC_LIMIT + 1)
                previous = json.loads(raw) if len(raw) <= PUBLIC_LIMIT else None
            except (FileNotFoundError, UnicodeError, ValueError):
                previous = None
            if isinstance(previous, dict):
                self.public_cursor = {key: previous.get(key) for key in PUBLIC_CURSOR_FIELDS}

    def next_public_cursor(self):
        revision = self.book["revision"]
        updated = datetime.fromisoformat(now())
        for previous in (self.book, self.public_cursor):
            prior_revision = previous.get("revision")
            if type(prior_revision) is int:
                revision = max(revision, prior_revision)
            try:
                prior_time = datetime.fromisoformat(previous.get("updatedAt"))
                if prior_time.tzinfo is not None:
                    # The browser compares times at millisecond precision across run IDs.
                    updated = max(updated, prior_time + timedelta(milliseconds=1))
            except (TypeError, ValueError, OverflowError):
                continue
        return revision + 1, updated.isoformat()

    def snapshot(self, label, detail, *, status="running", resume_reason=None):
        self.book.pop("resumeReason", None)
        if resume_reason is not None:
            self.book["resumeReason"] = resume_reason
        revision, updated = (self.next_public_cursor() if self.requires_signoff else (self.book["revision"] + 1, now()))
        self.book.update(revision=revision, status=status, updatedAt=updated)
        event = {"label": label, "detail": detail, "at": self.book["updatedAt"]}
        self.book["activity"] = event
        self.book["history"] = [event] + self.book["history"][:35]
        public = encode(self.public_book()) + b"\n"
        private = encode(self.state) + b"\n"
        if len(public) > PUBLIC_LIMIT or len(private) > PRIVATE_LIMIT:
            raise ValueError("Live book exceeds the document byte limit")
        # Checkpoint first; after interruption the next writer republishes the newer revision.
        atomic(self.checkpoint_path, private, mode=0o600)
        atomic(self.public_path, public)
        print(f'{self.book["revision"]:03d} {status} {label} | {detail}', flush=True)

    def public_book(self):
        if not self.requires_signoff:
            return self.book
        if self.book["status"] == "complete":
            if not signed_edition(self.book, self.state):
                raise ValueError("A new edition cannot be published without current sign-off")
            return self.book
        return {key: value for key, value in self.book.items() if key not in ("editionSignoff", "editorialReview")}

    def progress_digest(self):
        work = {key: value for key, value in self.state.items() if key not in ("book", "decisions")}
        chapters = [{key: value for key, value in chapter.items() if key not in ("status", "readerReview")}
                    for chapter in self.book["chapters"]]
        return hashlib.sha256(encode([work, chapters, self.book["introduction"]])).digest()

    def register(self, record):
        if record and all(key in record for key in ("id", "excerpt", "path", "line", "endLine")):
            self.evidence[record["id"]] = record
            return {"id": record["id"], "path": record["path"], "start": record["line"],
                    "end": record["endLine"], "excerpt": record["excerpt"]}
        return None

    def primer(self):
        packet = self.repo.context()

        def simplify(item):
            if isinstance(item, list):
                return [simplify(row) for row in item]
            if isinstance(item, dict):
                anchor = self.register(item)
                if anchor:
                    return anchor
                return {key: simplify(value) for key, value in item.items()
                        if key not in ("range", "counts", "rollup", "scopeKey", "fileKey", "sha256")}
            return item

        return simplify({
            "repository": packet["repository"], "coverage": packet["coverage"],
            "areas": [{"name": item.get("label", item.get("name")), "path": item.get("path"), "kind": item.get("kind")}
                      for item in packet["areas"]],
            "roles": packet["roles"], "documentation": packet["documentation"][:10],
            "manifestEntrypoints": packet["manifestEntrypoints"], "examples": packet["documentedExamples"][:5],
            "linkedSources": packet["referencedSources"][:6], "entrypoints": packet["entrypoints"][:6],
            "declarations": packet["operations"][:8], "relatedOperations": packet["relatedOperations"],
            "declaredRelationships": packet["relationships"][:5],
        })

    def find(self, query):
        needle = query.casefold()
        words = re.findall(r"[\w.-]+", needle)[:8]
        hits = []
        for symbol in self.repo.symbols:
            name = str(symbol.get("name", ""))
            path = symbol["file"]
            subject = f"{name} {path}".casefold()
            rank = 8 * (needle in name.casefold()) + 4 * (needle in subject) + sum(word in subject for word in words)
            if rank:
                hits.append((-rank, path, symbol["line"], name))
        for path in self.repo.files:
            rank = 5 * (needle in path.casefold()) + sum(word in path.casefold() for word in words)
            if rank:
                hits.append((-rank, path, 1, ""))
        return [{"path": path, "line": line, "symbol": name}
                for _, path, line, name in sorted(set(hits))[:16]]

    def grep(self, query, prefix):
        needle = query.casefold()
        budget = 12 * 1024 * 1024
        matches = []
        for path, record in self.repo.files.items():
            size = record.get("size", 0)
            if not path.startswith(prefix) or not record.get("sha256") or size > 512 * 1024:
                continue
            budget -= size
            if budget < 0:
                break
            lines = self.repo.source_lines(path)
            for index, line in enumerate(lines or (), 1):
                if needle in line.casefold():
                    matches.append({"path": path, "line": index, "match": line.strip()[:250]})
                    if len(matches) == 16:
                        return matches
        return matches

    def research(self, requests, past, scope):
        remaining = MAX_REQUESTS - sum(len(batch) for batch in past)
        if not remaining:
            raise editorial.Rejected("This task has reached its evidence request limit; write from available evidence")
        results = []
        labels = []
        already_requested = {encode(row["request"]) for batch in past for row in batch}
        for request in editorial.items(requests, 1, 6)[:remaining]:
            op = request.get("op")
            if op == "read":
                path = editorial.string(request.get("path"), 512)
                start = request.get("start", 1)
                if type(start) is not int or start < 1:
                    raise editorial.Rejected("Invalid indexed source range")
                end = request.get("end", start + 39)
                if type(end) is not int or end < start:
                    raise editorial.Rejected("Invalid indexed source range")
                end = min(end, start + 59)
                request = {"op": op, "path": path, "start": start, "end": end}
                lines = self.repo.source_lines(path)
                # Clip a reader's window at EOF. Excerpts must still match the audited bytes.
                if lines and start <= len(lines):
                    stop = min(end, len(lines))
                    record = None
                    while stop >= start and not record:
                        record = self.repo.anchor(path, start, stop)
                        stop -= 1
                    result = self.register(record)
                else:
                    result = None
                labels.append(path.split("/")[-1])
            elif op == "find":
                query = editorial.string(request.get("query"), 160)
                request = {"op": op, "query": query}
                result = self.find(query)
                labels.append("source index")
            elif op == "grep":
                query = editorial.string(request.get("query"), 160)
                prefix = request.get("prefix") or ""
                if not isinstance(prefix, str) or len(prefix) > 350 or prefix.startswith("/") or ".." in prefix.split("/"):
                    raise editorial.Rejected("Invalid repository search prefix")
                request = {"op": op, "query": query, "prefix": prefix}
                result = self.grep(query, prefix)
                labels.append("source search")
            elif op == "neighbors":
                path = editorial.string(request.get("path"), 512)
                symbol = request.get("symbol")
                if symbol is not None:
                    symbol = editorial.string(symbol, 160)
                request = {"op": op, "path": path, "symbol": symbol}
                result = self.repo.neighbors(path, symbol)
                labels.append(path.split("/")[-1] + " references")
            else:
                raise editorial.Rejected("Unknown research operation")
            if encode(request) not in already_requested:
                results.append({"request": request, "result": result})
                already_requested.add(encode(request))
        if not results:
            raise editorial.Rejected("Those requests were already answered; use their results or choose different evidence")
        past.append(results)
        self.snapshot("Reading source", f'{scope} · {", ".join(dict.fromkeys(labels))}')

    def ask(self, purpose, payload, *, max_tokens):
        if self.calls >= self.max_calls:
            raise WorkSlice("Saved progress for the next writing session")
        text = purpose + "\n\nThe bounded repository data and current book context follow.\n" + encode(payload).decode()
        if len(text.encode()) > 900_000:
            raise Paused("Writing context exceeded the request budget")
        self.calls += 1
        response = self.provider.complete(editorial.WRITER, text, max_tokens=max_tokens).strip()
        # Some model responses wrap the single object despite the prompt.
        response = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", response)
        try:
            result = json.loads(response)
        except json.JSONDecodeError as exc:
            raise BadJson(str(exc), response[:16_000]) from exc
        if not isinstance(result, dict):
            raise editorial.Rejected("Expected one JSON object")
        return result

    def draft(self, purpose, payload, past, scope, accept, max_tokens, *, rounds=MAX_REQUESTS + 3):
        correction = ""
        rejected_json = None
        rejected_candidate = None
        recent_corrections = []
        for _ in range(rounds):
            candidate_json = None
            try:
                context = dict(payload, research=past, correction=correction,
                               remainingSourceRequests=MAX_REQUESTS - sum(len(batch) for batch in past))
                if rejected_json is not None:
                    context["repairThisInvalidJson"] = rejected_json
                if rejected_candidate is not None:
                    context["repairThisCandidate"] = rejected_candidate
                if recent_corrections:
                    context["keepTheseChecksInMind"] = recent_corrections
                response = self.ask(purpose, context, max_tokens=max_tokens)
                if "requests" in response:
                    self.research(response["requests"], past, scope)
                    correction = ""
                    rejected_json = None
                    rejected_candidate = None
                else:
                    if self.requires_exposition:
                        encoded = encode(response)
                        if len(encoded) <= 16_000:
                            candidate_json = encoded
                    return accept(response)
            except (BadJson, editorial.Rejected, AttributeError, TypeError) as exc:
                correction = str(exc)[:400]
                rejected_json = exc.draft if isinstance(exc, BadJson) else None
                if self.requires_exposition:
                    recent_corrections = list(dict.fromkeys([correction, *recent_corrections]))[:3]
                    rejected_candidate = json.loads(candidate_json) if candidate_json is not None else None
                self.state["decisions"].append({"action": "correct-structure", "scope": scope, "reason": correction})
                self.snapshot("Checking the draft", f'{scope} · repairing an incomplete document or unsupported reference')
        raise DraftRejected(f"Document could not pass the writing checks for {scope}")

    def map_architecture(self, primer):
        approval = self.state.get("architectureApproval", {})
        if self.architecture and approval.get("mapSha256") == hashlib.sha256(encode(self.architecture)).hexdigest():
            return
        # Earlier checkpoints could mark an unchecked map approved. Only a receipt
        # for the exact map can skip this stage, even when resuming before the outline.
        self.state.pop("architectureApproval", None)
        if self.state.pop("architectureReviewed", False):
            self.state.pop("architectureReviewPasses", None)
        limit = MAX_SIGNOFF_MAP_REVISIONS if self.requires_signoff else MAX_ARCHITECTURE_REVIEW_PASSES
        while True:
            pass_count = self.state.get("architectureReviewPasses", 0)
            if pass_count >= limit:
                raise DraftRejected(f"Architecture map still has source findings after {pass_count} reviews")
            findings = self.state.get("architectureFindings", [])
            if not self.architecture or findings:
                self.draft_architecture(primer, findings)

            architecture = self.architecture
            targets = [
                *(f'box:{box["id"]}' for box in architecture["boxes"]),
                *(f'edge:{edge["from"]}->{edge["to"]}' for edge in architecture["connections"]),
            ]
            payload = {"repositoryMap": primer, **self.architecture_context(), "reviewTargets": targets}
            past = self.state.setdefault("architectureReviewResearch", [])

            def validate_review(value):
                issues = editorial.map_review(value, architecture, context_evidence([payload, past], self.evidence))
                checks = [{field: row[field] for field in ("target", "evidenceId", "explanation")}
                          for row in value["checks"]] if not issues else []
                return issues, checks

            self.snapshot("Checking the architecture map", "Comparing each responsibility and handoff with pinned source")
            findings, checks = self.draft(
                editorial.RESEARCH + "\n" + editorial.MAP_REVIEW_FORMAT, payload, past, "Architecture map review",
                validate_review, 9000,
            )
            self.state["architectureReviewPasses"] = pass_count + 1
            if findings:
                self.state["architectureFindings"] = findings
                self.snapshot("Architecture map needs revision", f"{len(findings)} findings remain before outlining")
            else:
                self.state["architectureReviewed"] = True
                self.state["architectureApproval"] = {
                    "mapSha256": hashlib.sha256(encode(architecture)).hexdigest(),
                    "checks": checks,
                }
                for field in ("architectureResearch", "architectureReviewResearch", "architectureFindings"):
                    self.state.pop(field, None)
                count = len(self.architecture["boxes"])
                self.snapshot("Architecture map ready", f"{count} source-backed parts guide the outline")
                return

    def draft_architecture(self, primer, findings):
        payload = {"repositoryMap": primer}
        if findings:
            self.snapshot("Revising the architecture map", "Resolving source findings before planning the book")
            payload.update(self.architecture_context(), earlierMapFindings=findings,
                           mapReviewResearch=recent_research(self.state.get("architectureReviewResearch", [])))
        else:
            self.snapshot("Mapping the codebase", "Identifying what it does and how its main parts interact")
        past = self.state.setdefault("architectureResearch", [])
        self.state["architectureMap"] = self.draft(
            editorial.RESEARCH + "\n" + editorial.MAP_FORMAT, payload, past, "Architecture map",
            lambda value: editorial.architecture_map(value, context_evidence([payload, past], self.evidence)), 7200,
        )
        self.state.pop("architectureFindings", None)
        self.snapshot("Architecture map drafted", "Saved for a separate check against the code")

    def architecture_context(self):
        if not self.architecture:
            return {}
        keys = dict.fromkeys([
            *architecture_evidence_ids(self.architecture),
            *(row["evidenceId"] for row in self.state.get("architectureApproval", {}).get("checks", [])),
        ])
        return {
            "architectureMap": self.architecture,
            "architectureSources": [self.register(self.evidence[key]) for key in keys],
        }

    def plan(self, primer, *, revision=None):
        payload = {"repositoryMap": primer, **self.architecture_context()}
        past = self.state["planResearch"]
        if revision is None:
            self.snapshot("Planning the book", "Organizing the overview and deeper chapters around the code")
        else:
            payload.update(priorOutline=self.state["brief"], priorFindings=revision["pending"]["findings"],
                           earlierOutlineResearch=recent_research(past))
            past = revision.setdefault("planResearch", [])
            self.snapshot("Replanning the book", "Revising the reading order and chapter questions")

        def validate(value):
            brief = editorial.outline(value, self.architecture)
            if revision is not None and brief == self.state["brief"]:
                raise editorial.Rejected("Revise the previous outline to address the specific findings")
            return brief

        brief = self.draft(editorial.RESEARCH + "\n" + editorial.PLAN_FORMAT, payload,
                           past, "Book outline", validate, 24000)
        if revision is not None:
            revision["replans"] = revision.get("replans", 0) + 1
            revision["priorFindings"] = revision.pop("pending")["findings"]
            revision.pop("planResearch", None)
            self.state.update(planResearch=past, chapterResearch={}, data={}, artDone=[])
            for key in ("signoff", "signoffEdits", "guideEdits", "illustrations"):
                self.state.pop(key, None)
            self.state["exposition"].pop("guide", None)
            for key in ("cover", "editorialReview", "editionSignoff"):
                self.book.pop(key, None)
        self.state["brief"] = brief
        for key in ("title", "subtitle", "introduction"):
            self.book[key] = brief[key]
        self.book["chapters"] = [
            {**{key: item[key] for key in ("id", "title", "question", "summary", "depth")},
             "status": "planned", "revision": 0}
            for item in brief["chapters"]
        ]
        if brief["cover"]:
            self.book["cover"] = self.image_status(brief["cover"], "planned")
        self.snapshot("Outline ready", f'{len(self.book["chapters"])} planned chapters and an opening are available')

    def review_outline(self, primer):
        unit = self.state.setdefault("exposition", {}).setdefault("outline", {})
        replanned = False
        while True:
            if unit.get("pending"):
                if unit.get("replans", 0) >= MAX_OUTLINE_REPLANS:
                    raise DraftRejected("The editorial review still has unresolved outline findings")
                self.plan(primer, revision=unit)
                replanned = True
            brief = self.state["brief"]
            digest = outline_digest(brief, self.architecture)
            if has_exposition_approval(unit, digest, brief["chapters"], outline=True):
                return replanned
            unit.pop("approval", None)
            payload = {"candidate": brief, "priorFindings": unit.get("priorFindings", []),
                       **self.architecture_context()}
            self.snapshot("Reviewing the book outline", "Checking purpose, chapter questions, and reading order")
            result = self.draft(editorial.RESEARCH + "\n" + editorial.OUTLINE_REVIEW_FORMAT, payload,
                                unit.setdefault("research", []), "Whole outline review",
                                lambda value: editorial.exposition_review(
                                    value, [chapter["id"] for chapter in brief["chapters"]], outline=True), 6500)
            unit.pop("research", None)
            if result["decision"] == "approve":
                unit["approval"] = {"sha256": digest, "checks": result["checks"]}
                self.snapshot("Outline approved", "The chapter questions build understanding of the system")
                return replanned
            unit["pending"] = result
            self.snapshot("Outline changes requested", "The editor returned the chapter plan to the writer")

    def reader_journey(self, position):
        """Give each writing pass its place in the book and neighboring reader questions."""
        return reader_journey(self.book, self.state["brief"], self.architecture, position)

    def plan_lesson(self, position, primer, exercise_issue=None, repair_attempt=None):
        brief = self.state["brief"]
        assignment = brief["chapters"][position]
        key, title = assignment["id"], assignment["title"]
        plans = self.state.setdefault("lessonPlans", {})
        if key in plans and exercise_issue is None:
            return plans[key]
        self.snapshot("Tracing an example in the source", title)
        past = self.state.setdefault("lessonResearch", {}).setdefault(key, [])
        payload = {
            "assignment": assignment, "mainBookExample": brief["example"], "repositoryMap": primer,
            "readerJourney": self.reader_journey(position),
            "outlineResearch": recent_research(self.state["planResearch"]),
            "currentChapterSources": self.book["chapters"][position].get("evidence", []),
        }
        if exercise_issue is not None:
            payload["exerciseCorrection"] = {"previousPlan": plans[key], "finding": exercise_issue,
                                             "instruction": "Fix the exercise from pinned source. Keep its question if sound."}
            payload["previousTraceExcerpts"] = [self.register(self.evidence[item]) for item in trace_evidence_ids(plans[key])]
        plans[key] = self.draft(editorial.RESEARCH + "\n" + editorial.LESSON_PLAN_FORMAT, payload, past, title,
                                lambda value: editorial.lesson_plan(value, context_evidence([payload, past], self.evidence)),
                                4200)
        self.state["lessonResearch"].pop(key)
        if exercise_issue is not None:
            self.state.setdefault("lessonPlanRepairs", {})[key] = exercise_issue
            check = self.state["lessonChecks"][key]
            check.pop("judgment", None)
            check.pop("issues", None)
            if repair_attempt is not None:
                repair_attempt["exerciseDone"] = True
        self.prune_evidence(primer)
        self.snapshot("Example and reader exercise traced", title)
        return plans[key]

    def prune_evidence(self, primer):
        # Keep source that can still be referenced by a plan, a published lesson, or an active task.
        used = context_evidence([
            primer, self.architecture_context(), self.state["planResearch"], list(self.state["chapterResearch"].values()),
            list(self.state.get("lessonResearch", {}).values()),
        ], self.evidence)
        for plan in self.state.get("lessonPlans", {}).values():
            used.update({key: self.evidence[key] for key in trace_evidence_ids(plan)})
        for chapter in self.book["chapters"]:
            used.update({record["id"]: self.evidence[record["id"]] for record in chapter.get("evidence", [])})
        for unit in self.state.get("signoff", {}).get("units", {}).values():
            used.update(context_evidence(unit.get("research", []), self.evidence))
            for check in unit.get("approval", {}).get("checks", []):
                if key := check.get("evidenceId"):
                    used[key] = self.evidence[key]
        for key in self.evidence.keys() - used.keys():
            del self.evidence[key]

    def check_chapter_presentation(self, chapter, position):
        excerpts = []
        for section in chapter["sections"]:
            for block in section["blocks"]:
                if block["type"] == "source":
                    excerpts.append(block)
                elif block["type"] == "walkthrough":
                    excerpts.extend(step["source"] for step in block["steps"] if "code" in step)
        if any(row["endLine"] - row["startLine"] >= 24 for row in excerpts):
            raise editorial.Rejected("Show code in small windows of at most 24 lines")
        overview = position == 0 and len(self.book["chapters"]) > 1
        if overview and len(excerpts) > 2:
            raise editorial.Rejected("Use at most two short code windows in the overview")
        if not self.requires_signoff:
            return
        if any(editorial.MARKDOWN_LINK.search(text) or editorial.LITERAL_CITATION.search(text)
               for text in proof_passages(chapter)):
            raise editorial.Rejected("Remove visible citation placeholders and links. Keep evidence IDs in structured citation fields.")
        if position == 0:
            first = chapter["sections"][0]["blocks"]
            diagram = overview_diagram(self.architecture, include_branches=self.requires_exposition)
            if first[0]["type"] != "paragraph" or (diagram is not None and first[1:2] != [diagram]):
                raise editorial.Rejected("Keep the plain introduction and reviewed map at the top of the overview")
            if diagram and sum(block["type"] == "diagram" for section in chapter["sections"]
                               for block in section["blocks"]) != 1:
                raise editorial.Rejected("Use the reviewed map as the overview's only diagram")
        ranges = sorted((row["path"], row["startLine"], row["endLine"]) for row in excerpts)
        if any(path == previous_path and start <= previous_end
               for (previous_path, _, previous_end), (path, start, _) in zip(ranges, ranges[1:])):
            raise editorial.Rejected("Show distinct code windows without repeating the same lines")
        word_limit = 550 if overview else 1000
        word_count = sum(len(text.split()) for text in proof_passages(chapter))
        if word_count > word_limit:
            raise editorial.Rejected(f"This chapter has {word_count} teaching words. Shorten it below {word_limit} words.")

    def resolve_excerpt_windows(self, value, evidence):
        for section in editorial.items(value.get("sections"), 1, 8):
            blocks = section.get("blocks")
            if not isinstance(blocks, list) or not 1 <= len(blocks) <= 14:
                raise editorial.Rejected("Each section needs 1 to 14 blocks. Group related points or remove repeated blocks.")
            for block in blocks:
                if block.get("type") == "source":
                    windows = [block]
                elif block.get("type") == "walkthrough":
                    windows = editorial.items(block.get("steps"), 2, 9)
                else:
                    continue
                for window in windows:
                    key = window.get("evidenceId")
                    if key is None:
                        continue
                    if not isinstance(key, str) or key not in evidence:
                        raise editorial.Rejected("Choose an excerpt from supplied source evidence")
                    source = evidence[key]
                    start = window.get("startLine", source["line"])
                    end = window.get("endLine", source["endLine"])
                    if (type(start) is not int or type(end) is not int or
                            not source["line"] <= start <= end <= source["endLine"] or end - start >= 24):
                        raise editorial.Rejected(
                            f"Choose startLine and endLine for at most 24 lines within {key}, "
                            f"{source['path']} lines {source['line']}–{source['endLine']}"
                        )
                    if start == source["line"] and end == source["endLine"]:
                        continue
                    anchor = self.repo.anchor(source["path"], start, end)
                    if not anchor:
                        raise editorial.Rejected("The selected source range could not be verified")
                    self.register(anchor)
                    window["evidenceId"] = anchor["id"]
                    evidence[anchor["id"]] = anchor

    def write(self, chapter, position, primer, issues=None, edit_log="edits"):
        key, title = chapter["id"], chapter["title"]
        chapter["status"] = "revising" if chapter.get("sections") else "writing"
        verb = "Revising" if chapter["status"] == "revising" else "Writing"
        brief = self.state["brief"]
        past = self.state["chapterResearch"].setdefault(key, [])
        prior = self.state["data"]
        prior_ids = [item["id"] for item in brief["chapters"][:position] if item["id"] in prior]
        available = {name: prior[name] for name in prior_ids[-8:]}
        recap = {
            "premise": brief["premise"], "glossary": brief["glossary"],
            "outline": [{k: c[k] for k in ("id", "title", "question", "summary", "depth")} for c in brief["chapters"]],
            "earlierRecaps": {name: prior[name]["recap"][:320] for name in prior_ids[:-8]},
            "alreadyTaught": available, "opening": self.book["introduction"],
        }
        payload = {
            "brief": recap, "assignment": brief["chapters"][position],
            "readerJourney": self.reader_journey(position),
            "repositoryMap": primer, "earlierResearch": recent_research(self.state["planResearch"]),
            **self.architecture_context(),
        }
        if not self.architecture:
            plan = self.plan_lesson(position, primer)
            payload.update(lessonPlan=plan, traceExcerpts=[
                self.register(self.evidence[anchor]) for anchor in trace_evidence_ids(plan)
            ])
            recap["example"] = brief["example"]
        self.snapshot(verb + " a chapter", title)
        prior_source_ids = list(dict.fromkeys(
            anchor for data in reversed(list(available.values())) for anchor in data["evidenceIds"]
        ))[:6]
        payload["earlierChapterExcerpts"] = [self.register(self.evidence[key]) for key in prior_source_ids]
        if issues:
            payload.update(editorialIssues=issues, currentChapter=chapter)
        chapter_limit = min(MAX_SINGLE_CHAPTER_BYTES, BOOK_CHAPTER_BYTES // len(self.book["chapters"]))

        def validate(value):
            if self.architecture and editorial.MARKDOWN_LINK.search(encode(value).decode()):
                raise editorial.Rejected("Use evidence IDs and source blocks instead of inline Markdown links")
            if position == 0 and self.architecture:
                sections = editorial.items(value.get("sections"), 1, 8)
                diagram = overview_diagram(self.architecture, include_branches=self.requires_exposition)
                if diagram and self.requires_signoff:
                    for section in sections:
                        blocks = editorial.items(section.get("blocks"), 1, 14)
                        section["blocks"] = [block for block in blocks if block.get("type") != "diagram"]
                    sections[:] = [section for section in sections if section["blocks"]]
                    editorial.items(sections, 1, 8)
                first = editorial.items(sections[0].get("blocks"), 1, 14)
                if first[0].get("type") != "paragraph":
                    raise editorial.Rejected("Begin the overview with a plain-language paragraph before code or diagrams")
                if diagram:
                    if len(first) == 14:
                        raise editorial.Rejected("Leave room for the source-backed map after the overview's first paragraph")
                    first.insert(1, diagram)
            evidence = context_evidence([payload, past], self.evidence)
            if self.requires_signoff:
                self.resolve_excerpt_windows(value, evidence)
            result = editorial.chapter(value, evidence, chapter["depth"], bool(self.evidence))
            if self.architecture:
                visible = {**chapter, **result} if self.requires_exposition else result
                self.check_chapter_presentation(visible, position)
            if len(encode(result)) > chapter_limit:
                raise editorial.Rejected("This chapter exceeds its JSON size budget. Keep the key excerpts and shorten repeats.")
            return result

        instructions = editorial.RESEARCH + "\n" + editorial.CHAPTER_FORMAT
        if self.requires_signoff:
            instructions += "\n" + editorial.SIGNOFF_DRAFT_GUIDANCE
        if position == 0 and self.requires_exposition:
            instructions += ("\nFor this overview, teach from plain prose and the system map. Attach"
                             " evidenceIds to the explanations. Save displayed source excerpts and"
                             " step-by-step walkthroughs for deeper chapters.")
            if len(self.book["chapters"]) > 1:
                instructions += (" Organize the overview in one or two sections. Write at most five"
                                 " short paragraphs of 60 words each. Use a sentence to place each"
                                 " important job in the system. Save branches and internal details"
                                 " for their deeper chapters. Follow these limits for revisions too.")
        result = self.draft(instructions, payload, past, title, validate, 10500)
        illustration = result.pop("illustration")
        self.state["data"][key] = {"recap": result["recap"], "definitions": result["definitions"],
                                   "evidenceIds": [row["id"] for row in result["evidence"]]}
        current_figure = chapter.get("illustration")
        chapter.update(result, status="available", revision=chapter["revision"] + 1)
        if not self.architecture:
            chapter["readerReview"] = {"status": "checking"}
        if current_figure and current_figure.get("src"):
            chapter["sections"][0]["blocks"].append(current_figure)
        elif illustration:
            chapter["illustration"] = self.image_status(illustration, "planned")
        else:
            chapter.pop("illustration", None)
        if not (current_figure and current_figure.get("src")):
            self.state.setdefault("illustrations", {})[key] = illustration
        if issues and edit_log:
            self.state.setdefault(edit_log, []).append(key)
        self.state["chapterResearch"].pop(key)
        self.prune_evidence(primer)
        self.snapshot("Chapter revised" if issues else "Chapter ready", title)

    def cold_read(self, chapter):
        lesson = {"introduction": self.book["introduction"], "chapter": chapter["sections"]}
        return self.draft(editorial.COLD_READ_FORMAT, lesson, [], "First lesson",
                          lambda value: editorial.cold_read(value, list(lesson_passages(lesson))), 4400)

    def assess_lesson(self, chapter, position, primer):
        key, title = chapter["id"], chapter["title"]
        plan = self.plan_lesson(position, primer)
        lesson = {
            "chapter": {"title": title, "sections": [
                {**section, "blocks": [block for block in section["blocks"] if block["type"] != "image"]}
                for section in chapter["sections"]
            ]},
            "question": plan["challenge"]["question"],
        }
        if position == 0:
            lesson["introduction"] = self.book["introduction"]
        texts = [*lesson.get("introduction", []), *lesson_passages(lesson["chapter"])]
        passages = {f"p{index}": passage for index, passage in enumerate(
            dict.fromkeys(text for text in texts if len(text.strip()) >= 8), 1
        )}
        lesson["chapterQuestion"] = chapter["question"]
        lesson["passages"] = passages
        fingerprint = hashlib.sha256(encode(lesson)).hexdigest()
        checks = self.state.setdefault("lessonChecks", {})
        if checks.get(key, {}).get("fingerprint") != fingerprint:
            checks[key] = {"fingerprint": fingerprint}
        check = checks[key]
        if "reader" not in check:
            chapter["readerReview"] = {"status": "checking"}
            self.snapshot("Testing what the chapter teaches", title)
            check["reader"] = self.draft(
                editorial.LESSON_READER_FORMAT,
                {"title": title, "question": lesson["question"], "passages": passages}, [], title,
                lambda value: editorial.lesson_reader(value, passages), 3200,
            )
            self.snapshot("Checking the reader's answer against source", title)
        if "judgment" not in check:
            chapters, sources = review_chapters([chapter])
            for anchor_id in trace_evidence_ids(plan):
                sources.setdefault(anchor_id, editorial.source_block(self.evidence[anchor_id]))
            review = {"lesson": chapters[0], "citedSources": sources, "sourceTrace": plan,
                      "reader": check["reader"], "passages": passages}
            if "introduction" in lesson:
                review["introduction"] = lesson["introduction"]
            check["judgment"] = self.draft(editorial.LESSON_JUDGE_FORMAT, review, [], title, editorial.lesson_judgment, 3500)
        judgment = check["judgment"]
        exercise_issue = judgment["exerciseIssue"]
        if exercise_issue and key not in self.state.get("lessonPlanRepairs", {}):
            self.plan_lesson(position, primer, exercise_issue)
            return self.assess_lesson(chapter, position, primer)
        extra = [f"Check the source for this reader exercise. {exercise_issue}"] if exercise_issue else []
        if (not check["reader"]["taughtBy"] and judgment.get("supportingPassageId") not in passages
                and not extra and not judgment["issues"] and not check["reader"]["issues"]):
            extra.append(READER_CITATION_NOTE)
        check["issues"] = list(dict.fromkeys([*judgment["issues"], *check["reader"]["issues"], *extra]))
        status = "needs_review" if check["issues"] else "checked"
        published = {"status": status, "issues": check["issues"]}
        if chapter.get("readerReview") != published:
            chapter["readerReview"] = published
            self.snapshot("Chapter needs review" if check["issues"] else "Reader test passed", title)
        return check["issues"]

    def check_lesson(self, chapter, position, primer, repair_log=None):
        issues = self.assess_lesson(chapter, position, primer)
        if issues and repair_log and chapter["id"] not in self.state.get(repair_log, []):
            self.revise_passages(chapter, position, primer, issues, repair_log, reader_check=True)
            self.assess_lesson(chapter, position, primer)

    def revise_passages(self, chapter, position, primer, findings, repair_log, *, reader_check=False,
                        repair_pass=None):
        chapter["status"] = "revising"
        self.snapshot("Revising selected passages", chapter["title"])
        context, sources = review_chapters([chapter])
        payload = {"chapter": context[0], "citedSources": sources, "findings": findings,
                   "readerJourney": self.reader_journey(position),
                   **self.architecture_context(),
                   "editStage": "editorial" if repair_log == "edits" else "followup"}
        if reader_check:
            payload["readerExercise"] = self.state["lessonPlans"][chapter["id"]]["challenge"]["question"]
        if repair_pass is not None:
            payload["repairPass"] = repair_pass

        def validate(value):
            if self.architecture and editorial.MARKDOWN_LINK.search(encode(value).decode()):
                raise editorial.Rejected("Use evidence IDs and source blocks instead of inline Markdown links")
            sections = editorial.edit_sections(value, chapter["sections"])
            question = editorial.chapter_question_edit(value)
            if sections is not None and self.requires_signoff:
                self.check_chapter_presentation({**chapter, "sections": sections, "question": question or chapter["question"]}, position)
            return sections, question

        try:
            sections, question = self.draft(
                editorial.PATCH_FORMAT, payload, [], chapter["title"], validate, 6500, rounds=3,
            )
        except DraftRejected:
            sections = None
        if sections is None:
            self.write(chapter, position, primer, findings, edit_log=repair_log)
            return
        chapter.update(sections=sections, status="available", revision=chapter["revision"] + 1)
        if question is not None:
            chapter["question"] = self.state["brief"]["chapters"][position]["question"] = question
        if not self.architecture:
            chapter["readerReview"] = {"status": "checking"}
        self.state.setdefault(repair_log, []).append(chapter["id"])
        self.snapshot("Passages revised", chapter["title"])

    def test_opening(self, primer):
        if self.pilot or self.state.get("openingTestDone"):
            return
        chapter = self.book["chapters"][0]
        if not chapter.get("sections"):
            return
        assessment = self.state.get("openingTest")
        if not assessment:
            self.snapshot("Testing the first lesson", "Can a new reader follow the example and predict a different result?")
            assessment = self.cold_read(chapter)
            self.state["openingTest"] = assessment
            self.book["readerTest"] = {"issues": len(assessment["issues"]), "revised": False}
            self.snapshot("First lesson checked", f'{len(assessment["issues"])} changes flagged by the reader test')
        if assessment["issues"] and not self.book["readerTest"]["revised"]:
            candidate = "The reader identified this primary worked example. Check it against the pinned source before using it: "
            self.write(chapter, 0, primer, assessment["issues"] + [candidate + assessment["primaryExample"]], edit_log=None)
            self.book["readerTest"]["revised"] = True
        # The reader's restatement tests the teaching. The source-informed outline
        # remains the shared example for later chapters, even when the reader passes.
        self.state["openingTestDone"] = True
        self.snapshot("First lesson ready", "The worked example is established for the rest of the book")

    def editorial_review(self, chapters, earlier_issues=None, *, progress_key=None):
        base = {"title": self.book["title"], "introduction": self.book["introduction"],
                "chapterMap": [{"id": row["id"], "question": row["question"], "recap": row["recap"][:450]}
                               for row in self.book["chapters"]]}
        if self.architecture:
            base["architectureMap"] = self.architecture
            for entry, assignment in zip(base["chapterMap"], self.state["brief"]["chapters"]):
                entry["mapPartIds"] = assignment["mapPartIds"]
        else:
            base["bookExample"] = (self.state.get("brief") or {}).get("example")
        open_checks = {row["id"]: row.get("readerReview", {}).get("issues", []) for row in chapters}
        phase = progress_key or ("revisionReviewProgress" if earlier_issues else "editorialProgress")
        results = self.state.setdefault(phase, {"opening": {"issues": [], "introduction": []}, "chapters": {}})
        pending = [chapter for chapter in chapters if chapter["id"] not in results["chapters"]]
        groups = []
        for offset in range(0, len(pending), 4):
            quartet = pending[offset:offset + 4]
            compacted = review_chapters(quartet)
            if len(quartet) > 1 and len(encode(compacted)) > 250_000:
                groups.extend(review_chapters([chapter]) for chapter in quartet)
            else:
                groups.append(compacted)
        for group, sources in groups:
            chapter_ids = {row["id"] for row in group}
            if self.architecture:
                for key in architecture_evidence_ids(self.architecture):
                    sources.setdefault(key, editorial.source_block(self.evidence[key]))
            context = {"book": dict(base, chapters=group), "citedSources": sources,
                       "reviewChapterIds": [row["id"] for row in group],
                       "reviewOpening": not results["chapters"] and not earlier_issues,
                       "readerCheckFindings": {key: open_checks[key] for key in chapter_ids if open_checks[key]}}
            if "firstLessonFollowup" in self.state and self.book["chapters"][0]["id"] in chapter_ids:
                context["firstLessonReaderIssues"] = self.state["firstLessonFollowup"]["issues"]
            if earlier_issues:
                context["earlierIssues"] = {key: earlier_issues[key] for key in chapter_ids}
            output = self.draft(editorial.REVIEW_FORMAT, context, [], "Editorial review",
                                lambda value: editorial.review(value, chapter_ids, plain_opening=bool(self.architecture)),
                                9200)
            if context["reviewOpening"]:
                results["opening"] = output["opening"]
            results["chapters"].update(output["chapters"])
            self.snapshot("Editorial review in progress",
                          f'{len(results["chapters"])} of {len(chapters)} chapters checked in this pass')
        return results

    def review(self):
        if self.book.get("readerTest", {}).get("revised") and "firstLessonFollowup" not in self.state:
            self.snapshot("Retesting the first lesson", "Checking the revised example with a new reader pass")
            assessment = self.cold_read(self.book["chapters"][0])
            self.state["firstLessonFollowup"] = assessment
            self.book["readerTest"]["followupIssues"] = len(assessment["issues"])
            self.snapshot("First lesson checked again", "The findings are available to the whole-book editor")
        self.snapshot("Reviewing the whole book", "Checking what the book teaches against the pinned source")
        findings = self.editorial_review(self.book["chapters"])
        selected = [key for key, issues in findings["chapters"].items() if issues]
        self.state["editor"] = findings
        self.book["editorialReview"] = {"openingIssues": len(findings["opening"]["issues"]),
                                        "chaptersReviewed": len(findings["chapters"]),
                                        "chaptersForRevision": selected}
        if findings["opening"]["introduction"] and findings["opening"]["introduction"] != self.book["introduction"]:
            self.book["introduction"] = findings["opening"]["introduction"]
            self.snapshot("Opening revised", "The opening reflects the full draft")
        else:
            self.snapshot("Editorial review ready", f'{len(selected)} chapters selected for another pass')

    def check_revisions(self):
        edited = [row for row in self.book["chapters"] if row["id"] in self.state["edits"]]
        if not edited or "rechecked" in self.state:
            return
        self.snapshot("Rechecking revised chapters", "Comparing the new drafts with the editorial findings")
        review = self.editorial_review(edited, self.state["editor"]["chapters"])
        self.state["rechecked"] = review
        self.book["editorialReview"]["chaptersRechecked"] = len(edited)
        self.book["editorialReview"]["remainingIssues"] = [
            {"chapterId": key, "count": len(issues)} for key, issues in review["chapters"].items() if issues
        ]
        self.snapshot("Revisions checked", f"{len(edited)} updated chapters reviewed again")

    def remaining_findings(self):
        if "finalReview" in self.state:
            return {}
        source = self.state.get("activeReaderFindings", self.state.get("rechecked", {}).get("chapters", {}))
        return {key: issues for key, issues in source.items() if issues}

    def feedback_notes(self):
        if self.reader_feedback is None:
            return {}
        if not self.state.get("editor") and not (self.requires_signoff and self.book.get("editionSignoff")):
            raise ValueError("Reader feedback requires a reviewed book")
        if not isinstance(self.reader_feedback, dict) or not 1 <= len(self.reader_feedback) <= 3:
            raise ValueError("Reader feedback names one to three chapter IDs")
        known = {row["id"] for row in self.book["chapters"]}
        if not self.reader_feedback.keys() <= known:
            raise ValueError("Reader feedback named an unknown chapter")
        return {key: [editorial.string(issue, 1200) for issue in editorial.items(issues, 1, 5)]
                for key, issues in self.reader_feedback.items()}

    def add_reader_feedback(self):
        notes = self.feedback_notes()
        if not notes or notes in self.state.get("readerFeedback", []):
            return
        previous = self.state.get("activeReaderFindings", self.state.get("rechecked", {}).get("chapters", {}))
        remaining = {key: issues for key, issues in previous.items() if issues}
        remaining.update(self.state.get("finalReview", {}).get("chapters", {}))
        merged = {key: list(dict.fromkeys(remaining.get(key, []) + notes.get(key, [])))
                  for key in remaining.keys() | notes.keys()}
        self.state.setdefault("readerFeedback", []).append(notes)
        self.state["activeReaderFindings"] = merged
        for field in ("finalReview", "finalFixes", "finalReviewProgress"):
            self.state.pop(field, None)
        self.snapshot("Reader review received", f"Reviewing feedback on {len(notes)} chapters")

    def finish_findings(self, primer):
        findings = self.remaining_findings()
        if not findings:
            return
        targets = [row for row in self.book["chapters"] if row["id"] in findings]
        for chapter in targets:
            key = chapter["id"]
            if key in self.state.get("finalFixes", []):
                continue
            self.revise_passages(chapter, self.book["chapters"].index(chapter), primer, findings[key], "finalFixes")
        self.snapshot("Checking the final changes", f"Reviewing {len(targets)} chapters against their remaining findings")
        followup = self.editorial_review(targets, findings, progress_key="finalReviewProgress")
        self.state["finalReview"] = followup
        findings.update(followup["chapters"])
        self.book["editorialReview"]["finalFollowup"] = len(targets)
        self.book["editorialReview"]["remainingIssues"] = [
            {"chapterId": key, "count": len(issues)} for key, issues in findings.items() if issues
        ]
        self.snapshot("Final changes checked", f"{len(targets)} focused chapter revisions checked")

    def review_repair_state(self):
        if "reviewRepair" not in self.state:
            issues = dict(self.state.get("rechecked", {}).get("chapters", {}))
            issues.update(self.state.get("finalReview", {}).get("chapters", {}))
            self.state["reviewRepair"] = {
                "editorial": {key: notes for key, notes in issues.items() if notes}, "chapters": {},
            }
        return self.state["reviewRepair"]

    def publish_repair_counts(self, repair):
        review = self.book.setdefault("editorialReview", {})
        review["remainingIssues"] = [
            {"chapterId": chapter["id"], "count": len(repair["editorial"][chapter["id"]])}
            for chapter in self.book["chapters"] if repair["editorial"].get(chapter["id"])
        ]
        review["repairPassLimit"] = MAX_CHAPTER_REPAIR_PASSES
        review["repairPassesByChapter"] = {key: completed["passes"] for key, completed in repair["chapters"].items()}

    def prepare_existing_repairs(self):
        if not self.state["brief"] or not self.state.get("editor"):
            raise ValueError("An existing reviewed book checkpoint is required to repair open reviews")
        repair = self.review_repair_state()
        notes = self.feedback_notes()
        new_feedback = bool(notes and notes not in repair.setdefault("feedback", []))
        if new_feedback:
            for key, issues in notes.items():
                repair["editorial"][key] = list(dict.fromkeys([*repair["editorial"].get(key, []), *issues]))
            repair["feedback"].append(notes)
        if self.book["status"] == "complete" and not new_feedback and not any(
            (chapter.get("readerReview", {}).get("status") == "needs_review" or repair["editorial"].get(chapter["id"]))
            and repair["chapters"].get(chapter["id"], {}).get("passes", 0) < MAX_CHAPTER_REPAIR_PASSES
            for chapter in self.book["chapters"]
        ):
            return
        self.state["repairOnly"] = True
        self.publish_repair_counts(repair)
        self.snapshot("Reopening flagged chapters", "Continuing from the published book and pinned source")

    def recheck_editorial_findings(self, chapter, issues):
        chapters, sources = review_chapters([chapter])
        payload = {"chapter": chapters[0], "citedSources": sources, "earlierIssues": issues}

        def accept(value):
            remaining = editorial.repair_issues(value)["issues"]
            if any(issue not in issues for issue in remaining):
                raise editorial.Rejected("Return the exact still-open notes from earlierIssues")
            return list(dict.fromkeys(remaining))

        return self.draft(editorial.REPAIR_REVIEW_FORMAT, payload, [], chapter["title"], accept, 4800, rounds=8)

    def repair_pass(self, chapter, position, primer, repair, record):
        key = chapter["id"]
        if record["phase"] is None:
            check = self.state.get("lessonChecks", {}).get(key, {})
            exercise = check.get("judgment", {}).get("exerciseIssue")
            reader_issues = chapter.get("readerReview", {}).get("issues", [])
            teaching = [issue for issue in reader_issues
                        if issue != READER_CITATION_NOTE and not issue.startswith("Check the source for this reader exercise.")]
            record.update(passes=record["passes"] + 1, phase="edit", teaching=teaching,
                          exercise=exercise, exerciseDone=False, citation=READER_CITATION_NOTE in reader_issues)
            self.publish_repair_counts(repair)
            self.snapshot("Repairing a review finding", f'{chapter["title"]} · pass {record["passes"]} of {MAX_CHAPTER_REPAIR_PASSES}')

        editorial_issues = repair["editorial"].get(key, [])
        if record["phase"] == "edit":
            if record["exercise"] and not record["exerciseDone"]:
                self.plan_lesson(position, primer, record["exercise"], repair_attempt=record)
            findings = list(dict.fromkeys([*editorial_issues, *record["teaching"]]))
            log = f'reviewRepairPass{record["passes"]}'
            if findings and key not in self.state.get(log, []):
                self.revise_passages(chapter, position, primer, findings, log,
                                     reader_check=not self.architecture, repair_pass=record["passes"])
            if record["citation"]:
                self.state["lessonChecks"].pop(key, None)
            record["phase"] = "editorial" if self.architecture else "reader"
            label = "Rechecking the revised chapter" if self.architecture else "Retesting a revised chapter"
            self.snapshot(label, chapter["title"])
        if record["phase"] == "reader":
            self.assess_lesson(chapter, position, primer)
            record["phase"] = "editorial"
            self.snapshot("Rechecking earlier review findings", chapter["title"])
        if editorial_issues:
            repair["editorial"][key] = self.recheck_editorial_findings(chapter, editorial_issues)
        record.update(phase=None, teaching=[], exercise=None, exerciseDone=False, citation=False)
        self.publish_repair_counts(repair)
        self.snapshot("Review pass checked", chapter["title"])

    def repair_open_chapters(self, primer):
        repair = self.review_repair_state()
        chapters = repair["chapters"]
        while True:
            pending = []
            for position, chapter in enumerate(self.book["chapters"]):
                key = chapter["id"]
                record = chapters.get(key)
                if record and record["phase"] is not None:
                    pending.append((position, chapter, record))
                    continue
                reader_open = chapter.get("readerReview", {}).get("status") == "needs_review"
                if record is None:
                    if not (reader_open or repair["editorial"].get(key)):
                        continue
                    passes = sum(key in self.state.get(log, []) for log in ("lessonRepairs", "edits", "finalFixes"))
                    passes += int(position == 0 and self.book.get("readerTest", {}).get("revised", False))
                    record = chapters[key] = {"passes": passes, "phase": None, "recheckReader": reader_open}
                if not record.get("initialChecked"):
                    if record["recheckReader"]:
                        self.assess_lesson(chapter, position, primer)
                        reader_open = chapter["readerReview"]["status"] == "needs_review"
                    record["initialChecked"] = True
                if record["passes"] < MAX_CHAPTER_REPAIR_PASSES and (reader_open or repair["editorial"].get(key)):
                    pending.append((position, chapter, record))
            if not pending:
                break
            for position, chapter, record in pending:
                self.repair_pass(chapter, position, primer, repair, record)
        self.publish_repair_counts(repair)

    @staticmethod
    def image_status(spec, status):
        return {"type": "image", "alt": spec["alt"], "caption": spec["caption"], "status": status}

    def images(self, cover_only=False):
        planned = [("cover", None, self.state["brief"]["cover"])]
        illustrations = self.state.get("illustrations", {})
        if not cover_only:
            planned.extend((chapter["id"], chapter, illustrations.get(chapter["id"])) for chapter in self.book["chapters"])
        requested = [item for item in planned if item[2]]
        for _, chapter, _ in requested[3:]:
            chapter.pop("illustration", None)
        for key, chapter, spec in requested[:3]:
            if key in self.state["artDone"]:
                continue
            container, field = (chapter, "illustration") if chapter else (self.book, "cover")
            container[field] = self.image_status(spec, "generating")
            self.snapshot("Making an illustration", chapter["title"] if chapter else "Book cover")
            try:
                raw, mime = self.provider.image(
                    "An editorial illustration for an accessible software book. Show the idea visually. "
                    "Do not draw source code, letters, labels or executable architecture. " + spec["prompt"])
            except ProviderError:
                container[field] = self.image_status(spec, "failed")
                self.state["artDone"].append(key)
                self.snapshot("Illustration unavailable", chapter["title"] if chapter else "Book cover")
                continue
            extension = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}.get(mime)
            if not extension or not 0 < len(raw) <= MAX_ASSET_BYTES:
                raise Paused("MiniMax returned an unsupported illustration")
            name = hashlib.sha256(raw).hexdigest() + "." + extension
            atomic(self.folder / "assets" / name, raw)
            block = {"type": "image", "src": f"/api/repositories/{self.key}/live-book/assets/{name}",
                     "alt": spec["alt"], "caption": spec["caption"], "model": IMAGE_MODEL,
                     "kind": "conceptual-illustration"}
            block["status"] = "available"
            container[field] = block
            if chapter:
                chapter["sections"][0]["blocks"].append(block)
                chapter["revision"] += 1
            self.state["artDone"].append(key)
            self.snapshot("Illustration ready", chapter["title"] if chapter else "Book cover")

    def signoff_context(self, position):
        current = self.book["chapters"][position] if position is not None else None
        required = signoff_requirements(current)
        opening, adjacent = signoff_reading_context(self.book, self.state, position)
        if position is None:
            candidate = opening_content(self.book)
            sources = {key: editorial.source_block(self.evidence[key])
                       for key in architecture_evidence_ids(self.architecture)}
        else:
            candidate = chapter_content(current)
            _, sources = review_chapters([current])
            for key in architecture_evidence_ids(self.architecture):
                sources.setdefault(key, editorial.source_block(self.evidence[key]))
        payload = {"candidate": candidate, "requiredCriteria": list(required),
                   "criteriaNeedingSource": [criterion for criterion, needs_source in required.items() if needs_source],
                   "citedSources": sources, "architectureMap": self.architecture, "readingContext": adjacent}
        if position is not None:
            payload["bookOpening"] = opening
        return payload

    def revise_for_signoff(self, position, context, findings, primer):
        if position is not None:
            self.revise_passages(self.book["chapters"][position], position, primer, findings, "signoffEdits")
            return
        current = context["candidate"]

        def validate(value):
            revised = editorial.opening_revision(value)
            if all(current.get(key) == value for key, value in revised.items()):
                raise editorial.Rejected("Address the findings by changing the opening")
            return revised

        self.snapshot("Revising the opening", "Addressing findings before asking for sign-off again")
        revised = self.draft(editorial.RESEARCH + "\n" + editorial.OPENING_REVISION_FORMAT,
                             {**context, "findings": findings}, [], "Opening revision", validate, 4200)
        self.book.update(revised)
        self.state["brief"].update(revised)

    def signoff_unit(self, position, primer):
        chapter = self.book["chapters"][position] if position is not None else None
        label = chapter["title"] if chapter else "the opening"
        key = "chapter:" + chapter["id"] if chapter else "opening"
        unit = self.state.setdefault("signoff", {}).setdefault("units", {}).setdefault(key, {"revisions": 0})
        while True:
            context = self.signoff_context(position)
            candidate = context["candidate"]
            content_sha = content_hash(candidate)
            context_sha = content_hash([context.get("bookOpening"), context["readingContext"], self.architecture])
            if not unit.get("findings"):
                try:
                    if chapter is None:
                        editorial.opening_revision(candidate)
                    else:
                        self.check_chapter_presentation(chapter, position)
                except editorial.Rejected as exc:
                    unit.update(findings=[str(exc)], reviewedSha256=content_sha)
                    self.snapshot("Draft checks requested a revision", label)
            if valid_signoff_receipt(unit, candidate, chapter, context_sha, self.evidence):
                return False
            unit.pop("approval", None)
            findings = unit.get("findings", [])
            if findings:
                if unit["reviewedSha256"] == content_sha:
                    if unit["revisions"] >= MAX_SIGNOFF_REVISIONS:
                        raise DraftRejected(f"Editorial sign-off still needs changes in {label} after {unit['revisions']} revisions")
                    self.revise_for_signoff(position, context, findings, primer)
                    if content_sha == content_hash(opening_content(self.book) if chapter is None else chapter_content(chapter)):
                        raise DraftRejected(f"The revision made no change to {label}")
                unit["revisions"] += 1
                unit.pop("findings")
                unit["earlierFindings"] = findings
                self.snapshot("Revision saved for review", label)
                continue
            past = unit.setdefault("research", [])
            passages = signoff_passages(candidate, chapter)
            if self.requires_exposition:
                context["eligibleProse"] = list(dict.fromkeys(passages))

            def validate(value):
                cited = context_evidence([past], self.evidence)
                return editorial.signoff(value, signoff_requirements(chapter), passages,
                                         context["citedSources"].keys() | cited.keys())

            self.snapshot("Checking for editorial sign-off", label)
            result = self.draft(editorial.RESEARCH + "\n" + editorial.SIGNOFF_FORMAT,
                                {**context, "earlierFindings": unit.get("earlierFindings", [])}, past,
                                f"Editorial sign-off for {label}", validate, 6400)
            unit.pop("research", None)
            if result["findings"]:
                unit.update(findings=result["findings"], reviewedSha256=content_sha)
                self.snapshot("Editorial changes requested", label + " · returning to the writer")
                continue
            unit["approval"] = {"contentSha256": content_sha, "contextSha256": context_sha,
                                "checks": result["checks"]}
            self.snapshot("Editorial sign-off recorded", label)
            return True

    def apply_guide_findings(self, unit, primer):
        pending = unit["pending"]
        findings = pending["findings"]
        if pending["decision"] == "replan":
            outline = self.state["exposition"]["outline"]
            outline.pop("approval", None)
            outline["pending"] = pending
            unit.pop("pending")
            self.snapshot("Guide returned to outline", "Reconsidering the chapter questions and reading order")
            return
        targets = {}
        for finding in findings:
            targets.setdefault(finding["chapterId"], []).append(finding["issue"])
        positions = {chapter["id"]: index for index, chapter in enumerate(self.book["chapters"])}
        positions[None] = None
        for chapter_id, issues in targets.items():
            position = positions[chapter_id]
            context = self.signoff_context(position)
            key = "chapter:" + chapter_id if chapter_id is not None else "opening"
            if content_hash(context["candidate"]) == unit["targetHashes"][key]:
                self.revise_for_signoff(position, context, issues, primer)
                self.snapshot("Whole-guide revision saved", "Returning the revised text to editorial review")
        unit.pop("targetHashes", None)
        unit.pop("pending")
        self.snapshot("Checking revised guide", "Rechecking the chapter text and the order it teaches")

    def review_guide(self, primer):
        unit = self.state["exposition"].setdefault("guide", {})
        chapters = self.book["chapters"]
        digest = edition_digest(self.book)
        if has_exposition_approval(unit, digest, chapters):
            return True
        if unit.get("pending"):
            self.apply_guide_findings(unit, primer)
            return False
        if unit.get("rounds", 0) >= MAX_GUIDE_REVIEWS:
            raise DraftRejected("The editorial review still has unresolved whole-guide findings")
        unit.pop("approval", None)
        brief = self.state["brief"]
        outline = {"premise": brief["premise"], "chapters": [
            {"id": chapter["id"], "mapPartIds": chapter["mapPartIds"]} for chapter in brief["chapters"]
        ]}
        payload = {"candidate": whole_guide_candidate(self.book), "outline": outline,
                   "priorFindings": unit.get("priorFindings", []), **self.architecture_context()}
        self.snapshot("Reviewing the whole guide", "Checking what a newcomer can explain from the book")
        result = self.draft(editorial.RESEARCH + "\n" + editorial.GUIDE_REVIEW_FORMAT, payload,
                            unit.setdefault("research", []), "Whole guide review",
                            lambda value: editorial.exposition_review(
                                value, [chapter["id"] for chapter in chapters]), 6500)
        unit.pop("research", None)
        unit["rounds"] = unit.get("rounds", 0) + 1
        if result["decision"] == "approve":
            unit["approval"] = {"sha256": digest, "checks": result["checks"]}
            self.snapshot("Whole guide approved", "The review confirmed the purpose, mechanism, and a design choice")
            return True
        unit.update(pending=result, priorFindings=result["findings"])
        if result["decision"] == "revise":
            targets = {"opening": content_hash(opening_content(self.book))}
            targets.update(("chapter:" + chapter["id"], content_hash(chapter_content(chapter))) for chapter in chapters)
            unit["targetHashes"] = targets
        self.snapshot("Whole-guide changes requested", "Saving editorial findings for the next revision")
        self.apply_guide_findings(unit, primer)
        return False

    def approve_edition(self, primer):
        while True:
            if self.requires_exposition and self.review_outline(primer):
                self.write_and_review(primer)
                self.images()
            chapters = self.book["chapters"]
            # Later revisions can affect the reading order around an already checked chapter.
            # Sweep until a whole pass finds every receipt still current.
            positions = [None, *range(len(chapters))]
            while any([self.signoff_unit(position, primer) for position in positions]):
                pass
            if not self.requires_exposition:
                break
            before_art = edition_digest(self.book)
            self.images()
            if edition_digest(self.book) != before_art:
                continue
            outline = self.state["exposition"]["outline"]
            digest = outline_digest(self.state["brief"], self.architecture)
            if has_exposition_approval(outline, digest, chapters, outline=True) and self.review_guide(primer):
                break
        units = self.state["signoff"]["units"]
        proof_ids = {check["evidenceId"] for unit in units.values()
                     for check in unit["approval"]["checks"] if "evidenceId" in check}
        receipts = [editorial.source_block(self.evidence[key]) for key in proof_ids]
        for position, chapter in enumerate(chapters):
            try:
                self.check_chapter_presentation(chapter, position)
            except editorial.Rejected as exc:
                raise DraftRejected(str(exc)) from exc
        for record in source_records([*chapters, *receipts]):
            anchor = self.repo.anchor(record["path"], record["startLine"], record["endLine"])
            if not anchor or any(record.get(field) != value for field, value in editorial.source_block(anchor).items()):
                raise DraftRejected("One of the guide's source excerpts no longer matches the pinned version")
        self.book["editorialReview"] = {"openingIssues": 0, "chaptersReviewed": len(chapters), "remainingIssues": [],
                                        "revisions": sum(unit["revisions"] for unit in units.values())}
        if self.requires_exposition:
            self.book["editorialReview"].update(outlineApproved=True, wholeGuideApproved=True)
        self.book["editionSignoff"] = {"sha256": edition_digest(self.book), "chaptersChecked": len(chapters)}
        if not signed_edition(self.book, self.state):
            raise DraftRejected("Editorial approval is missing or applies to a different edition")

    def write_and_review(self, primer):
        if not self.state["brief"]:
            self.map_architecture(primer)
            self.plan(primer)
        if self.requires_exposition:
            self.review_outline(primer)
        if not self.architecture and not self.pilot and self.book["chapters"][0].get("sections"):
            self.test_opening(primer)
            self.images(cover_only=True)
        for position, chapter in enumerate(self.book["chapters"]):
            if not chapter.get("sections"):
                self.write(chapter, position, primer)
                if self.pilot and not self.requires_exposition:
                    raise Paused("Pilot checkpoint after the first chapter")
                if position == 0 and not self.architecture:
                    self.test_opening(primer)
                    self.images(cover_only=True)
            if not self.architecture and not self.pilot and not self.state.get("initialLessonChecksDone"):
                self.check_lesson(chapter, position, primer, "lessonRepairs")
            if self.requires_signoff:
                if position == 0:
                    self.signoff_unit(None, primer)
                self.signoff_unit(position, primer)
                if position == 0 and self.pilot and self.requires_exposition:
                    if self.review_outline(primer):
                        raise WorkSlice("The revised outline is saved for the next writing session")
                    raise Paused("Pilot checkpoint after editorial approval of the outline and overview")
        if self.requires_signoff:
            return
        if not self.architecture and not self.state.get("initialLessonChecksDone"):
            self.state["initialLessonChecksDone"] = True
            self.snapshot("First pass of chapter checks finished", "Reviewing the book as a whole")
        if self.state["editor"] is None:
            self.review()
        for position, chapter in enumerate(self.book["chapters"]):
            key = chapter["id"]
            if self.state["editor"]["chapters"].get(key) and key not in self.state["edits"]:
                self.revise_passages(chapter, position, primer, self.state["editor"]["chapters"][key], "edits")
        self.check_revisions()
        self.finish_findings(primer)
        if not self.architecture:
            for position, chapter in enumerate(self.book["chapters"]):
                self.check_lesson(chapter, position, primer)

    def prepare_signoff_review(self):
        notes = self.feedback_notes()
        seen = self.state.setdefault("readerFeedback", []) if notes else []
        if self.review_existing and not self.state.get("signoffRecheck"):
            self.state.pop("signoff", None)
            if self.requires_exposition:
                self.state.get("exposition", {}).pop("guide", None)
            self.state["signoffRecheck"] = True
            self.snapshot("Rechecking the signed edition", "The current draft is available while the opening and chapters are checked")
        if notes and notes not in seen:
            units = self.state.setdefault("signoff", {}).setdefault("units", {})
            for chapter in self.book["chapters"]:
                if chapter["id"] in notes:
                    unit = units.setdefault("chapter:" + chapter["id"], {"revisions": 0})
                    pending = unit.get("findings", [])
                    unit.update(revisions=unit["revisions"] if pending else 0,
                                findings=list(dict.fromkeys(pending + notes[chapter["id"]])),
                                reviewedSha256=content_hash(chapter_content(chapter)))
                    unit.pop("approval", None)
            seen.append(notes)
            self.snapshot("Reader feedback received", f"Returning {len(notes)} chapters to the editorial loop")

    def execute_signed(self, initial_progress):
        if self.book["status"] == "complete" and signed_edition(self.book, self.state):
            if self.public_cursor and any(self.public_cursor[key] != self.book.get(key) for key in PUBLIC_CURSOR_FIELDS):
                activity = self.book["activity"]
                self.snapshot(activity["label"], activity["detail"], status="complete")
            else:
                atomic(self.public_path, encode(self.book) + b"\n")
            return 0
        self.snapshot("Indexing repository evidence", "Preparing the pinned source map")
        try:
            primer = self.primer()
            self.write_and_review(primer)
            self.images()
            self.approve_edition(primer)
        except WorkSlice as exc:
            if self.progress_digest() != initial_progress:
                self.snapshot("Writing will continue", str(exc), status="paused", resume_reason="work_slice")
            else:
                self.snapshot("Book paused", "The last writing session could not advance the draft.", status="paused")
            return 75
        except (Paused, ProviderError, KeyboardInterrupt) as exc:
            detail = "The run can resume from its saved work." if isinstance(exc, KeyboardInterrupt) else str(exc)[:360]
            self.snapshot("Book paused", detail, status="paused")
            return 75
        self.state.pop("signoffRecheck", None)
        detail = ("The outline, whole guide, chapters, and pinned source passed editorial review"
                  if self.requires_exposition else "The opening, chapters, and pinned source passed editorial sign-off")
        self.snapshot("Book ready", detail, status="complete")
        return 0

    def execute(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / "assets").mkdir(exist_ok=True)
        with (self.folder / "writer.lock").open("ab") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.load()
            initial_progress = self.progress_digest()
            if self.requires_signoff:
                if self.review_existing and not self.state["brief"]:
                    raise ValueError("An existing author checkpoint is required for a book review")
                self.prepare_signoff_review()
                return self.execute_signed(initial_progress)
            repair_mode = not self.review_existing and (
                self.repair_existing or self.state.get("repairOnly")
                or (self.reader_feedback is not None and "reviewRepair" in self.state)
            )
            if repair_mode and (self.repair_existing or self.reader_feedback is not None):
                self.prepare_existing_repairs()
            if self.review_existing and not self.state["brief"]:
                raise ValueError("An existing author checkpoint is required for a book review")
            if (self.review_existing and self.book["status"] == "complete"
                    and self.state.get("legacyReviewAlgorithm", self.book.get("algorithm")) != LEGACY_REVIEW_ALGORITHM):
                self.state["editor"] = None
                self.state["edits"] = []
                self.state["legacyReviewAlgorithm"] = LEGACY_REVIEW_ALGORITHM
                for key in ("editorialProgress", "revisionReviewProgress", "rechecked", "activeReaderFindings",
                            "finalReview", "finalReviewProgress", "finalFixes", "reviewRepair", "repairOnly"):
                    self.state.pop(key, None)
                self.snapshot("Rechecking the published book", "Preparing source-backed reader exercises for every chapter")
            elif self.review_existing and self.book["status"] == "complete" and any(
                chapter.get("sections") and (chapter["status"] != "available"
                    or chapter.get("readerReview", {}).get("status") == "checking")
                for chapter in self.book["chapters"]
            ):
                self.snapshot("Refreshing chapter review results", "Checking the saved reader answers against the published text")
            if not repair_mode:
                self.add_reader_feedback()
            if self.book["status"] == "complete" and (repair_mode or not self.remaining_findings()):
                atomic(self.public_path, encode(self.book) + b"\n")
                return 0
            self.snapshot("Indexing repository evidence", "Preparing the pinned source map")
            try:
                primer = self.primer()
                if not self.state.get("repairOnly") and "reviewRepair" not in self.state:
                    self.write_and_review(primer)
                self.repair_open_chapters(primer)
                if not self.state.get("repairOnly"):
                    self.images()
            except WorkSlice as exc:
                if self.progress_digest() != initial_progress:
                    self.snapshot("Writing will continue", str(exc), status="paused", resume_reason="work_slice")
                else:
                    self.snapshot("Book paused", "The last writing session could not advance the draft.", status="paused")
                return 75
            except (Paused, ProviderError, KeyboardInterrupt) as exc:
                detail = ("The run can resume from its saved work." if isinstance(exc, KeyboardInterrupt)
                          else str(exc)[:360])
                self.snapshot("Book paused", detail, status="paused")
                return 75
            open_review = (
                any(chapter.get("readerReview", {}).get("status") == "needs_review" for chapter in self.book["chapters"])
                or self.book.get("editorialReview", {}).get("remainingIssues")
            )
            for chapter in self.book["chapters"]:
                # A resumed review may accept the last published text instead of
                # finishing an interrupted rewrite of that text.
                chapter["status"] = "available"
            self.snapshot("Book ready with review notes" if open_review else "Book ready",
                          "Writing and source-backed editorial review finished" if self.architecture else
                          "The writing, reader checks, editorial revision, and illustration pass finished", status="complete")
            return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--root", type=Path, default=os.getenv("CODE_CRAWL_LIVE_BOOK_ROOT"))
    parser.add_argument("--max-calls", type=int, default=60)
    parser.add_argument("--pilot", action="store_true", help="Pause after writing the first new chapter")
    parser.add_argument("--new-run", action="store_true",
                        help="Explicitly replace this repository's live checkpoint with a new run")
    parser.add_argument("--reader-feedback", type=Path,
                        help="JSON with one to three reviewed chapter IDs and their editorial findings")
    parser.add_argument("--review-existing", action="store_true",
                        help="Run the current chapter checks against an older saved book")
    parser.add_argument("--repair-open-reviews", action="store_true",
                        help="Resume the open review findings on the published book")
    args = parser.parse_args()
    if args.root is None or not 1 <= args.max_calls <= 120:
        parser.error("Choose a live book root and a model-call budget of 1 to 120")
    if args.new_run and args.review_existing:
        parser.error("Choose a new run or review an existing book")
    if args.repair_open_reviews and (args.new_run or args.review_existing or args.pilot):
        parser.error("Repairing open reviews requires an existing published book")
    feedback = None
    if args.reader_feedback:
        with args.reader_feedback.open("rb") as source:
            feedback_bytes = source.read(32769)
        if len(feedback_bytes) > 32768:
            parser.error("Reader feedback exceeds 32 KiB")
        feedback = json.loads(feedback_bytes)
    return Run(args.bundle, args.root, MiniMax(), args.max_calls, args.pilot, args.new_run, feedback,
               args.review_existing, args.repair_open_reviews).execute()


if __name__ == "__main__":
    raise SystemExit(main())
