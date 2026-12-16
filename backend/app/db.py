import json
import sqlite3
from contextlib import contextmanager

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS project(id INTEGER PRIMARY KEY, topic TEXT, audience TEXT, duration TEXT, sources TEXT);
CREATE TABLE IF NOT EXISTS sentence(id INTEGER PRIMARY KEY, project_id INTEGER, idx INTEGER, text TEXT,
  source_ids TEXT, type TEXT, status TEXT, reason TEXT, retries INTEGER, released INTEGER);
CREATE TABLE IF NOT EXISTS video(id INTEGER PRIMARY KEY, project_id INTEGER, status TEXT,
  progress TEXT, path TEXT, cover TEXT, error TEXT);
"""


@contextmanager
def connect():
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(SCHEMA)
        _migrate(conn)
        yield conn
        conn.commit()
    finally:
        conn.close()


def _migrate(conn):
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(sentence)")}
    if "reason" not in cols:
        conn.execute("ALTER TABLE sentence ADD COLUMN reason TEXT DEFAULT ''")
    if "retries" not in cols:
        conn.execute("ALTER TABLE sentence ADD COLUMN retries INTEGER DEFAULT 0")
    if "released" not in cols:
        conn.execute("ALTER TABLE sentence ADD COLUMN released INTEGER DEFAULT 0")


def save_project(topic, audience, duration, sources, sentences):
    with connect() as c:
        pid = c.execute("INSERT INTO project(topic,audience,duration,sources) VALUES(?,?,?,?)",
                        (topic, audience, duration, json.dumps(sources, ensure_ascii=False))).lastrowid
        for i, s in enumerate(sentences):
            c.execute("INSERT INTO sentence(project_id,idx,text,source_ids,type,status,reason,retries,released) VALUES(?,?,?,?,?,?,?,?,?)",
                      (pid, i, s["text"], json.dumps(s["source_ids"]), s["type"],
                       s.get("status", "未核查"), s.get("reason", ""), s.get("retries", 0), s.get("released", 0)))
    return get_project(pid)


def get_project(pid):
    with connect() as c:
        p = c.execute("SELECT * FROM project WHERE id=?", (pid,)).fetchone()
        if not p:
            return None
        rows = c.execute("SELECT * FROM sentence WHERE project_id=? ORDER BY idx", (pid,)).fetchall()
    return {**dict(p), "sources": json.loads(p["sources"]),
            "sentences": [{**dict(r), "source_ids": json.loads(r["source_ids"])} for r in rows]}


def get_sentence(sid):
    with connect() as c:
        row = c.execute("SELECT * FROM sentence WHERE id=?", (sid,)).fetchone()
    if not row:
        return None
    return {**dict(row), "source_ids": json.loads(row["source_ids"])}


def update_sentence(sid, text):
    with connect() as c:
        return c.execute("UPDATE sentence SET text=?, status='未核查', reason='', retries=0 WHERE id=?",
                         (text, sid)).rowcount > 0


def set_sentence(sid, text, status, reason):
    with connect() as c:
        return c.execute("UPDATE sentence SET text=?, status=?, reason=?, retries=0, released=0 WHERE id=?",
                         (text, status, reason, sid)).rowcount > 0


def set_release(sid, released):
    with connect() as c:
        return c.execute("UPDATE sentence SET released=? WHERE id=?",
                         (1 if released else 0, sid)).rowcount > 0


def delete_sentence(sid):
    with connect() as c:
        return c.execute("DELETE FROM sentence WHERE id=?", (sid,)).rowcount > 0


_VIDEO_COLS = {"status", "progress", "path", "cover", "error"}


def create_video(project_id, status="排队中"):
    with connect() as c:
        return c.execute("INSERT INTO video(project_id,status,progress,path,cover,error) VALUES(?,?,?,?,?,?)",
                         (project_id, status, "", "", "", "")).lastrowid


def get_video(vid):
    with connect() as c:
        row = c.execute("SELECT * FROM video WHERE id=?", (vid,)).fetchone()
    return dict(row) if row else None


def update_video(vid, **fields):
    fields = {k: v for k, v in fields.items() if k in _VIDEO_COLS}
    if not fields:
        return False
    assigns = ", ".join(f"{k}=?" for k in fields)
    with connect() as c:
        return c.execute(f"UPDATE video SET {assigns} WHERE id=?", (*fields.values(), vid)).rowcount > 0


def latest_video(project_id):
    with connect() as c:
        row = c.execute("SELECT * FROM video WHERE project_id=? ORDER BY id DESC LIMIT 1",
                        (project_id,)).fetchone()
    return dict(row) if row else None
