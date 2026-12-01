"""SQLite 适配层：本环境没有 PostgreSQL 服务端，用内存 SQLite 跑领域逻辑。

生产代码使用 psycopg + PostgreSQL（见 migrations/*.sql）。这里仅把少量 PG 专有
写法翻译成等价 SQLite 写法，并提供与 psycopg 类似的连接/游标接口，以便在无
数据库服务端的环境里验证业务规则。Postgres 方言本身由 sqlglot 单独校验。
"""
import json
import re
import sqlite3
from contextlib import contextmanager

from psycopg.types.json import Jsonb


def _rewrite_filter_clause(sql: str) -> str:
    """count(*) FILTER (WHERE X) -> sum(CASE WHEN X THEN 1 ELSE 0 END)，括号配对处理。"""
    marker = " FILTER (WHERE "
    while marker in sql:
        start = sql.index(marker)
        depth = 0
        end = None
        for idx in range(start + len(" FILTER "), len(sql)):
            if sql[idx] == "(":
                depth += 1
            elif sql[idx] == ")":
                depth -= 1
                if depth == 0:
                    end = idx
                    break
        inner = sql[start + len(marker):end]
        head = sql[:start].replace("count(*)", "sum(CASE", 1)
        sql = head + f" WHEN {inner} THEN 1 ELSE 0 END)" + sql[end + 1:]
    return sql


def translate(sql: str) -> str:
    s = sql.replace(" FOR UPDATE SKIP LOCKED", "").replace(" FOR UPDATE", "")
    s = s.replace("now()", "current_timestamp")
    s = re.sub(r"\bboolean\b", "integer", s)
    s = re.sub(r"\btimestamptz\b", "timestamp", s)
    s = re.sub(r"\bbigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY\b",
               "integer PRIMARY KEY AUTOINCREMENT", s)
    s = re.sub(r"\bchar\(64\)", "text", s)
    s = re.sub(r"::jsonb", "", s)
    s = s.replace("%s", "?")
    return _rewrite_filter_clause(s)


class WrappedCursor:
    def __init__(self, raw: sqlite3.Cursor):
        self.raw = raw

    def execute(self, sql, params=None):
        params = list(params or [])
        # 展开 psycopg 的 code = ANY(%s) 列表参数为 SQLite 的 IN (?, ...)，须在通用翻译前处理
        if "= ANY(%s)" in sql:
            rebuilt = []
            for p in params:
                if isinstance(p, (list, tuple)):
                    placeholders = ",".join("?" for _ in p)
                    sql = sql.replace("= ANY(%s)", f"IN ({placeholders})", 1)
                    rebuilt.extend(p)
                else:
                    rebuilt.append(p)
            params = rebuilt
        fixed = [
            json.dumps(p.obj) if isinstance(p, Jsonb) else p for p in params
        ]
        self.raw.execute(translate(sql), fixed)
        return self

    def executemany(self, sql, seq):
        self.raw.executemany(translate(sql), [
            [json.dumps(p.obj) if isinstance(p, Jsonb) else p for p in row] for row in seq
        ])
        return self

    def fetchone(self):
        row = self.raw.fetchone()
        return dict(row) if row is not None else None

    def fetchall(self):
        return [dict(r) for r in self.raw.fetchall()]

    @property
    def rowcount(self):
        return self.raw.rowcount

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class WrappedConn:
    def __init__(self, raw):
        self.raw = raw

    def execute(self, sql, params=None):
        return WrappedCursor(self.raw.cursor()).execute(sql, params)

    def executemany(self, sql, seq):
        return WrappedCursor(self.raw.cursor()).executemany(sql, seq)

    def cursor(self):
        return WrappedCursor(self.raw.cursor())

    @contextmanager
    def transaction(self):
        try:
            yield self
            self.raw.commit()
        except Exception:
            self.raw.rollback()
            raise


