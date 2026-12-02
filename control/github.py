"""Anonymous GitHub acquisition with fixed hosts and bounded, nonexecuting Git work."""
from dataclasses import dataclass, fields
import json
import os
from pathlib import Path
import re
import signal
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


class CrawlError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


_COORDINATE = re.compile(r'[a-z0-9](?:[a-z0-9-]{0,38})/[a-z0-9_][a-z0-9._-]{0,99}')


def normalize_repository(value):
    if not isinstance(value, str) or len(value) > 300:
        raise CrawlError('invalid_repository', 'Enter a public GitHub owner/repository or HTTPS repository URL.')
    value = value.strip()
    if value.startswith('https://'):
        try:
            url = urllib.parse.urlsplit(value)
        except ValueError:
            raise CrawlError('invalid_repository', 'Enter a valid public github.com repository URL.') from None
        if url.netloc.lower() != 'github.com' or url.query or url.fragment:
            raise CrawlError('invalid_repository', 'Only public github.com repository URLs are accepted.')
        value = url.path.strip('/')
    value = value.lower()
    if value.endswith('.git'):
        value = value[:-4]
    if not _COORDINATE.fullmatch(value) or value.split('/')[1] in ['.', '..'] or value.endswith('.'):
        raise CrawlError('invalid_repository', 'Enter a public GitHub owner/repository or HTTPS repository URL.')
    return value


class _GitHubRedirect(urllib.request.HTTPRedirectHandler):
    max_redirections = 3
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urllib.parse.urlsplit(newurl)
        if parsed.scheme != 'https' or parsed.netloc != 'api.github.com' or not parsed.path.startswith('/repos/'):
            raise CrawlError('github_redirect', 'GitHub returned an unsupported repository redirect.')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def resolve_public_repository(value):
    coordinate = normalize_repository(value)
    request = urllib.request.Request('https://api.github.com/repos/' + coordinate,
        headers={'Accept': 'application/vnd.github+json', 'User-Agent': 'CodeCrawl/1.0', 'X-GitHub-Api-Version': '2022-11-28'})
    try:
        with urllib.request.build_opener(_GitHubRedirect()).open(request, timeout=10) as response:
            payload = response.read(1048577)
            if len(payload) > 1048576:
                raise CrawlError('github_response_limit', 'GitHub repository metadata exceeded its size limit.')
            data = json.loads(payload)
    except urllib.error.HTTPError as error:
        if error.code in [403, 429]:
            raise CrawlError('github_unavailable', 'GitHub is rate limited. Please try again later.') from None
        raise CrawlError('repository_unavailable', 'That public GitHub repository could not be found.') from None
    except (OSError, ValueError, urllib.error.URLError):
        raise CrawlError('github_unavailable', 'GitHub could not be reached. Please try again later.') from None
    if not isinstance(data, dict):
        raise CrawlError('github_unavailable', 'GitHub returned invalid repository metadata.')
    canonical = normalize_repository(data.get('full_name'))
    identifier, branch = data.get('id'), data.get('default_branch')
    if (data.get('private') is not False or data.get('visibility') != 'public' or data.get('disabled')
            or not isinstance(identifier, int) or isinstance(identifier, bool) or identifier <= 0
            or not isinstance(branch, str) or not branch or len(branch.encode()) > 255
            or any(ord(c) < 32 or ord(c) == 127 for c in branch)):
        raise CrawlError('repository_unavailable', 'Only available public GitHub repositories can be crawled.')
    return {'repository': canonical, 'github_id': identifier, 'default_branch': branch,
            'clone_url': 'https://github.com/' + canonical + '.git', 'visibility': 'public',
            'checked_at': int(time.time())}


@dataclass(frozen=True)
class Limits:
    maxCloneBytes: int = 268435456
    maxSourceBytes: int = 134217728
    maxFileBytes: int = 16777216
    maxFiles: int = 10000
    maxSnapshotBytes: int = 50331648
    maxBundleBytes: int = 805306368
    maxWorkBytes: int = 2147483648
    maxRssBytes: int = 1073741824
    maxWallSeconds: int = 900
    fetchSeconds: int = 180
    maxLogBytes: int = 2097152
    minFreeDiskBytes: int = 10737418240

    @classmethod
    def from_config(cls, value):
        if not isinstance(value, dict) or set(value) - {field.name for field in fields(cls)}:
            raise ValueError('unknown crawl resource limit')
        if any(not isinstance(v, int) or isinstance(v, bool) or v <= 0 for v in value.values()):
            raise ValueError('crawl limits must be positive integer bounds')
        result = cls(**value)
        if result.maxSnapshotBytes >= 67108864 or result.maxFiles > 100000:
            raise ValueError('crawl limits exceed the native operating envelope')
        return result


