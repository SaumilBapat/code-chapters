"""Select bounded, reproducible teaching evidence from a native repository crawl.

This module treats repository content as data. It does not import repository
modules, execute examples, follow external links, or infer runtime call edges.
"""

from collections import Counter, defaultdict
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
from urllib.parse import quote, unquote, urlsplit


MAX_SOURCE_BYTES = 512 * 1024
MAX_SNAPSHOT_BYTES = 64 * 1024 * 1024
MAX_EXCERPT_BYTES = 6400
MAX_REPOSITORY_DOCS = 64
README_STEMS = {"readme", "overview", "architecture", "getting-started", "introduction", "quickstart"}
DOC_EXTENSIONS = {".md", ".markdown", ".rst", ".adoc"}
MANIFEST_NAMES = {
    "cargo.toml", "package.json", "package.truss", "pyproject.toml", "setup.cfg",
    "go.mod", "pom.xml", "build.gradle", "build.gradle.kts", "composer.json",
    "gemfile", "mix.exs", "deno.json", "project.toml", "pubspec.yaml",
}
SUPPORT_DIRS = {"tests", "test", "fixtures", "specs", "testdata", "snapshots", "benchmarks", "benches"}
DEPENDENCY_DIRS = {"vendor", "vendors", "third_party", "third-party", "node_modules", "deps", "packages"}
ENTRY_STEMS = {"main", "__main__", "cli", "index", "app", "server", "routes", "worker", "mod", "lib", "__init__"}
ENTRY_NAMES = {"main", "cli", "app", "run", "start", "serve", "listen", "handler", "create_app", "createapp"}
MECHANISM_WORDS = {
    "analyze", "apply", "build", "calculate", "check", "compile", "crawl", "decode", "derive",
    "dispatch", "encode", "evaluate", "execute", "find", "handle", "import", "load", "lookup",
    "parse", "project", "publish", "read", "render", "replay", "resolve", "run", "scan", "search",
    "serialize", "store", "transform", "validate", "verify", "write",
}
DOC_WORDS = {
    "algorithm", "architecture", "behavior", "build", "components", "design", "example", "implementation",
    "introduction", "lifecycle", "limitation", "limitations", "overview", "pipeline", "proof",
    "purpose", "quickstart", "replay", "runtime", "scope", "toolchain", "usage", "verification", "workflow",
}
RECORD_WORDS = {"archive", "evidence", "receipt", "release", "report", "rollout", "snapshot"}
WORD = re.compile(r"[a-zA-Z][a-zA-Z0-9]*")
LINK = re.compile(r"(?<!!)\[[^\]\n]+\]\((?:<([^>\n]+)>|([^\s)]+))\)")
CODE_PATH = re.compile(r"`([A-Za-z0-9_./-]+\.[a-zA-Z][a-zA-Z0-9]{0,9})`")
HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$")
MECHANISM_LINE = re.compile(r"\b(?:if|else|match|return|raise|while|for|ensures|requires|assert|except)\b")
ENTRY_LINE = re.compile(r"\b(?:new Command\(|(?:process\.argv|sys\.argv|os\.Args)\b|(?:\.command|\.listen|\.parseArgs)\(|__name__\s*==\s*['\"]__main__['\"])")


def _terms(value):
    return set(word.lower() for word in WORD.findall(re.sub(r"([a-z])([A-Z])", r"\1 \2", value)))


def _scope_key(identity):
    return identity.encode("utf-8").hex()


def _mentions_operation(terms, operation):
    """Match documented forms such as derive, derived and derivation."""
    return operation in terms or (
        len(operation) >= 5 and any(word.startswith(operation[:5]) for word in terms)
    )


def _penalty(name):
    path = PurePosixPath(name)
    parts = set(part.lower() for part in path.parts[:-1])
    penalty = 0
    if parts & DEPENDENCY_DIRS:
        penalty += 16
    if parts & SUPPORT_DIRS or path.stem.endswith(("_test", "_tests", ".test", ".spec")):
        penalty += 14
    if parts & {"example", "examples", "sample", "samples", "demo", "demos"}:
        penalty += 5
    if any(p.startswith(".") for p in path.parts):
        penalty += 8
    return penalty


