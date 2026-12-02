"""Guest publication engagement, isolated from crawl and book state."""
from contextlib import contextmanager
import hashlib
import hmac
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time
from urllib.parse import parse_qs

PREFIX = '/api/crawl/engagement'
COOKIE = '__Host-code_chapters_reader'
TOKEN = re.compile(r'[A-Za-z0-9_-]{43}')
KEY = re.compile(r'(?:[0-9a-f]{2}){1,140}')


class EngagementError(Exception):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def invalid(message='This reader action could not be accepted.'):
    raise EngagementError('invalid_engagement', message)


class EngagementStore:
    def __init__(self, path, clock=time.time):
        self.path, self.clock = Path(path), clock
        if self.path.is_symlink():
            raise ValueError('Reader state must be a regular private file')
        with self.connection() as db:
            db.executescript('''
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS reader_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS readers (id TEXT PRIMARY KEY, csrf TEXT NOT NULL, created REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS reactions (repository TEXT, reader TEXT, liked INTEGER NOT NULL DEFAULT 0,
                    starred INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(repository,reader));
                CREATE TABLE IF NOT EXISTS views (repository TEXT, reader TEXT, bucket INTEGER, created REAL,
                    PRIMARY KEY(repository,reader,bucket));
                CREATE TABLE IF NOT EXISTS shares (repository TEXT, reader TEXT, bucket INTEGER,
                    PRIMARY KEY(repository,reader,bucket));
                CREATE TABLE IF NOT EXISTS comments (id INTEGER PRIMARY KEY AUTOINCREMENT, repository TEXT NOT NULL,
                    reader TEXT NOT NULL, name TEXT NOT NULL, body TEXT NOT NULL, request_id TEXT NOT NULL,
                    created REAL NOT NULL, deleted INTEGER NOT NULL DEFAULT 0, UNIQUE(repository,reader,request_id));
                CREATE INDEX IF NOT EXISTS comments_publication ON comments(repository,deleted,id);
                CREATE TABLE IF NOT EXISTS reader_limits (scope TEXT NOT NULL, created REAL NOT NULL);
                CREATE INDEX IF NOT EXISTS reader_limits_scope ON reader_limits(scope,created);
            ''')
            db.execute('INSERT OR IGNORE INTO reader_meta VALUES (?,?)', ('ip_salt', secrets.token_hex(32)))
            self.salt = db.execute("SELECT value FROM reader_meta WHERE key='ip_salt'").fetchone()[0]

    @contextmanager
    def connection(self, write=False):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        os.chmod(self.path, 0o600)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA busy_timeout=5000')
        try:
            if write:
                db.execute('BEGIN IMMEDIATE')
            yield db
            if write:
                db.execute('COMMIT')
        except BaseException:
            if db.in_transaction:
                db.execute('ROLLBACK')
            raise
        finally:
            db.close()

    def ip_key(self, ip):
        return hmac.new(self.salt.encode(), ip.encode(), hashlib.sha256).hexdigest()

    def limit(self, db, scope, maximum, seconds):
        now = self.clock()
        count = db.execute('SELECT count(*) FROM reader_limits WHERE scope=? AND created>?', (scope, now-seconds)).fetchone()[0]
        if count >= maximum:
            raise EngagementError('reader_rate_limit', 'Please wait a little before trying again.', 429)
        db.execute('INSERT INTO reader_limits VALUES (?,?)', (scope, now))
        db.execute('DELETE FROM reader_limits WHERE created<?', (now-86400,))

    def reader(self, token, ip, *, create=False):
        with self.connection(write=create) as db:
            if token and TOKEN.fullmatch(token):
                identifier = hashlib.sha256(token.encode()).hexdigest()
                row = db.execute('SELECT * FROM readers WHERE id=?', (identifier,)).fetchone()
                if row:
                    return dict(row), None
            if not create:
                raise EngagementError('reader_expired', 'Refresh this page to continue.', 403)
            self.limit(db, 'reader:' + ip, 60, 3600)
            token = secrets.token_urlsafe(32)
            reader = {'id': hashlib.sha256(token.encode()).hexdigest(), 'csrf': secrets.token_urlsafe(32), 'created': self.clock()}
            db.execute('INSERT INTO readers VALUES (:id,:csrf,:created)', reader)
            return reader, token

    def summary(self, reader, repository=None):
        # Separate aggregate scans avoid multiplying comments, views, and reactions in a join.
        result = {}
        with self.connection() as db:
            for table, fields, suffix in [('views', 'count(*) AS views', ''), ('shares', 'count(*) AS shares', ''),
                    ('comments', 'count(*) AS comments', ' WHERE deleted=0'),
                    ('reactions', 'sum(liked) AS likes,sum(starred) AS stars', '')]:
                for row in db.execute(f'SELECT repository,{fields} FROM {table}{suffix} GROUP BY repository'):
                    result.setdefault(row['repository'], {}).update({k: int(row[k] or 0) for k in row.keys() if k != 'repository'})
            for row in db.execute('SELECT repository,liked,starred FROM reactions WHERE reader=?', (reader['id'],)):
                result.setdefault(row['repository'], {}).update(liked=bool(row['liked']), starred=bool(row['starred']))
        def complete(value):
            return {'views': 0, 'likes': 0, 'stars': 0, 'shares': 0, 'comments': 0, 'liked': False, 'starred': False, **value}
        return complete(result.get(repository, {})) if repository else {key: complete(value) for key, value in result.items()}

    def comments(self, repository, reader, before=None):
        with self.connection() as db:
            rows = list(db.execute('SELECT * FROM comments WHERE repository=? AND deleted=0 AND id<? ORDER BY id DESC LIMIT 21',
                                   (repository, before or 9223372036854775807)))
        return {'items': [{'id': row['id'], 'name': row['name'], 'body': row['body'],
                           'createdAt': row['created'], 'isOwn': row['reader'] == reader['id']} for row in reversed(rows[:20])],
                'hasMore': len(rows) > 20}

    def mutate(self, repository, reader, action, value, ip, *, count_view=True):
        with self.connection(write=True) as db:
            if action == 'view':
                if value:
                    invalid()
                if count_view:
                    db.execute('INSERT OR IGNORE INTO views VALUES (?,?,?,?)', (repository, reader['id'], int(self.clock()//1800), self.clock()))
            elif action == 'reaction':
                if set(value) != {'kind', 'active'} or value['kind'] not in ('like', 'star') or type(value['active']) is not bool:
                    invalid()
                self.limit(db, 'reaction:' + ip, 120, 60)
                column = 'liked' if value['kind'] == 'like' else 'starred'
                db.execute('INSERT OR IGNORE INTO reactions(repository,reader) VALUES (?,?)', (repository, reader['id']))
                db.execute(f'UPDATE reactions SET {column}=? WHERE repository=? AND reader=?', (int(value['active']), repository, reader['id']))
            elif action == 'share':
                if value:
                    invalid()
                self.limit(db, 'share:' + ip, 60, 60)
                db.execute('INSERT OR IGNORE INTO shares VALUES (?,?,?)', (repository, reader['id'], int(self.clock()//86400)))
            elif action == 'comments':
                if set(value) != {'name', 'body', 'requestId', 'website'} or any(not isinstance(v, str) for v in value.values()):
                    invalid()
                name, body = ' '.join(value['name'].split()), value['body'].strip()
                if (not 1 <= len(name) <= 60 or len(name.encode()) > 120 or not 1 <= len(body) <= 1000 or len(body.encode()) > 3000
                        or value['website'] or not re.fullmatch(r'[A-Za-z0-9_-]{16,80}', value['requestId'])
                        or any(ord(c) < 32 and c not in '\n\t' for c in body)):
                    invalid('Enter a name and a comment of up to 1,000 characters.')
                old = db.execute('SELECT id FROM comments WHERE repository=? AND reader=? AND request_id=?',
                                 (repository, reader['id'], value['requestId'])).fetchone()
                if not old:
                    self.limit(db, 'comment-minute:' + ip, 3, 60)
                    self.limit(db, 'comment-hour:' + ip, 15, 3600)
                    db.execute('INSERT INTO comments(repository,reader,name,body,request_id,created) VALUES (?,?,?,?,?,?)',
                               (repository, reader['id'], name, body, value['requestId'], self.clock()))
            elif re.fullmatch(r'comments/[1-9][0-9]{0,15}', action):
                if value:
                    invalid()
                changed = db.execute('UPDATE comments SET deleted=1 WHERE id=? AND repository=? AND reader=? AND deleted=0',
                                     (int(action.split('/')[1]), repository, reader['id'])).rowcount
                if not changed:
                    raise EngagementError('comment_missing', 'This comment could not be removed.', 404)
            else:
                raise EngagementError('engagement_missing', 'Reader action not found.', 404)


def handle(handler, path, query):
    """Serve only this namespace; the caller's normal bounded HTTP parser is reused."""
    store = handler.app.engagement
    method = handler.command
    parts = path.removeprefix(PREFIX).strip('/').split('/') if path != PREFIX else []
    key = parts[0] if parts else None
    action = '/'.join(parts[1:])
    repository = None
    if key:
        try:
            if not KEY.fullmatch(key):
                raise ValueError()
            repository = bytes.fromhex(key).decode('ascii')
            if not re.fullmatch(r'[a-z0-9-]{1,39}/[a-z0-9_.-]{1,100}', repository) or not handler.app.published(repository):
                raise ValueError()
        except (ValueError, UnicodeError):
            raise EngagementError('publication_missing', 'This publication is unavailable.', 404) from None
    if method not in ('GET', 'POST'):
        raise EngagementError('method_not_allowed', 'This reader action is not supported.', 405)
    token = ''
    cookies = handler.headers.get_all('Cookie', [])
    if len(cookies) == 1:
        values = [part.strip().partition('=')[2] for part in cookies[0].split(';') if part.strip().partition('=')[0] == COOKIE]
        if len(values) == 1:
            token = values[0]
    raw_ip = handler.client_address[0]
    trusted_header = handler.app.config.get('trustedClientIpHeader')
    if trusted_header:
        values = handler.headers.get_all(trusted_header, [])
        if len(values) != 1:
            raise EngagementError('client_address', 'Client address could not be verified.', 400)
        raw_ip = values[0]
    try:
        raw_ip = str(ipaddress.ip_address(raw_ip))
    except ValueError:
        raise EngagementError('client_address', 'Client address could not be verified.', 400) from None
    ip = store.ip_key(raw_ip)
    reader, minted = store.reader(token, ip, create=method == 'GET')
    headers = [('Set-Cookie', f'{COOKIE}={minted}; Path=/; Secure; HttpOnly; SameSite=Lax; Max-Age=31536000')] if minted else []
    if method == 'POST':
        if not repository or query or handler.headers.get_all('Origin', []) != [handler.app.origin]:
            raise EngagementError('request_origin', 'Send reader actions from this publication.', 403)
        csrf = handler.headers.get_all('X-Reader-CSRF', [])
        if len(csrf) != 1 or not hmac.compare_digest(csrf[0], reader['csrf']):
            raise EngagementError('reader_expired', 'Refresh this page to continue.', 403)
        value = handler._body()
        handler.body_timer.cancel()
        # QA and known machine clients can use every control without inflating reading counts.
        agent = handler.headers.get('User-Agent', '').lower()
        human = not any(word in agent for word in ('headless', 'bot', 'crawl', 'verifier', 'playwright', 'curl', 'python', 'node'))
        store.mutate(repository, reader, action, value, ip, count_view=human)
    elif action and action != 'comments':
        raise EngagementError('engagement_missing', 'Reader action not found.', 404)
    before = None
    if query:
        fields = parse_qs(query, keep_blank_values=True)
        if method != 'GET' or action != 'comments' or set(fields) != {'before'} or len(fields['before']) != 1 or not re.fullmatch(r'[1-9][0-9]{0,15}', fields['before'][0]):
            invalid()
        before = int(fields['before'][0])
    response = {'schema': 'code-chapters-engagement-v1', 'csrfToken': reader['csrf']}
    if repository:
        response['publication'] = store.summary(reader, repository)
        if action.startswith('comments') or not action:
            response.update(store.comments(repository, reader, before))
    else:
        response['publications'] = {name.encode().hex(): value for name, value in store.summary(reader).items()}
    handler._json(200, response, headers)