def clean_environment(extra=None):
    result = {'PATH': os.defpath, 'LANG': 'en_US.UTF-8',
              'GIT_TERMINAL_PROMPT': '0', 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null',
              'GIT_NO_LAZY_FETCH': '1'}
    if extra:
        result.update(extra)
    return result


def directory_bytes(root, stop_after=None):
    total = 0
    pending = [Path(root)]
    while pending:
        directory = pending.pop()
        with os.scandir(directory) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    pending.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=False):
                    total += entry.stat(follow_symlinks=False).st_size
                    if stop_after is not None and total > stop_after:
                        return total
    return total


def group_rss_bytes(group):
    output = subprocess.check_output(['/bin/ps', '-axo', 'pgid=,rss='], text=True, timeout=3)
    return sum(int(row[1]) * 1024 for line in output.splitlines() if len(row := line.split()) == 2 and row[0] == str(group))


def path_bytes(path, bound):
    path = Path(path)
    return path.stat().st_size if path.is_file() else directory_bytes(path, bound)


def signal_group(group, number):
    try:
        os.killpg(group, number)
    except ProcessLookupError:
        pass
    except PermissionError:
        # Parent and watchdog can race during group retirement. Ignore EPERM
        # only when a fresh process snapshot proves no live members remain.
        # Live/unknown authority failures are never hidden by a broad catch.
        output = subprocess.check_output(['/bin/ps', '-axo', 'pgid=,stat='], text=True, timeout=3)
        rows = [line.split() for line in output.splitlines() if line.strip()]
        if not rows or any(len(fields) != 2 or not fields[0].isdigit() for fields in rows):
            raise
        if any(fields[0] == str(group) and not fields[1].startswith('Z') for fields in rows):
            raise


def run_bounded(command, *, work_root, limits, timeout, stdout=None, env=None, progress=None, budget_root=None, budget_bytes=None, pass_fds=()):
    """No shell, inherited credentials, unbounded output, or surviving child group."""
    root = Path(work_root); log = root / 'process.log'
    started = time.monotonic(); next_check = started
    parent_read, parent_write = os.pipe()
    guarded = [sys.executable, str(Path(__file__).with_name('child_guard.py')), '--parent-fd', str(parent_read),
               '--pass-fds', ','.join(str(fd) for fd in pass_fds), '--max-seconds', str(timeout), '--', *[str(arg) for arg in command]]
    with log.open('ab') as errors:
        try:
            child = subprocess.Popen(guarded, stdin=subprocess.DEVNULL,
                stdout=stdout if stdout is not None else errors, stderr=errors,
                env=clean_environment(env), start_new_session=True, pass_fds=(parent_read, *pass_fds))
        except BaseException:
            os.close(parent_read); os.close(parent_write)
            raise
        os.close(parent_read)
        try:
            while child.poll() is None:
                now = time.monotonic()
                if now - started > timeout:
                    raise CrawlError('job_timeout', 'The crawl exceeded its time limit.')
                if now >= next_check:
                    if (shutil.disk_usage(root).free < limits.minFreeDiskBytes + limits.maxWorkBytes
                            or directory_bytes(root, limits.maxWorkBytes) > limits.maxWorkBytes
                            or log.stat().st_size > limits.maxLogBytes
                            or group_rss_bytes(child.pid) > limits.maxRssBytes):
                        raise CrawlError('resource_limit', 'The repository exceeded the crawl resource limits.')
                    if budget_root is not None and Path(budget_root).exists() and path_bytes(budget_root, budget_bytes) > budget_bytes:
                        raise CrawlError('resource_limit', 'The repository exceeded the crawl resource limits.')
                    if progress:
                        progress()
                    next_check = now + 1
                time.sleep(0.1)
            if child.returncode:
                if time.monotonic() - started >= timeout:
                    raise CrawlError('job_timeout', 'The crawl exceeded its time limit.')
                raise CrawlError('process_failed', 'The repository could not be processed within the supported crawl limits.')
        finally:
            os.close(parent_write)
            # A process may exit while a descendant still owns pipes/files. Retire the group.
            signal_group(child.pid, signal.SIGTERM)
            try:
                child.wait(timeout=2)
            except subprocess.TimeoutExpired:
                signal_group(child.pid, signal.SIGKILL); child.wait()
            signal_group(child.pid, signal.SIGKILL)
        if directory_bytes(root, limits.maxWorkBytes) > limits.maxWorkBytes:
            raise CrawlError('resource_limit', 'The repository exceeded the crawl storage limit.')
        if budget_root is not None and Path(budget_root).exists() and path_bytes(budget_root, budget_bytes) > budget_bytes:
            raise CrawlError('resource_limit', 'The repository exceeded the crawl resource limits.')


