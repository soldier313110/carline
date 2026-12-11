from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from .config import TEHRAN
from .domain import ContactIn
from .prompts import Prompt


SCHEMA = '''
CREATE TABLE contacts (
  id INTEGER PRIMARY KEY, phone TEXT NOT NULL UNIQUE, label TEXT NOT NULL DEFAULT '',
  language TEXT NOT NULL CHECK(language IN ('fa','en')),
  status TEXT NOT NULL DEFAULT 'eligible' CHECK(status IN ('eligible','answered','opt-out')),
  answered_day TEXT, created_at TEXT NOT NULL
);
CREATE TABLE jobs (
  day TEXT PRIMARY KEY, started_at TEXT NOT NULL, source TEXT NOT NULL,
  eligible INTEGER NOT NULL, started INTEGER NOT NULL DEFAULT 0, skipped INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE calls (
  id TEXT PRIMARY KEY, contact_id INTEGER NOT NULL REFERENCES contacts(id), phone TEXT NOT NULL,
  local_day TEXT NOT NULL, source TEXT NOT NULL, language TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'active',
  started_at TEXT NOT NULL, last_activity TEXT NOT NULL, ended_at TEXT,
  prompt_version TEXT NOT NULL, prompt_digest TEXT NOT NULL, engine TEXT NOT NULL, engine_model TEXT NOT NULL,
  revision INTEGER NOT NULL DEFAULT 0, clarifications INTEGER NOT NULL DEFAULT 0,
  intent_json TEXT, evidence_json TEXT, gate TEXT NOT NULL DEFAULT 'pending', reason TEXT, end_trigger TEXT,
  UNIQUE(contact_id,local_day)
);
CREATE INDEX call_recent ON calls(started_at DESC);
CREATE UNIQUE INDEX one_active_call ON calls(contact_id) WHERE status='active';
CREATE TABLE turns (
  call_id TEXT NOT NULL REFERENCES calls(id), seq INTEGER NOT NULL,
  role TEXT NOT NULL CHECK(role IN ('agent','caller')), text TEXT NOT NULL,
  at TEXT NOT NULL, channel TEXT NOT NULL, quality TEXT, asr_score REAL, action TEXT,
  PRIMARY KEY(call_id,seq)
);
CREATE TABLE preferences (
  call_id TEXT PRIMARY KEY REFERENCES calls(id), phone TEXT NOT NULL,
  prompt_version TEXT NOT NULL, intent TEXT NOT NULL CHECK(intent='prefer'),
  make TEXT, body_type TEXT, model TEXT, budget TEXT, complete INTEGER NOT NULL CHECK(complete=1),
  created_at TEXT NOT NULL, CHECK(make IS NOT NULL OR body_type IS NOT NULL OR model IS NOT NULL)
);
'''


class Problem(Exception):
    def __init__(self, status, code, detail):
        super().__init__(detail)
        self.status, self.code, self.detail = status, code, detail


def now_utc():
    return datetime.now(timezone.utc)


def timestamp(now):
    return now.astimezone(timezone.utc).isoformat(timespec='milliseconds')


def local_day(now):
    return now.astimezone(TEHRAN).date().isoformat()


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