SCHEMA = """
CREATE TABLE users (
    id integer PRIMARY KEY AUTOINCREMENT,
    username text NOT NULL UNIQUE,
    password text NOT NULL,
    role text NOT NULL CHECK (role IN ('admin','operator','viewer')),
    active integer NOT NULL DEFAULT 1);
CREATE TABLE audit_events (
    id integer PRIMARY KEY AUTOINCREMENT,
    request_id text NOT NULL UNIQUE,
    actor text, method text NOT NULL, path text NOT NULL,
    status integer NOT NULL, happened_at timestamp NOT NULL DEFAULT current_timestamp);
CREATE TABLE manuscripts (code text PRIMARY KEY, anonymous_title text NOT NULL, abstract text NOT NULL);
CREATE TABLE sealed_affiliations (
    manuscript text PRIMARY KEY REFERENCES manuscripts(code),
    organisation text NOT NULL, operator_note text NOT NULL);
CREATE TABLE topic_references (
    code text PRIMARY KEY, synopsis text NOT NULL,
    topic text NOT NULL CHECK(topic IN('history','craft','education')));
CREATE TABLE blind_trials (
    id integer PRIMARY KEY AUTOINCREMENT,
    code text NOT NULL UNIQUE, name text NOT NULL,
    status text NOT NULL DEFAULT 'setup' CHECK (status IN ('setup','sealed','published')),
    sealed_at timestamp, published_at timestamp,
    created_by text NOT NULL, created_at timestamp NOT NULL DEFAULT current_timestamp);
CREATE TABLE blind_trial_manuscripts (
    trial integer NOT NULL REFERENCES blind_trials(id),
    manuscript text NOT NULL REFERENCES manuscripts(code),
    final_topic text CHECK (final_topic IN ('history','craft','education')),
    PRIMARY KEY (trial, manuscript));
CREATE TABLE blind_trial_models (
    id integer PRIMARY KEY AUTOINCREMENT,
    trial integer NOT NULL REFERENCES blind_trials(id),
    model_key text NOT NULL,
    algorithm text NOT NULL CHECK (algorithm IN ('char_nb','word_nb')),
    description text NOT NULL,
    corpus_sha256 text NOT NULL,
    sample_count integer NOT NULL DEFAULT 0 CHECK (sample_count >= 0),
    UNIQUE (trial, model_key));
CREATE TABLE blind_trial_training (
    trial integer NOT NULL REFERENCES blind_trials(id),
    model integer NOT NULL REFERENCES blind_trial_models(id),
    reference text NOT NULL REFERENCES topic_references(code),
    topic text NOT NULL, synopsis text NOT NULL,
    PRIMARY KEY (model, reference));
CREATE TABLE blind_editor_labels (
    id integer PRIMARY KEY AUTOINCREMENT,
    trial integer NOT NULL REFERENCES blind_trials(id),
    manuscript text NOT NULL REFERENCES manuscripts(code),
    editor text NOT NULL,
    topic text NOT NULL CHECK (topic IN ('history','craft','education')),
    submitted_at timestamp NOT NULL DEFAULT current_timestamp,
    UNIQUE (trial, manuscript, editor));
CREATE TABLE blind_adjudications (
    trial integer NOT NULL REFERENCES blind_trials(id),
    manuscript text NOT NULL REFERENCES manuscripts(code),
    topic text NOT NULL CHECK (topic IN ('history','craft','education')),
    adjudicator text NOT NULL, decided_at timestamp NOT NULL DEFAULT current_timestamp,
    PRIMARY KEY (trial, manuscript));
CREATE TABLE blind_answer_attempts (
    id integer PRIMARY KEY AUTOINCREMENT,
    model integer NOT NULL REFERENCES blind_trial_models(id),
    manuscript text NOT NULL REFERENCES manuscripts(code),
    status text NOT NULL CHECK (status IN ('queued','answered','abstained','failed')),
    predicted_topic text CHECK (predicted_topic IN ('history','craft','education')),
    detail text NOT NULL DEFAULT '{}',
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    last_error text,
    created_at timestamp NOT NULL DEFAULT current_timestamp,
    updated_at timestamp NOT NULL DEFAULT current_timestamp,
    UNIQUE (model, manuscript));
CREATE INDEX blind_attempts_open ON blind_answer_attempts(model)
    WHERE status IN ('queued','failed');
CREATE TABLE jobs (
    id integer PRIMARY KEY AUTOINCREMENT,
    kind text NOT NULL, payload text NOT NULL,
    status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','succeeded','failed')),
    result text, error text,
    created_at timestamp NOT NULL DEFAULT current_timestamp,
    completed_at timestamp);
"""


@contextmanager
def sqlite_transaction():
    raw = sqlite3.connect(":memory:", check_same_thread=False)
    raw.row_factory = sqlite3.Row
    raw.execute("PRAGMA foreign_keys=ON")
    raw.executescript(SCHEMA)
    conn = WrappedConn(raw)
    try:
        yield conn
        raw.commit()
    finally:
        raw.close()