def fetch_snapshot(repository, destination, *, work_root, limits, progress=None, timeout=None):
    coordinate = normalize_repository(repository['repository'])
    if repository.get('visibility') != 'public' or repository.get('clone_url') != 'https://github.com/' + coordinate + '.git':
        raise CrawlError('invalid_repository', 'Repository public-source identity is invalid.')
    destination = Path(destination)
    command = ['/usr/bin/git', '-c', 'protocol.allow=never', '-c', 'protocol.https.allow=always', '-c', 'protocol.http.allow=always',
        '-c', 'credential.helper=', '-c', 'core.askPass=/usr/bin/false', '-c', 'core.hooksPath=/dev/null',
        '-c', 'http.extraHeader=Authorization:', '-c', 'http.cookieFile=/dev/null', '-c', 'http.saveCookies=false', '-c', 'http.followRedirects=false',
        'clone', '--bare', '--depth=1', '--single-branch', '--no-tags', '--quiet', '--template=', '--',
        repository['clone_url'], str(destination)]
    from .anonymous_git import anonymous_transport
    with anonymous_transport(repository['clone_url'], limits.maxCloneBytes, min(timeout or limits.fetchSeconds, limits.fetchSeconds)) as local_url:
        command[-2] = local_url
        run_bounded(command, work_root=work_root, limits=limits, timeout=min(timeout or limits.fetchSeconds, limits.fetchSeconds),
                    progress=progress, budget_root=destination, budget_bytes=limits.maxCloneBytes)
    subprocess.run(['/usr/bin/git', '-C', str(destination), 'remote', 'set-url', 'origin', repository['clone_url']],
                   env=clean_environment(), check=True, timeout=10)
    commit = subprocess.check_output(['/usr/bin/git', '-C', str(destination), 'rev-parse', '--verify', 'HEAD^{commit}'],
        env=clean_environment(), timeout=10, text=True).strip()
    if not re.fullmatch(r'(?:[0-9a-f]{40}|[0-9a-f]{64})', commit):
        raise CrawlError('invalid_commit', 'GitHub did not provide a canonical source commit.')
    inventory = Path(work_root) / 'preflight.tree'
    with inventory.open('wb') as output:
        run_bounded(['/usr/bin/git', '-C', destination, 'ls-tree', '-rlz', '--full-tree', commit],
                    work_root=work_root, limits=limits, timeout=30, stdout=output, progress=progress,
                    budget_root=inventory, budget_bytes=33554432)
    if inventory.stat().st_size > 33554432:
        raise CrawlError('resource_limit', 'The repository file inventory exceeds the crawl limit.')
    count = total = 0
    for row in inventory.read_bytes().split(b'\0'):
        if not row:
            continue
        match = re.fullmatch(rb'(100644|100755|120000|160000) (blob|commit) ([0-9a-f]{40}|[0-9a-f]{64}) +([0-9]+|-)\t(.+)', row, re.S)
        if not match:
            raise CrawlError('unsupported_tree', 'The repository contains an unsupported Git tree entry.')
        mode, _, _, size, raw = match.groups()
        try:
            path = raw.decode('utf-8'); parts = path.split('/')
            safe = (len(raw) <= 900 and all(p and p not in ['.', '..'] and p.lower() != '.git' and len(p.encode()) <= 255 for p in parts)
                    and not any(ord(c) < 32 or ord(c) == 127 or c in '\\%?#' for c in path))
        except UnicodeDecodeError:
            safe = False
        if not safe:
            raise CrawlError('unsupported_path', 'The repository contains source paths unsupported by the public reader.')
        count += 1
        if mode in [b'100644', b'100755']:
            if not size.isdigit() or int(size) > limits.maxFileBytes:
                raise CrawlError('resource_limit', 'A source file exceeds the crawl size limit.')
            total += int(size)
        if count > limits.maxFiles or total > limits.maxSourceBytes:
            raise CrawlError('resource_limit', 'The repository exceeds the source file or byte limits.')
    return dict(repository, commit=commit, files=count, source_bytes=total)
