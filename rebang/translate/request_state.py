"""Private coordination for translation requests shared by multiple processes.

Provision once with create() in a dedicated private directory outside build inputs
and outputs. Opening an existing store never creates or repairs it. The seal
checks for accidental damage, not replacement with an intact older snapshot;
never roll this store back independently of the requests sent through it.

'failed' means the server refused the request before translating or billing it, so
the row may be claimed again. 'unknown' may have been billed and is never reclaimed.
Versions only grow, and version % 4 records the attempt without a schema change:
1 = first attempt in progress, 2 = it settled, 3 = its one truncation retry in
progress, 0 = that retry settled. Reclaiming a failed row adds 3 to return to the
refused attempt (2 -> 5, 4 -> 7), so a refusal neither spends nor renews the retry.
"""

import hashlib
import json
import os
import re
import secrets
import sqlite3
import stat
import threading
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from time import sleep


_SCHEMA = """CREATE TABLE requests (
    key TEXT PRIMARY KEY,
    version INTEGER NOT NULL CHECK (version >= 1),
    status TEXT NOT NULL CHECK (status IN ('in_progress', 'completed', 'failed', 'unknown')),
    nonce TEXT CHECK ((status = 'in_progress') = (nonce IS NOT NULL)),
    translation TEXT CHECK ((status = 'completed') = (translation IS NOT NULL))
) WITHOUT ROWID"""
_SEAL_SCHEMA = "CREATE TABLE seal (id INTEGER PRIMARY KEY CHECK (id = 1), digest TEXT NOT NULL)"
_SEGMENTS_SCHEMA = """CREATE TABLE segments (
    key TEXT PRIMARY KEY,
    text TEXT NOT NULL,
    source TEXT NOT NULL,
    target TEXT NOT NULL
) WITHOUT ROWID"""
_LEGACY_SCHEMA = [(_SCHEMA,), (_SEAL_SCHEMA,)]
_QUEUE_SCHEMA = [*_LEGACY_SCHEMA, (_SEGMENTS_SCHEMA,)]
_SURROGATE = re.compile('[\ud800-\udfff]')


class StoreUnavailable(RuntimeError):
    """The store could not confirm the operation. Do not send a request."""


class StoreLocked(StoreUnavailable):
    """Only SQLite lock contention is eligible for local retry."""


_StoreLocked = StoreLocked

DEFAULT_TIMEOUT = 10.0
DEFAULT_LOCK_WAIT_LIMIT = 60.0
_CLAIM_RETRY_DELAYS = (0.10, 0.25, None)
_FINISH_RETRY_DELAYS = (0.20, 0.50, None)
_WRITE_LOCKS_GUARD = threading.Lock()
_WRITE_LOCKS: dict[Path, threading.Lock] = {}


def _write_lock_for(path: Path) -> threading.Lock:
    key = Path(os.path.realpath(path))
    with _WRITE_LOCKS_GUARD:
        lock = _WRITE_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _WRITE_LOCKS[key] = lock
        return lock


def _decode_private_text(raw: bytes) -> str:
    # SQLite's default decoder can include malformed private TEXT in the error.
    try:
        return raw.decode('utf-8')
    except UnicodeDecodeError:
        pass
    raise StoreUnavailable('Invalid UTF-8 in private request store')


def _digest(db, *, has_queue):
    digest = hashlib.sha256()

    def add_rows(query, types):
        for row in db.execute(query):
            if any(not isinstance(value, expected) for value, expected in zip(row, types)):
                raise StoreUnavailable('Invalid value type in private request store')
            # JSON escapes embedded newlines, leaving an unambiguous row boundary.
            digest.update(json.dumps(row, separators=(',', ':')).encode('ascii') + b'\n')

    nullable_text = (str, type(None))
    add_rows('SELECT key, version, status, nonce, translation FROM requests ORDER BY key',
             (str, int, str, nullable_text, nullable_text))
    if has_queue:
        # Bind queue existence into the seal, even when the queue is empty.
        digest.update(b'segments\n')
        add_rows('SELECT key, text, source, target FROM segments ORDER BY key', (str, str, str, str))
    return digest.hexdigest()