def _local_link(source, target):
    try:
        url = urlsplit(target)
    except ValueError:
        return None
    if url.scheme or url.netloc or not url.path or url.path.startswith("/"):
        return None
    path = list(PurePosixPath(source).parts[:-1])
    for part in unquote(url.path).split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not path:
                return None
            path.pop()
        else:
            path.append(part)
    return "/".join(path)


def _read_bounded_source(root, name):
    """Open only regular source files beneath the approved root, without following links."""
    if not name or any(p in ("", ".", "..") for p in name.split("/")):
        return None
    parts = name.split("/")
    directory = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
    with_root = os.open(root, directory)
    fd = with_root
    try:
        for part in parts[:-1]:
            child = os.open(part, directory, dir_fd=fd)
            if fd != with_root:
                os.close(fd)
            fd = child
        leaf = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(parts[-1], leaf, dir_fd=fd), "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_SOURCE_BYTES:
                return None
            data = source.read(MAX_SOURCE_BYTES + 1)
            return data if len(data) <= MAX_SOURCE_BYTES else None
    finally:
        if fd != with_root:
            os.close(fd)
        os.close(with_root)


def _export_paths(value):
    """Return literal source candidates from a bounded npm exports declaration."""
    pending = [value]
    paths = set()
    for _ in range(128):
        if not pending:
            break
        node = pending.pop()
        if isinstance(node, str) and node.startswith("./") and "*" not in node:
            paths.add(node)
        elif isinstance(node, dict):
            pending.extend(reversed(list(node.values())[:128]))
        elif isinstance(node, list):
            pending.extend(reversed(node[:128]))
    return sorted(paths)


