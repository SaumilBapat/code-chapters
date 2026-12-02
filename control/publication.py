"""Serialized immutable collection publication; the native reader remains read-only."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import uuid

from .github import CrawlError, Limits, normalize_repository, resolve_public_repository, run_bounded
from deploy.publication_lock import acquire, current_release, require_expected


def _module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec); spec.loader.exec_module(result)
    return result


def _sha(path):
    result = hashlib.sha256()
    with Path(path).open('rb') as source:
        for chunk in iter(lambda: source.read(1048576), b''):
            result.update(chunk)
    return result.hexdigest()


def _atomic(path, value):
    path = Path(path); pending = path.with_name('.' + path.name + '.' + uuid.uuid4().hex)
    with pending.open('x', encoding='utf-8') as output:
        output.write(json.dumps(value, indent=2) + '\n'); output.flush(); os.fsync(output.fileno())
    pending.replace(path)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try: os.fsync(directory)
    finally: os.close(directory)


def find_published(config, repository):
    coordinate = normalize_repository(repository)
    active = current_release(config['deployRoot'], config['channel'])
    index = json.loads((active / 'data/repositories.json').read_bytes())
    for entry in index['repositories']:
        if entry['repository'].lower() == coordinate:
            base = entry['canonicalBasePath']
            if (entry['key'] != coordinate.encode().hex()
                    or not re.fullmatch(r'/(?:[a-z0-9_][a-z0-9._-]*|repos/[a-z0-9-]+/[a-z0-9_][a-z0-9._-]*)', base)):
                raise ValueError('active repository route identity is inconsistent')
            return {'repository': coordinate, 'resultUrl': base + ('' if entry.get('bookAvailable') or entry.get('liveBookAvailable') or config.get('bookGenerationEnabled', True) else '/explore'),
                    'sourceCommit': entry['sourceCommit'], 'snapshotSha256': entry['snapshotSha256'],
                    'releaseId': active.name}
    return None


def _remove_candidate(path):
    # Directory inodes are fresh; source/bin files may be linked to rollback.
    # Never chmod shared file inodes while cleaning a candidate.
    if Path(path).is_symlink():
        raise ValueError('cleanup root must not be a symlink')
    for root, dirs, _ in os.walk(path, followlinks=False):
        os.chmod(root, 0o700)
        for name in dirs:
            if not (Path(root) / name).is_symlink():
                os.chmod(Path(root) / name, 0o700)
    shutil.rmtree(path)


class Publisher:
    def __init__(self, config):
        self.config = config
        self.root = Path(config['deployRoot']).resolve()
        self.project = Path(config['projectRoot']).resolve()
        self.channel = config['channel']
        self.limits = Limits.from_config(config.get('limits', {}))
        if self.channel != 'current':
            raise ValueError('The portable publisher supports the current channel only.')
        expected_port = 4060 if self.channel == 'current' else 4061
        if config['publicationPort'] != expected_port:
            raise ValueError('control publication port differs from channel')
        origin = urllib.parse.urlsplit(config['publicOrigin'])
        if (origin.scheme != 'https' and not (config.get('allowLoopbackHttp') and origin.scheme == 'http' and origin.hostname in ('localhost', '127.0.0.1'))) or origin.path not in ['', '/'] or origin.query or origin.fragment or origin.username:
            raise ValueError('public origin must be a fixed HTTPS origin')

    def find(self, repository):
        return find_published(self.config, repository)

    def verify(self, result):
        active = current_release(self.root, self.channel)
        index = json.loads((active / 'data/repositories.json').read_bytes())
        entry = next((row for row in index['repositories'] if row['repository'] == result['repository']), None)
        if entry is None or entry['sourceCommit'] != result['sourceCommit'] or entry['snapshotSha256'] != result['snapshotSha256']:
            raise CrawlError('publication_changed', 'The published repository changed during verification.')
        origin = self.config['publicOrigin'].rstrip('/')
        def exact(path, expected):
            request = urllib.request.Request(origin + path, headers={'User-Agent': 'CodeCrawlPublicationVerifier/1.0'})
            with urllib.request.urlopen(request, timeout=15) as response:
                payload = response.read(len(expected) + 1)
                if response.status != 200 or payload != expected:
                    raise CrawlError('publication_verification', 'The public repository did not match its validated publication.')
        cohort = active if not entry['storagePrefix'] else active / entry['storagePrefix']
        exact('/api/repositories', (active / 'data/repositories.json').read_bytes())
        exact(entry['apiBasePath'] + '/meta', (cohort / 'data/meta.json').read_bytes())
        exact(entry['apiBasePath'] + '/routes', (cohort / 'data/routes.json').read_bytes())
        exact(entry['canonicalBasePath'], (active / 'web/dist/index.html').read_bytes())
        exact(entry['canonicalBasePath'] + '/explore', (active / 'web/dist/index.html').read_bytes())
        exact(entry['apiBasePath'] + '/catalog', (cohort / 'data/architecture/catalog.json').read_bytes())
        key = entry['rootScopeKey']; parts = [key[i:i + 240] for i in range(0, len(key), 240)]
        scope = (cohort / 'data/architecture/scopes').joinpath(*parts[:-1], parts[-1] + '.json')
        exact(entry['apiBasePath'] + '/scope?id=' + key, scope.read_bytes())
        paths = (cohort / 'data/source-allowlist.txt').read_text().splitlines()
        if paths:
            source = paths[0]
            exact(entry['apiBasePath'] + '/source?path=' + urllib.parse.quote(source, safe=''), (cohort / 'source' / source).read_bytes())
        return result

    def _activate(self, candidate, expected, lock, rollback=False, guard=None, work_root=None):
        command = [sys.executable, str(self.project / 'deploy/activate-release.py'), candidate, '--deploy-root', str(self.root),
                   '--port', str(self.config['publicationPort']), '--require-routes', '--require-collection',
                   '--expected-current', expected, '--lock-fd', str(lock.fileno())]
        if self.channel == 'preview': command.append('--preview')
        if rollback: command.append('--rollback-allow-repository-removal')
        with (self.root / 'receipts' / (candidate + '-' + self.channel + '-worker.log')).open('ab') as log:
            run_bounded(command, work_root=work_root or self.config['workerRoot'], limits=self.limits,
                        timeout=240, stdout=log, progress=guard, pass_fds=(lock.fileno(),))

    def publish(self, bundle, provenance, job_id, checkpoint=None, guard=None):
        bundle = Path(bundle).resolve()
        coordinate = normalize_repository(provenance['repository'])
        with acquire(self.root, guard=guard, timeout=self.limits.maxWallSeconds) as lock:
            if guard: guard()
            previous = current_release(self.root, self.channel)
            existing = self.find(coordinate)
            if existing: return self.verify(existing)
            # Repeat anonymous public visibility immediately before preparing publication.
            fresh = resolve_public_repository(coordinate)
            if fresh['repository'] != coordinate or fresh['github_id'] != provenance['github_id']:
                raise CrawlError('repository_changed', 'The public GitHub repository identity changed during the crawl.')
            meta = json.loads((bundle / 'data/meta.json').read_bytes())
            if meta['repo'] != coordinate or meta['commit'] != provenance['commit']:
                raise CrawlError('source_identity', 'The source bundle differs from its pinned GitHub commit.')
            snapshot = _sha(bundle / 'data/snapshot.ndjson')
            release_id = 'crawl-' + time.strftime('%Y%m%d-%H%M%S', time.gmtime()) + '-' + uuid.uuid4().hex[:12]
            candidate = self.root / 'releases' / release_id
            copied = [0]
            def link(source, destination):
                copied[0] += 1
                if guard and copied[0] % 512 == 0: guard()
                return os.link(source, destination)
            try:
                shutil.copytree(previous, candidate, copy_function=link)
                collection = _module(self.project / 'deploy/build-collection.py', 'crawl_collection')
                collection.build(candidate, [bundle])
                if guard: guard()
                old_proof = previous / 'publication/public-github-repositories.json'
                proof = json.loads(old_proof.read_bytes()) if old_proof.exists() else {'schema': 'code-crawl-public-github-provenance-v1', 'repositories': []}
                proof['repositories'].append({'repository': coordinate, 'githubId': fresh['github_id'], 'visibility': 'public',
                    'sourceCommit': meta['commit'], 'snapshotSha256': snapshot, 'checkedAt': fresh['checked_at'], 'acquisition': 'anonymous-github-https'})
                _atomic(candidate / 'publication/public-github-repositories.json', proof)
                validator = _module(self.project / 'deploy/validate-release.py', 'crawl_release')
                validator.public_provenance(candidate, required=True)
                validation_path = bundle.parent / 'publication-validation.json'
                with validation_path.open('wb') as output:
                    run_bounded([sys.executable, self.project / 'deploy/validate-release.py', candidate, '--require-routes', '--require-collection'],
                        work_root=bundle.parent, limits=self.limits, timeout=240, stdout=output, progress=guard,
                        budget_root=validation_path, budget_bytes=1048576)
                validation = json.loads(validation_path.read_bytes())
                if guard: guard()
                _atomic(candidate / 'publication/crawl-publication.json', {'schema': 'code-crawl-job-publication-v1', 'jobId': job_id,
                    'releaseId': release_id, 'sourceCommit': meta['commit'], 'snapshotSha256': snapshot, 'repository': coordinate,
                    'validation': validation})
                entry = next(row for row in json.loads((candidate / 'data/repositories.json').read_bytes())['repositories'] if row['repository'] == coordinate)
                result = {'repository': coordinate, 'resultUrl': entry['canonicalBasePath'] + ('' if entry.get('bookAvailable') or entry.get('liveBookAvailable') or self.config.get('bookGenerationEnabled', True) else '/explore'),
                          'sourceCommit': meta['commit'], 'snapshotSha256': snapshot, 'releaseId': release_id}
                if checkpoint: checkpoint(result)
                require_expected(self.root, self.channel, previous.name)
                self._activate(release_id, previous.name, lock, guard=guard, work_root=bundle.parent)
                try:
                    self.verify(result)
                except BaseException:
                    # Never replace an unrelated later publisher; the mutex is still held.
                    self._activate(previous.name, release_id, lock, rollback=True, work_root=bundle.parent)
                    raise
                return result
            except BaseException:
                if current_release(self.root, self.channel) == candidate:
                    self._activate(previous.name, release_id, lock, rollback=True, work_root=bundle.parent)
                if current_release(self.root, self.channel) != candidate and candidate.exists():
                    _remove_candidate(candidate)
                raise