def _segment_input(value: str) -> str:
    if issubclass(type(value), str):
        # Read the backing string directly, not through the subclass's hooks.
        plain = str.__str__(value)
        if plain and not _SURROGATE.search(plain):
            return plain
    raise ValueError('Segment requires nonempty Unicode text and both languages')


@dataclass(frozen=True)
class Segment:
    key: str
    text: str
    source: str
    target: str


@dataclass(frozen=True)
class RequestState:
    status: str
    version: int


@dataclass(frozen=True)
class ClaimTicket:
    key: str
    version: int
    nonce: str


@dataclass(frozen=True)
class Claim:
    state: RequestState
    ticket: ClaimTicket | None = None


def request_key(text: str, source: str, target: str) -> str:
    """Hash the exact source text and ordered language pair."""
    encoded = json.dumps([text, source, target], ensure_ascii=False, separators=(',', ':'))
    return hashlib.sha256(encoded.encode('utf-8', errors='surrogatepass')).hexdigest()


class RequestStore:
    def __init__(
        self,
        path: Path,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        deadline: float | None = None,
        clock=None,
        lock_wait_limit: float | None = None,
    ):
        self.path = Path(path).absolute()
        self.timeout = max(0.0, float(timeout))
        self.deadline = deadline
        self._clock = clock or time.time
        if lock_wait_limit is None:
            self.lock_wait_limit = DEFAULT_LOCK_WAIT_LIMIT if self.timeout > 0 else 0.0
        else:
            self.lock_wait_limit = max(0.0, float(lock_wait_limit))

    def _remaining_wait(self) -> float | None:
        if self.deadline is None:
            return None
        return max(0.0, self.deadline - self._clock())

    def _bounded(self, limit: float) -> float:
        rem = self._remaining_wait()
        return limit if rem is None else min(limit, rem)

    def _refresh_busy_timeout(self, db) -> None:
        if self.deadline is None:
            return
        timeout_ms = int(self._bounded(self.timeout) * 1000)
        db.execute(f'PRAGMA busy_timeout = {timeout_ms}')

    def _run_with_lock_retry(self, delays, op):
        for delay in delays:
            try:
                return op()
            except StoreLocked:
                if delay is None:
                    raise
                rem = self._remaining_wait()
                if rem is not None and rem <= 0:
                    raise
                sleep(delay if rem is None else min(delay, rem))

    @classmethod
    def create(cls, path: Path) -> 'RequestStore':
        """Explicitly initialize a new file. Any existing path is an error."""
        store = cls(path)
        try:
            os.close(os.open(store.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        except OSError as exc:
            raise StoreUnavailable('Cannot create private request store') from exc
        with store._transaction(initialize=True) as db:
            db.execute(_SCHEMA)
            db.execute(_SEAL_SCHEMA)
            db.execute(_SEGMENTS_SCHEMA)
            db.execute('INSERT INTO seal VALUES (1, ?)', (_digest(db, has_queue=True),))
        return store

    @contextmanager
    def _transaction(self, *, write=False, initialize=False, require_queue=False):
        write_lock = _write_lock_for(self.path) if (write or initialize) else None
        acquired = False
        try:
            if write_lock is not None:
                wait_budget = self._bounded(self.lock_wait_limit)
                acquired = (
                    write_lock.acquire(blocking=False)
                    if wait_budget <= 0
                    else write_lock.acquire(timeout=wait_budget)
                )
                if not acquired:
                    raise StoreLocked('Private request store locked')
            info = self.path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                raise StoreUnavailable('Request store must be an owner-only regular file')
            uri = self.path.as_uri() + '?mode=rw'
            sqlite_timeout = self._bounded(self.timeout)
            with closing(sqlite3.connect(uri, uri=True, timeout=sqlite_timeout)) as db, db:
                db.text_factory = _decode_private_text
                db.execute('BEGIN IMMEDIATE' if write or initialize else 'BEGIN')
                self._refresh_busy_timeout(db)
                has_queue = initialize
                if not initialize:
                    schema = db.execute('SELECT sql FROM sqlite_schema ORDER BY name').fetchall()
                    has_queue = schema == _QUEUE_SCHEMA
                    if not has_queue and schema != _LEGACY_SCHEMA:
                        raise StoreUnavailable('Invalid request store schema')
                    if require_queue and not has_queue:
                        raise StoreUnavailable('Legacy request store has no private segment queue')
                    if db.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
                        raise StoreUnavailable('Invalid request store contents')
                    if db.execute('SELECT id, digest FROM seal').fetchall() != [(1, _digest(db, has_queue=has_queue))]:
                        raise StoreUnavailable('Private request store seal does not match')
                yield db
                if write and db.total_changes:
                    db.execute('UPDATE seal SET digest = ? WHERE id = 1', (_digest(db, has_queue=has_queue),))
                self._refresh_busy_timeout(db)
        except sqlite3.Error as exc:
            code = getattr(exc, 'sqlite_errorcode', 0) & 0xff
            if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise StoreLocked('Private request store locked') from exc
            raise StoreUnavailable('Private request store unavailable') from exc
        except OSError as exc:
            raise StoreUnavailable('Private request store unavailable') from exc
        finally:
            if acquired:
                write_lock.release()

    def register_segment(self, text: str, source: str, target: str) -> Segment:
        """Register exact private input without claiming or sending a request."""
        text, source, target = map(_segment_input, (text, source, target))
        entry = Segment(request_key(text, source, target), text, source, target)
        with self._transaction(write=True, require_queue=True) as db:
            db.execute('INSERT INTO segments VALUES (?, ?, ?, ?) ON CONFLICT(key) DO NOTHING',
                       (entry.key, text, source, target))
            if self._segment(db, entry.key) != entry:
                raise StoreUnavailable('Conflicting private segment input')
        return entry

    @staticmethod
    def _segment(db, key):
        row = db.execute('SELECT key, text, source, target FROM segments WHERE key = ?', (key,)).fetchone()
        return Segment(*row) if row is not None else None

    def segment(self, key: str) -> Segment | None:
        """Read registered input for a trusted private caller, regardless of request state."""
        with self._transaction(require_queue=True) as db:
            return self._segment(db, key)

    def pending_segments(self) -> list[Segment]:
        """Snapshot claimable input in key order; callers still need a claim ticket."""
        with self._transaction(require_queue=True) as db:
            return [Segment(*row) for row in db.execute('''
                SELECT s.key, s.text, s.source, s.target
                FROM segments AS s
                WHERE NOT EXISTS (SELECT 1 FROM requests AS r WHERE r.key = s.key AND r.status != 'failed')
                ORDER BY s.key
            ''')]

    @staticmethod
    def _state(db, key):
        row = db.execute('SELECT status, version FROM requests WHERE key = ?', (key,)).fetchone()
        return RequestState(*row) if row else None

    def state(self, key: str) -> RequestState | None:
        """Ordinary read view. Includes only status and version."""
        with self._transaction() as db:
            return self._state(db, key)

    def claim(self, key: str) -> Claim:
        """Return a send ticket only for a committed claim of a new or refused request."""
        return self.claim_batch([key])[0]

    def claim_batch(self, keys) -> list[Claim]:
        """Check state and claim within one write transaction; commit authorizes dispatch."""
        key_list = list(keys)

        def attempt():
            claims = []
            with self._transaction(write=True) as db:
                for key in key_list:
                    current = self._state(db, key)
                    if current is not None and current.status != 'failed':
                        claims.append(Claim(current))
                        continue
                    version = 1 if current is None else current.version + 3  # See the module docstring.
                    ticket = ClaimTicket(key, version, secrets.token_hex(16))
                    db.execute('''
                        INSERT INTO requests (key, version, status, nonce) VALUES (?, ?, 'in_progress', ?)
                        ON CONFLICT(key) DO UPDATE
                        SET version = excluded.version, status = excluded.status, nonce = excluded.nonce
                    ''', (ticket.key, ticket.version, ticket.nonce))
                    claims.append(Claim(RequestState('in_progress', ticket.version), ticket))
            return claims

        return self._run_with_lock_retry(_CLAIM_RETRY_DELAYS, attempt)

    def claim_retry_batch(self, keys) -> list[ClaimTicket | None]:
        """Consume retry permission for missing slots confirmed by the live runner.

        Only a settled first attempt qualifies (version % 4 = 2). The committed
        transition consumes the permission even if dispatch never returns.
        The store does not infer that an arbitrary unknown came from truncation.
        """
        key_list = list(keys)

        def attempt():
            tickets = []
            with self._transaction(write=True) as db:
                for key in key_list:
                    nonce = secrets.token_hex(16)
                    changed = db.execute('''
                        UPDATE requests SET version = version + 1, status = 'in_progress', nonce = ?
                        WHERE key = ? AND version % 4 = 2 AND status = 'unknown'
                    ''', (nonce, key)).rowcount
                    tickets.append(ClaimTicket(key, self._state(db, key).version, nonce) if changed else None)
            return tickets

        return self._run_with_lock_retry(_CLAIM_RETRY_DELAYS, attempt)

    def claimable_keys(self, keys) -> set[str]:
        """Select new or refused requests from a read snapshot; this does not grant send rights."""
        with self._transaction() as db:
            states = {key: self._state(db, key) for key in keys}
        return {key for key, state in states.items() if state is None or state.status == 'failed'}

    def legacy_unknown_keys(self, keys) -> set[str]:
        """Select first attempts an older runner settled as unknown, whatever the reason."""
        with self._transaction() as db:
            return {key for key in keys if self._state(db, key) == RequestState('unknown', 2)}

    def mark_refused(self, keys) -> None:
        """Let first attempts that a trusted caller proved were refused be claimed again.

        All or nothing: one row in any other state rolls back the whole call.
        """
        with self._transaction(write=True) as db:
            for key in keys:
                # Adding 4 keeps version % 4, so the next claim is a first attempt.
                if db.execute('''
                    UPDATE requests SET version = version + 4, status = 'failed'
                    WHERE key = ? AND version = 2 AND status = 'unknown'
                ''', (key,)).rowcount != 1:
                    raise StoreUnavailable('Request is not an unresolved first attempt')

    def finish(self, ticket: ClaimTicket, status: str, translation: str | None = None) -> bool:
        """Settle the current claim. False means the ticket is no longer valid."""
        return self.finish_batch([(ticket, status, translation)])[0]

    def finish_batch(self, outcomes) -> list[bool]:
        """Settle one batch atomically; retry only local SQLite lock contention."""
        params = []
        for ticket, status, translation in outcomes:
            if status == 'completed':
                if not isinstance(translation, str) or not translation:
                    raise ValueError('Completion requires private translation text')
            elif status not in ('failed', 'unknown') or translation is not None:
                raise ValueError('Invalid claim outcome')
            params.append((status, translation, ticket.key, ticket.version, ticket.nonce))
        if not params:
            return []
        def attempt():
            with self._transaction(write=True) as db:
                return [db.execute('''
                    UPDATE requests
                    SET version = version + 1, status = ?, nonce = NULL, translation = ?
                    WHERE key = ? AND version = ? AND status = 'in_progress' AND nonce = ?
                ''', row).rowcount == 1 for row in params]

        return self._run_with_lock_retry(_FINISH_RETRY_DELAYS, attempt)

    def mark_abandoned(self, key: str, version: int, *, executor_exited: bool) -> bool:
        """Record unknown only after the caller confirms the original executor exited."""
        if executor_exited is not True:
            return False
        with self._transaction(write=True) as db:
            result = db.execute('''
                UPDATE requests
                SET version = version + 1, status = 'unknown', nonce = NULL
                WHERE key = ? AND version = ? AND status = 'in_progress'
            ''', (key, version))
            return result.rowcount == 1

    def backfill(self, key: str, version: int, translation: str) -> bool:
        """Store a private result against the version observed by a trusted caller."""
        if not isinstance(translation, str) or not translation:
            raise ValueError('Backfill requires private translation text')
        with self._transaction(write=True) as db:
            result = db.execute('''
                UPDATE requests
                SET version = version + 1, status = 'completed', nonce = NULL, translation = ?
                WHERE key = ? AND version = ?
            ''', (translation, key, version))
            return result.rowcount == 1

    def private_result(self, key: str) -> str | None:
        """Read the private result for a trusted caller. Never feed the ordinary cache."""
        with self._transaction() as db:
            row = db.execute('SELECT translation FROM requests WHERE key = ?', (key,)).fetchone()
            return row[0] if row else None