class Store:
    def __init__(self, path: Path):
        self.path = path

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as con:
            con.execute('PRAGMA journal_mode=WAL')
            con.execute('BEGIN IMMEDIATE')
            version = con.execute('PRAGMA user_version').fetchone()[0]
            if version == 0:
                for statement in SCHEMA.strip().split(';'):
                    if statement.strip():
                        con.execute(statement)
                con.execute('PRAGMA user_version=1')
            elif version != 1:
                raise RuntimeError('Unsupported SQLite schema version')
            con.commit()

    @contextmanager
    def connection(self, write=False):
        con = sqlite3.connect(self.path, timeout=8, isolation_level=None)
        con.row_factory = sqlite3.Row
        con.execute('PRAGMA foreign_keys=ON')
        try:
            if write:
                con.execute('BEGIN IMMEDIATE')
            yield con
            if write:
                con.commit()
        except BaseException:
            if con.in_transaction:
                con.rollback()
            raise
        finally:
            con.close()

    def add_contact(self, contact: ContactIn, now=None):
        try:
            with self.connection(write=True) as con:
                return con.execute('INSERT INTO contacts(phone,label,language,created_at) VALUES (?,?,?,?) RETURNING *',
                                   (contact.phone, contact.label, contact.language, timestamp(now or now_utc()))).fetchone()
        except sqlite3.IntegrityError as exc:
            raise Problem(409, 'duplicate_contact', 'این شماره قبلاً در فهرست ثبت شده است.') from exc

    def update_contact(self, contact_id, status, now):
        with self.connection(write=True) as con:
            c = con.execute('SELECT * FROM contacts WHERE id=?', (contact_id,)).fetchone()
            if not c:
                raise Problem(404, 'not_on_list', 'شماره در فهرست مجاز نیست.')
            if status == 'eligible' and c['status'] != 'eligible':
                raise Problem(409, 'cannot_reenable', 'انصراف دائمی است؛ وضعیت پاسخ‌داده در روز بعد خودکار تغییر می‌کند.')
            if status == 'opt-out':
                con.execute("UPDATE contacts SET status='opt-out',answered_day=NULL WHERE id=?", (contact_id,))
                active = con.execute("SELECT * FROM calls WHERE contact_id=? AND status='active'", (contact_id,)).fetchone()
                if active:
                    self.finish_locked(con, active, now, {'phone': active['phone'], 'intent': 'opt-out', 'make': None,
                                       'body_type': None, 'model': None, 'budget': None, 'complete': False}, {},
                                       'opt-out', 'contact_opt_out', 'operator_opt_out', False)
            return dict(con.execute('SELECT * FROM contacts WHERE id=?', (contact_id,)).fetchone())

    def _roll_day(self, con, now):
        con.execute("UPDATE contacts SET status='eligible',answered_day=NULL WHERE status='answered' AND answered_day<?", (local_day(now),))

    def _expire(self, con, now):
        old = con.execute("SELECT * FROM calls WHERE status='active' AND last_activity<=?",
                          (timestamp(now - timedelta(minutes=20)),)).fetchall()
        for call in old:
            has_speech = con.execute("SELECT 1 FROM turns WHERE call_id=? AND role='caller' AND text<>'' LIMIT 1", (call['id'],)).fetchone()
            intent = {'phone': call['phone'], 'intent': 'unclear', 'make': None, 'body_type': None,
                      'model': None, 'budget': None, 'complete': False}
            self.finish_locked(con, call, now, intent, {}, 'blocked', 'idle_timeout' if has_speech else 'no_answer', 'timeout', bool(has_speech))

    def maintain(self, now):
        with self.connection(write=True) as con:
            self._expire(con, now)
            self._roll_day(con, now)

    def _reserve(self, con, contact, prompt: Prompt, engine, model, now, source, opening):
        if not contact:
            raise Problem(404, 'not_on_list', 'شماره در فهرست مجاز نیست.')
        if contact['status'] != 'eligible':
            raise Problem(409, 'not_eligible', 'شماره پاسخ داده یا از تماس انصراف داده است.')
        if con.execute("SELECT 1 FROM calls WHERE contact_id=? AND (local_day=? OR status='active')", (contact['id'], local_day(now))).fetchone():
            raise Problem(409, 'already_attempted', 'برای این شماره امروز تماس ثبت شده یا تماس فعالی وجود دارد.')
        key = uuid4().hex
        at = timestamp(now)
        con.execute('''INSERT INTO calls(id,contact_id,phone,local_day,source,language,started_at,last_activity,
                       prompt_version,prompt_digest,engine,engine_model) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (key, contact['id'], contact['phone'], local_day(now), source, contact['language'], at, at,
                     prompt.version, prompt.digest, engine, model))
        self.append(con, key, 1, 'agent', opening[contact['language']]['opening'], at, 'tts', action='opening')
        return key

    def start_call(self, phone, prompt, engine, model, now, opening):
        with self.connection(write=True) as con:
            self._expire(con, now)
            self._roll_day(con, now)
            contact = con.execute('SELECT * FROM contacts WHERE phone=?', (phone,)).fetchone()
            return self._reserve(con, contact, prompt, engine, model, now, 'manual', opening)

    def run_job(self, prompt, engine, model, now, source, opening):
        with self.connection(write=True) as con:
            self._expire(con, now)
            self._roll_day(con, now)
            day = local_day(now)
            existing = con.execute('SELECT * FROM jobs WHERE day=?', (day,)).fetchone()
            if existing:
                return {'already_run': True, 'job': dict(existing), 'call_ids': []}
            contacts = con.execute("SELECT * FROM contacts WHERE status='eligible' ORDER BY id").fetchall()
            started = []
            for c in contacts:
                try:
                    started.append(self._reserve(con, c, prompt, engine, model, now, source, opening))
                except Problem as exc:
                    if exc.code != 'already_attempted':
                        raise
            con.execute('INSERT INTO jobs(day,started_at,source,eligible,started,skipped) VALUES (?,?,?,?,?,?)',
                        (day, timestamp(now), source, len(contacts), len(started), len(contacts)-len(started)))
            return {'already_run': False, 'job': dict(con.execute('SELECT * FROM jobs WHERE day=?', (day,)).fetchone()), 'call_ids': started}

    @staticmethod
    def append(con, call_id, seq, role, text, at, channel, quality=None, score=None, action=None):
        con.execute('INSERT INTO turns VALUES (?,?,?,?,?,?,?,?,?)', (call_id, seq, role, text, at, channel, quality, score, action))

    @staticmethod
    def require_call(con, key):
        call = con.execute('SELECT * FROM calls WHERE id=?', (key,)).fetchone()
        if not call:
            raise Problem(404, 'unknown_call', 'تماس پیدا نشد.')
        return call

    @staticmethod
    def current(con, key, rev):
        call = Store.require_call(con, key)
        if call['status'] != 'active' or call['revision'] != rev:
            raise Problem(409, 'stale_call', 'تماس تغییر کرده یا پایان یافته است. آن را دوباره باز کنید.')
        return call

    def detail(self, key):
        with self.connection() as con:
            con.execute('BEGIN')
            call = self.require_call(con, key)
            turns = con.execute('SELECT seq,role,text,at,channel,quality,asr_score,action FROM turns WHERE call_id=? ORDER BY seq', (key,))
            pref = con.execute('SELECT * FROM preferences WHERE call_id=?', (key,)).fetchone()
            result = dict(call)
            result['transcript'] = [dict(turn) for turn in turns]
            result['intent'] = json.loads(result.pop('intent_json') or 'null')
            result['evidence'] = json.loads(result.pop('evidence_json') or '{}')
            result['row'] = dict(pref) if pref else None
            return result

    @staticmethod
    def finish_locked(con, call, now, intent, evidence, gate, reason, trigger, answered):
        at = timestamp(now)
        key = call['id']
        con.execute('''UPDATE calls SET status='ended', ended_at=?,last_activity=?, revision=revision+1,
                       intent_json=?,evidence_json=?,gate=?,reason=?,end_trigger=? WHERE id=?''',
                    (at, at, encode(intent), encode(evidence), gate, reason, trigger, key))
        if intent['intent'] == 'opt-out':
            con.execute("UPDATE contacts SET status='opt-out',answered_day=NULL WHERE id=?", (call['contact_id'],))
        elif answered:
            con.execute("UPDATE contacts SET status='answered',answered_day=? WHERE id=? AND status='eligible'", (local_day(now), call['contact_id']))
        if gate == 'passed' and intent['complete']:
            con.execute('''INSERT INTO preferences(call_id,phone,prompt_version,intent,make,body_type,model,budget,complete,created_at)
                          VALUES (?,?,?,?,?,?,?,?,?,?)''',
                        (key, call['phone'], call['prompt_version'], intent['intent'], intent['make'], intent['body_type'],
                         intent['model'], intent['budget'], 1, at))

    def overview(self, now):
        self.maintain(now)
        with self.connection() as con:
            con.execute('BEGIN')
            contacts = [dict(c) for c in con.execute('SELECT * FROM contacts ORDER BY id DESC')]
            jobs = [dict(j) for j in con.execute('SELECT * FROM jobs ORDER BY day DESC LIMIT 20')]
            calls = [dict(c) for c in con.execute('''SELECT calls.id,phone,contact_id,label,calls.language,calls.status,
                  prompt_version,engine,started_at,ended_at,gate,reason,source,revision
                  FROM calls JOIN (SELECT id AS cid,label FROM contacts) ON cid=contact_id
                  ORDER BY started_at DESC,calls.rowid DESC LIMIT 100''')]
            stats = dict(con.execute('''SELECT count(*) AS total, coalesce(sum(status='active'),0) AS active,
                                     (SELECT count(*) FROM preferences) AS saved FROM calls''').fetchone())
            stats['eligible'] = sum(c['status'] == 'eligible' for c in contacts)
            return {'contacts': contacts, 'jobs': jobs, 'calls': calls, 'stats': stats, 'day': local_day(now)}