class RepositoryEvidence:
    """Native inventory plus small, explicitly selected excerpts of its approved files."""

    def __init__(self, bundle):
        self.bundle = Path(bundle)
        self.data = self.bundle / "data"
        self.source = self.bundle / "source"
        self.meta = json.loads((self.data / "meta.json").read_bytes())
        self.hierarchy = json.loads((self.data / "architecture" / "index.json").read_bytes())
        self.root = next(item for item in self.hierarchy["lookup"] if item["id"] == self.hierarchy["rootId"])
        self.areas = [item for item in self.hierarchy["lookup"] if item["parentId"] == self.root["id"]]
        self.files = {}
        self.symbols = []
        self.edges = []
        self._file_symbols = defaultdict(list)
        self._read_sources = {}
        self._docs = None
        self._reference_counts = Counter()
        self._doc_references = defaultdict(list)
        self._documented_terms = set()
        self._file_edges = defaultdict(list)
        self._read_snapshot()
        self._manifest_entrypoints = self._manifest_entries()
        self._entrypoint_targets = {
            target
            for declaration in self._manifest_entrypoints
            for target in declaration["targets"]
        }
        self._roles = None

    def _read_snapshot(self):
        path = self.data / "snapshot.ndjson"
        if path.stat().st_size > MAX_SNAPSHOT_BYTES:
            raise ValueError("Repository evidence exceeds the native snapshot byte limit")
        digest = hashlib.sha256()
        summary = None
        with path.open("rb") as snapshot:
            for line in snapshot:
                digest.update(line)
                record = json.loads(line)
                kind = record["kind"]
                if summary is not None:
                    raise ValueError("Unexpected record after native snapshot summary")
                if kind == "file":
                    self.files[record["path"]] = record
                elif kind == "symbol":
                    self.symbols.append(record)
                    self._file_symbols[record["file"]].append(record)
                elif kind == "edge" and record["relation"] != "contains":
                    self.edges.append(record)
                    self._file_edges[record["file"]].append(record)
                elif kind == "summary":
                    summary = record
        if not summary or summary.get("complete") is not True:
            raise ValueError("Incomplete native snapshot")
        snapshot_sha = digest.hexdigest()
        if self.hierarchy["snapshotSha256"] != snapshot_sha or self.meta["snapshotSha256"] != snapshot_sha:
            raise ValueError("Mixed snapshot while selecting repository evidence")
        self.summary = summary
        for symbols in self._file_symbols.values():
            symbols.sort(key=lambda record: record["line"])

    def source_lines(self, path):
        """Return exact UTF-8 lines of a small, regular, hash-matching source file."""
        record = self.files.get(path)
        if not record or not record.get("sha256") or record.get("size", 0) > MAX_SOURCE_BYTES:
            return None
        if path in self._read_sources:
            return self._read_sources[path]
        try:
            raw = _read_bounded_source(self.source, path)
            if raw is None or b"\x00" in raw or hashlib.sha256(raw).hexdigest() != record["sha256"]:
                return None
            lines = tuple(raw.decode("utf-8").splitlines())
        except (OSError, UnicodeDecodeError):
            return None
        if len(self._read_sources) >= 128:
            del self._read_sources[next(iter(self._read_sources))]
        self._read_sources[path] = lines
        return lines

    def anchor(self, path, start, end, claim=None):
        """Create an exact local source anchor, with a versioned URL when available."""
        lines = self.source_lines(path)
        if lines is None or not 1 <= start <= end <= len(lines):
            return None
        excerpt = "\n".join(lines[start - 1:end])
        if len(excerpt.encode("utf-8")) > MAX_EXCERPT_BYTES:
            return None
        identity = self.files[path]["id"]
        address = hashlib.sha256(f"{path}\0{start}\0{end}".encode()).hexdigest()[:24]
        record = {
            "id": f"crawl-source-{address}",
            "kind": "source",
            "status": "source-anchored",
            "claim": claim or f"Pinned source at {path}, lines {start}–{end}.",
            "file": path,
            "path": path,
            "line": start,
            "endLine": end,
            "sha256": self.files[path]["sha256"],
            "excerpt": excerpt,
            "fileId": identity,
            "fileKey": _scope_key(identity),
        }
        if self.meta.get("sourceUrl"):
            record["sourceUrl"] = f"{self.meta['sourceUrl']}/blob/{self.meta['commit']}/{quote(path)}#L{start}-L{end}"
        return record

    def _read_doc_paragraphs(self, path):
        lines = self.source_lines(path)
        if not lines:
            return []
        heading = PurePosixPath(path).stem
        fenced = False
        pending = []
        results = []

        def flush():
            if pending:
                start, end = pending[0], pending[-1]
                text = " ".join(lines[i - 1].strip() for i in pending)
                if end - start < 20 and (len(text) >= 48 or CODE_PATH.search(text)):
                    evidence = self.anchor(path, start, end)
                    if evidence:
                        results.append({
                            "path": path, "section": heading, "line": start,
                            "endLine": end, "text": text, "evidence": evidence,
                        })
                pending.clear()

        for number, line in enumerate(lines[:300], 1):
            stripped = line.strip()
            if stripped.startswith(("```", "~~~")):
                flush()
                fenced = not fenced
                continue
            if fenced:
                continue
            match = HEADING.match(line)
            bullet = bool(re.match(r"^\s*(?:[-*+] |\d+\. )", line))
            if match or not stripped or stripped.startswith(("|", "<!--", "![", "<img")):
                flush()
                if match:
                    heading = match.group(1)
                continue
            if bullet:
                flush()
                pending.append(number)
                flush()
            else:
                pending.append(number)
        flush()
        return results

    def _documentation_targets(self, path, text):
        for angle, plain in LINK.findall(text):
            target = _local_link(path, angle or plain)
            if target in self.files:
                yield target
        for code in CODE_PATH.findall(text):
            # Inline paths generally name repository-relative paths. A Markdown
            # link, by contrast, always resolves relative to its document.
            target = code if code in self.files else _local_link(path, code)
            if target in self.files:
                yield target

    def _index_documentation(self):
        if self._docs is not None:
            return
        candidates = []
        roots = []
        for path, record in self.files.items():
            p = PurePosixPath(path)
            if not record.get("sha256") or record["size"] > MAX_SOURCE_BYTES:
                continue
            if p.suffix.lower() not in DOC_EXTENSIONS and p.name.lower() != "readme":
                continue
            top_readme = len(p.parts) == 1 and p.stem.lower() == "readme"
            main_doc = len(p.parts) == 1 and p.stem.lower() in README_STEMS
            score = 30 if top_readme else 16 if main_doc else 0
            score += 7 * bool(_terms(p.stem) & DOC_WORDS)
            score += 5 * ("docs" in p.parts or "doc" in p.parts)
            score -= 8 * bool(_terms(path) & RECORD_WORDS)
            score -= min(8, len(p.parts) - 1) + _penalty(path)
            candidates.append((score, path))
            if top_readme:
                roots.append(path)
        linked = set()
        # Root documentation and shallow architecture guides indicate what the project
        # itself introduces first. Link text is evidence for selection, never a call edge.
        for path in roots + [p for _, p in sorted(candidates, key=lambda x: (-x[0], x[1]))[:12]]:
            lines = self.source_lines(path) or ()
            for line in lines[:240]:
                for target in set(self._documentation_targets(path, line)):
                    self._reference_counts[target] += 1
                    linked.add(target)
        candidates = sorted(candidates, key=lambda x: (-x[0] - 9 * (x[1] in linked), x[1]))
        docs = []
        for score, path in candidates[:MAX_REPOSITORY_DOCS]:
            paragraphs = self._read_doc_paragraphs(path)
            for position, item in enumerate(paragraphs):
                text_terms = _terms(item["section"])
                rank = score + 9 * (path in linked) + (7 if position == 0 else 0)
                rank += 3 * len(text_terms & DOC_WORDS)
                rank -= 5 * bool(text_terms & {"license", "copyright", "changelog", "credits"})
                docs.append((rank, item))
                if rank >= 6:
                    for target in set(self._documentation_targets(path, item["text"])):
                        if len(self._doc_references[target]) < 12:
                            self._doc_references[target].append(item)
                if position < 5 and rank >= 8:
                    self._documented_terms.update(_terms(item["text"]))
        self._docs = sorted(docs, key=lambda x: (-x[0], x[1]["path"], x[1]["line"]))

    def documentation(self, limit=8):
        """Prioritize a main introduction, then diversify across useful documents."""
        self._index_documentation()
        result = []
        paths = Counter()
        sections = set()
        for _, item in self._docs:
            key = (item["path"], item["section"])
            if paths[item["path"]] >= 3 or key in sections:
                continue
            result.append(item)
            paths[item["path"]] += 1
            sections.add(key)
            if len(result) >= limit:
                return result
        return result

    def doc_examples(self, limit=5):
        """Find authored code examples without executing them or trusting their claims."""
        selected_docs = list(dict.fromkeys(item["path"] for item in self.documentation(24)))
        candidates = []
        for rank, path in enumerate(selected_docs):
            fence = None
            for number, line in enumerate((self.source_lines(path) or ())[:300], 1):
                match = re.match(r"^\s*(```+|~~~+)([^\s`~]*)\s*$", line)
                if not match:
                    continue
                mark, language = match.groups()
                if fence is None:
                    fence = (number, mark[0], language.lower())
                    continue
                start, marker, language = fence
                if mark[0] != marker or number <= start + 1:
                    continue
                fence = None
                if not language or language in {"console", "text", "plaintext", "output", "tree"} or number - start > 31:
                    continue
                evidence = self.anchor(path, start + 1, number - 1)
                if not evidence:
                    continue
                shell = language in {"bash", "sh", "shell", "zsh", "powershell"}
                has_behavior = bool(MECHANISM_LINE.search(evidence["excerpt"]))
                score = (5 * has_behavior) - (3 * shell) - rank
                candidates.append((score, {"language": language, "path": path, "evidence": evidence}))
        candidates.sort(key=lambda pair: (-pair[0], pair[1]["path"], pair[1]["evidence"]["line"]))
        return [item for _, item in candidates[:limit]]

    def referenced_sources(self, limit=10):
        """Connect selected documentation to the pinned files it explicitly references."""
        ranked = []
        selected = self.documentation(24)
        doc_order = {}
        selected_paths = {}
        for position, item in enumerate(selected):
            doc_order[item["evidence"]["id"]] = position
            selected_paths.setdefault(item["path"], position)
        for path, references in self._doc_references.items():
            if not self._file_symbols[path]:
                continue
            for documentation in references:
                position = doc_order.get(documentation["evidence"]["id"], selected_paths.get(documentation["path"]))
                if position is None:
                    continue
                score = 20 - position / 2 - _penalty(path)
                score += 10 * (documentation["evidence"]["id"] in doc_order)
                score += 2 * bool(_terms(documentation["section"]) & DOC_WORDS)
                score += min(4, self._reference_counts[path])
                ranked.append((score, path, documentation))
        ranked.sort(key=lambda entry: (-entry[0], entry[1], entry[2]["line"]))
        result = []
        seen_sources = set()
        seen_passages = set()
        for _, path, documentation in ranked:
            doc_anchor = documentation["evidence"]
            if path in seen_sources or doc_anchor["id"] in seen_passages:
                continue
            lines = self.source_lines(path)
            if not lines:
                continue
            evidence = self.anchor(path, 1, min(20, len(lines)))
            if evidence:
                decls = self._file_symbols[path]
                body_terms = _terms(documentation["text"])
                query = _terms(documentation["section"]) | (
                    {term for term in MECHANISM_WORDS if _mentions_operation(body_terms, term)}
                )
                candidates = []
                for decl in decls:
                    words = _terms(decl["name"])
                    if decl["symbolKind"] not in {"function", "theorem", "contract", "provider"} or not query & words:
                        continue
                    score = 6 * len(query & words) + 3 * self._public_shape(decl)
                    score += min(4, len(words & MECHANISM_WORDS) * 2)
                    score -= 12 * decl["name"].startswith(("test_", "proves_", "rejects_"))
                    if decl["name"] in {"new", "main", "copy"}:
                        score -= 4
                    candidates.append((score, decl))
                implementation = []
                for _, decl in sorted(candidates, key=lambda item: (-item[0], item[1]["line"]))[:2]:
                    end = self._symbol_excerpt_end(decl, lines, 23)
                    source = self.anchor(path, decl["line"], end)
                    if source:
                        implementation.append({"name": decl["name"], "sourceEvidence": source})
                result.append({
                    "path": path, "classification": "documentation-reference", "evidence": evidence,
                    "documentationEvidence": doc_anchor, "implementation": implementation,
                    "declarations": [
                        {"name": item["name"], "kind": item["symbolKind"], "line": item["line"]}
                        for item in decls[:18]
                    ],
                })
                seen_sources.add(path)
                seen_passages.add(doc_anchor["id"])
            if len(result) >= limit:
                break
        return result

    def _manifest_entries(self):
        entries = []
        paths = sorted(
            (name for name in self.files if PurePosixPath(name).name.lower() in MANIFEST_NAMES),
            key=lambda name: (_penalty(name), name.count("/"), name),
        )
        for path in paths[:40]:
            lines = self.source_lines(path)
            if not lines:
                continue
            parent = PurePosixPath(path).parent
            targets = set()
            exports = set()
            declaration = None
            if PurePosixPath(path).name == "package.json":
                try:
                    fields = json.loads("\n".join(lines))
                except (TypeError, ValueError, RecursionError):
                    continue
                if not isinstance(fields, dict):
                    continue
                bin_field = fields.get("bin")
                values = list(bin_field.values()) if isinstance(bin_field, dict) else [bin_field]
                values.extend(fields.get(k) for k in ("main", "module", "types"))
                export_values = _export_paths(fields.get("exports"))
                values.extend(export_values)
                for value in values:
                    if isinstance(value, str):
                        target = _local_link(path, value)
                        if target in self.files:
                            targets.add(target)
                            if value in export_values:
                                exports.add(target)
                        elif target:
                            # A JS package can declare emitted files excluded
                            # from Git. Correlate conventional source locations.
                            prefix = str(parent) + "/" if str(parent) != "." else ""
                            relative = target.removeprefix(prefix)
                            source = re.sub(r"^(?:dist|build|lib|out)/", "src/", relative)
                            stem = PurePosixPath(source).with_suffix("")
                            for extension in (".ts", ".tsx", ".mts", ".js", ".jsx", ".mjs"):
                                candidate = prefix + str(stem) + extension
                                if candidate in self.files:
                                    targets.add(candidate)
                                    if value in export_values:
                                        exports.add(candidate)
                declaration = next(
                    (i for i, line in enumerate(lines, 1) if re.search(r'"(?:bin|main|module|types|exports)"\s*:', line)),
                    None,
                )
            else:
                for i, line in enumerate(lines, 1):
                    match = re.match(r'^\s*(?:path|entry|entrypoint)\s*=\s*["\']([^"\']+)["\']', line)
                    if match:
                        target = _local_link(path, match.group(1))
                        if target in self.files:
                            targets.add(target)
                            declaration = i
                for name in ("src/main.rs", "src/lib.rs", "src/main.truss", "main.truss", "main.go"):
                    target = str(parent / name)
                    if target in self.files:
                        targets.add(target)
            if targets:
                start = declaration or 1
                evidence = self.anchor(path, start, min(start + 4, len(lines)))
                if evidence:
                    bounded_targets = sorted(targets)[:8]
                    excerpts = []
                    for target in bounded_targets:
                        target_lines = self.source_lines(target) or ()
                        match = next(
                            (i for i, line in enumerate(target_lines, 1) if ENTRY_LINE.search(line)),
                            1,
                        )
                        target_source = self.anchor(target, max(1, match - 2), min(match + 11, len(target_lines)))
                        if target_source:
                            excerpts.append(target_source)
                    manifest = {
                        "path": path, "targets": bounded_targets, "evidence": evidence,
                        "targetEvidence": excerpts,
                    }
                    if exports:
                        manifest["exportTargets"] = sorted(exports)[:8]
                    entries.append(manifest)
        return entries

    def _public_shape(self, symbol):
        return bool(re.search(r"\b(?:pub|public|export)\b", symbol.get("evidence", "")))

    def _candidate_score(self, symbol, category, query):
        path = symbol["file"]
        name = symbol["name"]
        kind = symbol["symbolKind"]
        stem = PurePosixPath(path).stem.lower()
        if kind not in {"function", "provider", "contract", "theorem", "class", "interface"}:
            return None
        words = _terms(name)
        relevance = _terms(path) | words
        name_match = words & query
        filename_match = relevance & query
        if query and not filename_match:
            return None
        score = 12 * len(name_match) + 3 * len(filename_match)
        reasons = []
        if name_match or filename_match:
            reasons.append("Matches requested operation terms")
        penalty = _penalty(path)
        score -= penalty
        score += min(9, self._reference_counts[path] * 3)
        if self._reference_counts[path]:
            reasons.append("Linked from repository documentation")
        elif path in self._doc_references:
            score += 4
            reasons.append("Linked from selected supporting documentation")
        if self._public_shape(symbol):
            score += 3
            reasons.append("Public declaration syntax")
        if category == "entrypoint":
            if path in self._entrypoint_targets:
                score += 11
                reasons.append("Path identified by a package manifest")
            if name.lower() in ENTRY_NAMES:
                score += 8
                reasons.append("Conventional entry declaration")
            if stem in ENTRY_STEMS:
                score += 6
                reasons.append("Conventional entry file")
            if not reasons or not (path in self._entrypoint_targets or name.lower() in ENTRY_NAMES or stem in ENTRY_STEMS):
                return None
        else:
            actions = words & MECHANISM_WORDS
            score += min(12, len(actions) * 6)
            score += 6 if kind == "function" else 0
            if actions:
                reasons.append("Named source operation")
            if kind in {"contract", "theorem"}:
                score += 3
                reasons.append(f"Source {kind} declaration")
            if name.lower() in {"main", "new", "test", "default", "fmt", "clone"}:
                score -= 9
            if stem == "build" or path.endswith(("build.rs", "build.gradle")):
                score -= 6
            if re.search(r"\.d\.(?:ts|mts|cts)$", path):
                score -= 8
            if relevance & self._documented_terms:
                score += min(5, len(relevance & self._documented_terms))
        score -= min(4, path.count("/"))
        return score, reasons

    def _symbol_excerpt_end(self, symbol, lines, span):
        start = symbol["line"]
        end = min(len(lines), start + span)
        next_line = next(
            (item["line"] for item in self._file_symbols[symbol["file"]] if item["line"] > start),
            end + 1,
        )
        if next_line > start + 1:
            end = min(end, next_line - 1)
        while end > start and not lines[end - 1].strip():
            end -= 1
        return end

    def _ranked_symbols(self, limit, category, query=""):
        self._index_documentation()
        terms = _terms(query)
        ranked = []
        for symbol in self.symbols:
            points = self._candidate_score(symbol, category, terms)
            if points is not None:
                score, reasons = points
                ranked.append((score, symbol["file"], symbol["line"], symbol["id"], reasons, symbol))
        ranked.sort(key=lambda item: (-item[0], item[1], item[2], item[3]))
        # Inspect a bounded pool to prefer excerpts showing actual decisions and
        # data transformations over tiny adapters and declaration-only matches.
        with_evidence = []
        files_examined = Counter()
        for score, path, line, _, reasons, symbol in ranked[: max(100, 15 * limit)]:
            if files_examined[path] >= 6:
                continue
            files_examined[path] += 1
            lines = self.source_lines(path)
            if not lines:
                continue
            start = line
            end = self._symbol_excerpt_end(symbol, lines, 17 if category == "entrypoint" else 28)
            evidence = self.anchor(path, start, end)
            if evidence is None:
                continue
            steps = len(MECHANISM_LINE.findall(evidence["excerpt"]))
            if category == "operation":
                score += min(8, steps * 2)
            with_evidence.append({
                **symbol, "score": score, "reasons": reasons, "sourceEvidence": evidence,
                "scopeId": symbol["id"], "scopeKey": _scope_key(symbol["id"]),
                "related": self._related_to_file(path),
            })
        with_evidence.sort(key=lambda item: (-item["score"], item["file"], item["line"], item["id"]))
        result = []
        count = Counter()
        small_library = len(self.symbols) <= 100 and any(
            manifest.get("exportTargets") for manifest in self._manifest_entrypoints
        )
        for item in with_evidence:
            declaration = item["sourceEvidence"]["excerpt"].split("\n", 1)[0]
            public_export = small_library and re.search(r"\b(?:pub|public|export)\b", declaration)
            file_limit = 5 if public_export else 2 if query else 1
            if count[item["file"]] >= file_limit:
                continue
            result.append(item)
            count[item["file"]] += 1
            if len(result) >= limit:
                break
        return result

    def entrypoints(self, limit=12, query=""):
        return self._ranked_symbols(limit, "entrypoint", query)

    def operations(self, limit=12, query=""):
        return self._ranked_symbols(limit, "operation", query)

    @staticmethod
    def _relation(edge):
        return {
            "from": edge["from"], "to": edge["to"], "relation": edge["relation"],
            "classification": "declared-reference" if edge["method"] == "declared-reference" else "lexical-reference",
            "resolved": edge["resolved"], "path": edge["file"], "line": edge["line"],
        }

    def _related_to_file(self, path):
        return [
            self._relation(edge) for edge in self._file_edges[path]
            if edge["relation"] not in {"belongs-to-package", "declares-package"}
        ][:4]

    def neighbors(self, path, name=None):
        """Return a bounded sample of reference locations around an indexed file or symbol."""
        if path not in self.files:
            return []
        identities = {row["id"] for row in self._file_symbols[path] if name is None or row["name"] == name}
        if name is None:
            identities.add(self.files[path]["id"])
        if not identities:
            return []
        incoming, outgoing = [], []
        for edge in self.edges:
            if edge["relation"] in {"belongs-to-package", "declares-package"}:
                continue
            if edge["from"] in identities or (name is None and edge["file"] == path):
                outgoing.append(edge)
            elif edge["to"] in identities:
                incoming.append(edge)
        result = []
        for direction, rows in (("outgoing", outgoing), ("incoming", incoming)):
            rows.sort(key=lambda edge: (not edge["resolved"], edge["file"], edge["line"], edge["id"]))
            result.extend({**self._relation(edge), "direction": direction} for edge in rows[:8])
        return result

    def relationships(self, limit=16):
        priorities = {"implements": 9, "binds-provider": 8, "requires": 7, "imports": 6, "published-evidence-for": 5}
        candidates = []
        for edge in self.edges:
            if edge["relation"] in priorities:
                score = priorities[edge["relation"]] + 2 * edge["resolved"] - _penalty(edge["file"])
                score += min(3, self._reference_counts[edge["file"]])
                candidates.append((score, edge))
        candidates.sort(key=lambda item: (-item[0], item[1]["file"], item[1]["line"], item[1]["id"]))
        result = []
        seen = set()
        for _, edge in candidates:
            key = (edge["file"], edge["relation"])
            if key in seen:
                continue
            anchor = self.anchor(edge["file"], edge["line"], edge["line"])
            if anchor is None:
                continue
            relation = {**self._relation(edge), "evidence": anchor}
            result.append(relation)
            seen.add(key)
            if len(result) >= limit:
                break
        return result

    @property
    def roles(self):
        """Candidate roles. Their evidence describes indicators, not verified behavior."""
        if self._roles is not None:
            return self._roles
        self._index_documentation()
        role_specs = (
            ("compiler", "Language or compiler", ({"compiler", "toolchain"}, {"compiler", "parser", "lexer", "codegen", "lowering"})),
            ("service", "Service or API", ({"server", "service", "api"}, {"server", "services", "service", "routes", "api"})),
            ("application", "User application", ({"frontend", "browser", "react", "interface"}, {"frontend", "web", "app", "ui", "pages", "views"})),
            ("library", "Reusable library", ({"library", "sdk", "bindings"}, {"lib", "library", "packages", "sdk"})),
            ("automation", "Command or automation", ({"cli", "workflow", "command"}, {"cli", "bin", "scripts", "workflows"})),
        )
        eligible = [path for path in self.files if _penalty(path) <= 5]
        docs = self.documentation(24)
        found = []
        for kind, label, (doc_terms, path_terms) in role_specs:
            source_paths = sorted(
                (path for path in eligible
                 if (set(PurePosixPath(path).parts[:-1]) | {PurePosixPath(path).stem.lower()}) & path_terms),
                key=lambda path: (_penalty(path), path.count("/"), path),
            )
            matched_docs = [d for d in docs if _terms(d["section"] + " " + d["text"]) & doc_terms]
            score = min(8, len(source_paths)) + min(6, len(matched_docs) * 2)
            if not source_paths or (not matched_docs and len(source_paths) < 3) or score < 4:
                continue
            reasons = []
            evidence = []
            if matched_docs:
                reasons.append(f"Project documentation discusses {', '.join(sorted(doc_terms & _terms(matched_docs[0]['section'] + ' ' + matched_docs[0]['text'])))}.")
                evidence.append(matched_docs[0]["evidence"])
            for path in source_paths:
                symbols = self._file_symbols[path]
                if symbols:
                    e = self.anchor(path, symbols[0]["line"], symbols[0]["line"])
                    if e:
                        evidence.append(e)
                        reasons.append(f"Source declaration in {path}.")
                        break
            if evidence:
                found.append({"kind": kind, "label": label, "score": score, "reasons": reasons, "evidence": evidence})
        exported = next((item for item in self._manifest_entrypoints if item.get("exportTargets")), None)
        if exported and not any(role["kind"] == "library" for role in found):
            found.append({
                "kind": "library", "label": "Reusable library", "score": 5,
                "reasons": ["The package manifest declares public exports."],
                "evidence": [exported["evidence"]],
            })
        if not found:
            docs_only = not self.symbols and bool(docs)
            found.append({
                "kind": "documentation" if docs_only else "unspecified",
                "label": "Documentation-oriented repository" if docs_only else "Repository role requires interpretation",
                "score": 0, "reasons": [],
                "evidence": [docs[0]["evidence"]] if docs_only else [],
            })
        self._roles = sorted(found, key=lambda role: (-role["score"], role["kind"]))
        return self._roles

    def context(self):
        """Produce a JSON-ready sample for interpretation above the inventory."""
        self._index_documentation()
        target_terms = set()
        for item in self.documentation(10):
            terms = _terms(item["path"] + " " + item["section"])
            target_terms.update(term for term in MECHANISM_WORDS if _mentions_operation(terms, term))
        focused = {}
        for term in sorted(target_terms)[:8]:
            candidates = self.operations(1, term)
            if candidates:
                focused[term] = candidates
        return {
            "repository": self.meta["repo"], "title": self.meta["name"], "commit": self.meta["commit"],
            "snapshotSha256": self.meta["snapshotSha256"], "coverage": self.summary,
            "root": self.root, "areas": self.areas[:20], "roles": self.roles,
            "documentation": self.documentation(14), "manifestEntrypoints": self._manifest_entrypoints[:5],
            "documentedExamples": self.doc_examples(), "referencedSources": self.referenced_sources(),
            "entrypoints": self.entrypoints(7), "operations": self.operations(10),
            "relatedOperations": focused, "relationships": self.relationships(8),
            "provenance": {
                "method": "pinned-source-selection",
                "runtimeTrace": False,
                "relationshipInterpretation": "Declared and lexical references are not resolved runtime calls.",
            },
        }
