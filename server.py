#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Taskhole is free software under the GNU GPL v3 or later. See LICENSE.
"""Taskhole: a small personal issue tracker. Standard library only."""
import json
import mimetypes
import os
import re
import sqlite3
import tempfile
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import zipfile
from urllib.parse import parse_qs, unquote, urlparse

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("TASKHOLE_DATA", os.path.join(ROOT, "data"))
UPLOADS = os.path.join(DATA, "uploads")
DB_PATH = os.path.join(DATA, "taskhole.db")
HOST = os.environ.get("TASKHOLE_HOST", "127.0.0.1")
PORT = int(os.environ.get("TASKHOLE_PORT", "8765"))
MAX_UPLOAD = 4 * 1024 ** 3
INLINE_TYPES = ("image/", "video/", "audio/")
DEFAULT_COLUMNS = ["Open", "In Progress", "Closed"]
AI_TAG = "AI added"
TAG_COLORS = ["#5aa9e6", "#4cc38a", "#e5584f", "#f2b134", "#e07bd1", "#4fd1c5", "#f08a4b"]

SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS projects (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, key TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS columns (
  id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  name TEXT NOT NULL, pos REAL NOT NULL);
CREATE TABLE IF NOT EXISTS issues (
  id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  num INTEGER NOT NULL, title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
  column_id INTEGER NOT NULL REFERENCES columns(id), priority TEXT NOT NULL DEFAULT 'medium',
  pos REAL NOT NULL, created REAL NOT NULL, updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS comments (
  id INTEGER PRIMARY KEY, issue_id INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
  body TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS attachments (
  id INTEGER PRIMARY KEY, issue_id INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
  comment_id INTEGER REFERENCES comments(id) ON DELETE CASCADE,
  filename TEXT NOT NULL, stored TEXT NOT NULL, mime TEXT NOT NULL, size INTEGER NOT NULL,
  created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS tags (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE, color TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS issue_tags (
  issue_id INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
  tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
  PRIMARY KEY (issue_id, tag_id));
CREATE TABLE IF NOT EXISTS checklist_items (
  id INTEGER PRIMARY KEY, issue_id INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
  text TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0, pos INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS issue_blocks (
  blocked_id INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
  blocker_id INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
  PRIMARY KEY (blocked_id, blocker_id));
CREATE TABLE IF NOT EXISTS activity (
  id INTEGER PRIMARY KEY, issue_id INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
  text TEXT NOT NULL, created REAL NOT NULL);
"""


def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def rows(cur):
    return [dict(r) for r in cur.fetchall()]


def clamp_diff(v):
    if v in (None, ""):
        return None
    try:
        return max(0, min(100, int(v)))
    except (TypeError, ValueError):
        raise BadRequest("difficulty must be 0-100")


def clean_due(v):
    if v in (None, ""):
        return None
    v = str(v)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
        raise BadRequest("due must be YYYY-MM-DD")
    try:
        time.strptime(v, "%Y-%m-%d")
    except ValueError:
        raise BadRequest("due must be a real date")
    return v


def log(con, iid, text):
    con.execute("INSERT INTO activity (issue_id, text, created) VALUES (?,?,?)", (iid, text, time.time()))


def issue_key(con, iid):
    r = con.execute("SELECT p.key, i.num FROM issues i JOIN projects p ON p.id=i.project_id WHERE i.id=?",
                    (iid,)).fetchone()
    return "%s-%d" % (r["key"], r["num"]) if r else "?"


def make_key(name):
    letters = re.sub(r"[^A-Za-z0-9]", "", name).upper()
    return (letters[:4] or "PRJ")


def attachment_json(a):
    a = dict(a)
    a["url"] = "/files/" + a["stored"]
    return a


def remove_files(con, where, args):
    for r in con.execute("SELECT stored FROM attachments WHERE " + where, args).fetchall():
        try:
            os.remove(os.path.join(UPLOADS, r["stored"]))
        except OSError:
            pass


def tag_color(name):
    if name.lower() == AI_TAG.lower():
        return "#a78bfa"
    return TAG_COLORS[sum(map(ord, name)) % len(TAG_COLORS)]


def get_tag(con, name):
    name = (name or "").strip()[:40]
    if not name:
        raise BadRequest("tag name required")
    r = con.execute("SELECT * FROM tags WHERE name=?", (name,)).fetchone()
    if r:
        return dict(r)
    cur = con.execute("INSERT INTO tags (name, color) VALUES (?,?)", (name, tag_color(name)))
    return {"id": cur.lastrowid, "name": name, "color": tag_color(name)}


def add_tag(con, iid, name):
    t = get_tag(con, name)
    con.execute("INSERT OR IGNORE INTO issue_tags (issue_id, tag_id) VALUES (?,?)", (iid, t["id"]))
    return t


def issue_tags(con, iid):
    return rows(con.execute(
        "SELECT t.* FROM tags t JOIN issue_tags it ON it.tag_id=t.id WHERE it.issue_id=? ORDER BY t.name", (iid,)))


class NotFound(Exception):
    pass


class BadRequest(Exception):
    pass


# ---- API handlers: each takes (con, body, query, *route groups) and returns JSON-able ----

def list_projects(con, body, q):
    return rows(con.execute("SELECT * FROM projects ORDER BY created"))


def create_project(con, body, q):
    name = (body.get("name") or "").strip()
    if not name:
        raise BadRequest("name required")
    cur = con.execute("INSERT INTO projects (name, key, created) VALUES (?,?,?)",
                      (name, make_key(name), time.time()))
    pid = cur.lastrowid
    for i, c in enumerate(DEFAULT_COLUMNS):
        con.execute("INSERT INTO columns (project_id, name, pos) VALUES (?,?,?)", (pid, c, i))
    return dict(con.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone())


def update_project(con, body, q, pid):
    name = (body.get("name") or "").strip()
    if not name:
        raise BadRequest("name required")
    con.execute("UPDATE projects SET name=? WHERE id=?", (name, pid))
    return {"ok": True}


def delete_project(con, body, q, pid):
    remove_files(con, "issue_id IN (SELECT id FROM issues WHERE project_id=?)", (pid,))
    con.execute("DELETE FROM issues WHERE project_id=?", (pid,))
    con.execute("DELETE FROM projects WHERE id=?", (pid,))
    return {"ok": True}


def issue_list(con, pid, archived):
    issues = rows(con.execute("""
        SELECT i.*,
          (SELECT COUNT(*) FROM comments c WHERE c.issue_id=i.id) AS comment_count,
          (SELECT COUNT(*) FROM attachments a WHERE a.issue_id=i.id) AS attachment_count,
          (SELECT COUNT(*) FROM checklist_items k WHERE k.issue_id=i.id) AS check_total,
          (SELECT COUNT(*) FROM checklist_items k WHERE k.issue_id=i.id AND k.done=1) AS check_done,
          (SELECT COUNT(*) FROM issue_blocks b JOIN issues x ON x.id=b.blocker_id
             JOIN columns xc ON xc.id=x.column_id
             WHERE b.blocked_id=i.id AND x.archived=0
               AND xc.pos < (SELECT MAX(pos) FROM columns WHERE project_id=x.project_id)) AS blocked_count
        FROM issues i WHERE i.project_id=? AND i.archived=? ORDER BY i.pos""", (pid, archived)))
    by_issue = {}
    for r in con.execute("""SELECT it.issue_id, t.id, t.name, t.color FROM issue_tags it
        JOIN tags t ON t.id=it.tag_id JOIN issues i ON i.id=it.issue_id
        WHERE i.project_id=? ORDER BY t.name""", (pid,)):
        by_issue.setdefault(r["issue_id"], []).append({"id": r["id"], "name": r["name"], "color": r["color"]})
    for i in issues:
        i["tags"] = by_issue.get(i["id"], [])
    return issues


def board(con, body, q, pid):
    p = con.execute("SELECT * FROM projects WHERE id=?", (pid,)).fetchone()
    if not p:
        raise NotFound()
    cols = rows(con.execute("SELECT * FROM columns WHERE project_id=? ORDER BY pos", (pid,)))
    n = con.execute("SELECT COUNT(*) FROM issues WHERE project_id=? AND archived=1", (pid,)).fetchone()[0]
    return {"project": dict(p), "columns": cols, "issues": issue_list(con, pid, 0), "archived_count": n}


def archived_issues(con, body, q, pid):
    return issue_list(con, pid, 1)


def create_column(con, body, q, pid):
    name = (body.get("name") or "").strip()
    if not name:
        raise BadRequest("name required")
    pos = con.execute("SELECT COALESCE(MAX(pos),-1)+1 FROM columns WHERE project_id=?", (pid,)).fetchone()[0]
    cur = con.execute("INSERT INTO columns (project_id, name, pos) VALUES (?,?,?)", (pid, name, pos))
    return dict(con.execute("SELECT * FROM columns WHERE id=?", (cur.lastrowid,)).fetchone())


def update_column(con, body, q, cid):
    col = con.execute("SELECT * FROM columns WHERE id=?", (cid,)).fetchone()
    if not col:
        raise NotFound()
    if "name" in body:
        name = (body["name"] or "").strip()
        if not name:
            raise BadRequest("name required")
        con.execute("UPDATE columns SET name=? WHERE id=?", (name, cid))
    if "index" in body:
        ids = [r["id"] for r in con.execute(
            "SELECT id FROM columns WHERE project_id=? AND id!=? ORDER BY pos", (col["project_id"], cid))]
        ids.insert(max(0, min(int(body["index"]), len(ids))), cid)
        for i, x in enumerate(ids):
            con.execute("UPDATE columns SET pos=? WHERE id=?", (i, x))
    if body.get("archive_all"):
        for r in con.execute("SELECT id FROM issues WHERE column_id=? AND archived=0", (cid,)).fetchall():
            con.execute("UPDATE issues SET archived=1, updated=? WHERE id=?", (time.time(), r["id"]))
            log(con, r["id"], "archived")
    return {"ok": True}


def delete_column(con, body, q, cid):
    col = con.execute("SELECT * FROM columns WHERE id=?", (cid,)).fetchone()
    if not col:
        raise NotFound()
    other = con.execute("SELECT id FROM columns WHERE project_id=? AND id!=? ORDER BY pos LIMIT 1",
                        (col["project_id"], cid)).fetchone()
    if not other:
        raise BadRequest("a project needs at least one column")
    dest = int(q.get("move_to", [other["id"]])[0])
    top = con.execute("SELECT COALESCE(MAX(pos),-1)+1 FROM issues WHERE column_id=?", (dest,)).fetchone()[0]
    for r in con.execute("SELECT id FROM issues WHERE column_id=? ORDER BY pos", (cid,)).fetchall():
        con.execute("UPDATE issues SET column_id=?, pos=? WHERE id=?", (dest, top, r["id"]))
        top += 1
    con.execute("DELETE FROM columns WHERE id=?", (cid,))
    return {"ok": True}


def create_issue(con, body, q, pid):
    title = (body.get("title") or "").strip()
    if not title:
        raise BadRequest("title required")
    cid = body.get("column_id")
    if not con.execute("SELECT 1 FROM columns WHERE id=? AND project_id=?", (cid, pid)).fetchone():
        raise BadRequest("bad column")
    prio = body.get("priority", "medium")
    if prio not in ("low", "medium", "high"):
        raise BadRequest("priority must be low, medium or high")
    num = con.execute("SELECT COALESCE(MAX(num),0)+1 FROM issues WHERE project_id=?", (pid,)).fetchone()[0]
    pos = con.execute("SELECT COALESCE(MAX(pos),-1)+1 FROM issues WHERE column_id=?", (cid,)).fetchone()[0]
    now = time.time()
    cur = con.execute(
        "INSERT INTO issues (project_id,num,title,description,column_id,priority,difficulty,due,pos,created,updated) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (pid, num, title, body.get("description", ""), cid, prio,
         clamp_diff(body.get("difficulty")), clean_due(body.get("due")), pos, now, now))
    log(con, cur.lastrowid, "created")
    for name in body.get("tags", []):
        add_tag(con, cur.lastrowid, name)
    if body.get("ai"):
        add_tag(con, cur.lastrowid, AI_TAG)
    out = dict(con.execute("SELECT * FROM issues WHERE id=?", (cur.lastrowid,)).fetchone())
    out["tags"] = issue_tags(con, cur.lastrowid)
    return out


def issue_refs(con, iid, mine, other):
    return rows(con.execute("""
        SELECT x.id, x.num, p.key, x.title, x.archived,
               (xc.pos = (SELECT MAX(pos) FROM columns WHERE project_id=x.project_id)) AS done
        FROM issue_blocks b JOIN issues x ON x.id=b.%s JOIN projects p ON p.id=x.project_id
        JOIN columns xc ON xc.id=x.column_id WHERE b.%s=? ORDER BY p.key, x.num""" % (other, mine), (iid,)))


def get_issue(con, body, q, iid):
    i = con.execute("SELECT * FROM issues WHERE id=?", (iid,)).fetchone()
    if not i:
        raise NotFound()
    out = dict(i)
    atts = [attachment_json(a) for a in con.execute(
        "SELECT * FROM attachments WHERE issue_id=? ORDER BY id", (iid,))]
    out["tags"] = issue_tags(con, iid)
    out["attachments"] = [a for a in atts if a["comment_id"] is None]
    out["comments"] = rows(con.execute("SELECT * FROM comments WHERE issue_id=? ORDER BY id", (iid,)))
    for c in out["comments"]:
        c["attachments"] = [a for a in atts if a["comment_id"] == c["id"]]
    out["checklist"] = rows(con.execute("SELECT * FROM checklist_items WHERE issue_id=? ORDER BY pos, id", (iid,)))
    out["blocked_by"] = issue_refs(con, iid, "blocked_id", "blocker_id")
    out["blocks"] = issue_refs(con, iid, "blocker_id", "blocked_id")
    out["activity"] = rows(con.execute("SELECT * FROM activity WHERE issue_id=? ORDER BY id DESC LIMIT 100", (iid,)))
    return out


def update_issue(con, body, q, iid):
    i = con.execute("SELECT * FROM issues WHERE id=?", (iid,)).fetchone()
    if not i:
        raise NotFound()

    def show(v):
        return "unset" if v is None else str(v)

    if "title" in body:
        v = (body["title"] or "").strip()
        if not v:
            raise BadRequest("title required")
        if v != i["title"]:
            con.execute("UPDATE issues SET title=? WHERE id=?", (v, iid))
            log(con, iid, 'renamed from "%s"' % i["title"])
    if "description" in body and body["description"] != i["description"]:
        con.execute("UPDATE issues SET description=? WHERE id=?", (body["description"], iid))
        log(con, iid, "edited the description")
    if "priority" in body and body["priority"] != i["priority"]:
        if body["priority"] not in ("low", "medium", "high"):
            raise BadRequest("priority must be low, medium or high")
        con.execute("UPDATE issues SET priority=? WHERE id=?", (body["priority"], iid))
        log(con, iid, "priority %s \u2192 %s" % (i["priority"], body["priority"]))
    if "difficulty" in body:
        v = clamp_diff(body["difficulty"])
        if v != i["difficulty"]:
            con.execute("UPDATE issues SET difficulty=? WHERE id=?", (v, iid))
            log(con, iid, "difficulty %s \u2192 %s" % (show(i["difficulty"]), show(v)))
    if "due" in body:
        v = clean_due(body["due"])
        if v != i["due"]:
            con.execute("UPDATE issues SET due=? WHERE id=?", (v, iid))
            log(con, iid, "due %s \u2192 %s" % (show(i["due"]), show(v)))
    if "archived" in body:
        v = 1 if body["archived"] else 0
        if v != i["archived"]:
            con.execute("UPDATE issues SET archived=? WHERE id=?", (v, iid))
            log(con, iid, "archived" if v else "restored from the archive")
    if "column_id" in body or "index" in body:
        cid = int(body.get("column_id", i["column_id"]))
        if not con.execute("SELECT 1 FROM columns WHERE id=? AND project_id=?", (cid, i["project_id"])).fetchone():
            raise BadRequest("bad column")
        ids = [r["id"] for r in con.execute(
            "SELECT id FROM issues WHERE column_id=? AND id!=? ORDER BY pos", (cid, iid))]
        idx = int(body["index"]) if "index" in body else len(ids)
        ids.insert(max(0, min(idx, len(ids))), iid)
        con.execute("UPDATE issues SET column_id=? WHERE id=?", (cid, iid))
        for n, x in enumerate(ids):
            con.execute("UPDATE issues SET pos=? WHERE id=?", (n, x))
        if cid != i["column_id"]:
            names = {r["id"]: r["name"] for r in con.execute(
                "SELECT id, name FROM columns WHERE id IN (?,?)", (i["column_id"], cid))}
            log(con, iid, "moved from %s to %s" % (names[i["column_id"]], names[cid]))
    con.execute("UPDATE issues SET updated=? WHERE id=?", (time.time(), iid))
    return {"ok": True}


def delete_issue(con, body, q, iid):
    remove_files(con, "issue_id=?", (iid,))
    con.execute("DELETE FROM issues WHERE id=?", (iid,))
    return {"ok": True}


def list_tags(con, body, q):
    return rows(con.execute(
        "SELECT t.*, (SELECT COUNT(*) FROM issue_tags it WHERE it.tag_id=t.id) AS count FROM tags t ORDER BY t.name"))


def update_tag(con, body, q, tid):
    t = con.execute("SELECT * FROM tags WHERE id=?", (tid,)).fetchone()
    if not t:
        raise NotFound()
    if "name" in body:
        name = (body["name"] or "").strip()[:40]
        if not name:
            raise BadRequest("name required")
        if t["name"].lower() == AI_TAG.lower() and name.lower() != AI_TAG.lower():
            raise BadRequest("the AI added tag cannot be renamed")
        try:
            con.execute("UPDATE tags SET name=? WHERE id=?", (name, tid))
        except sqlite3.IntegrityError:
            raise BadRequest("a tag with that name already exists")
    if "color" in body:
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", body["color"] or ""):
            raise BadRequest("colour must look like #aabbcc")
        con.execute("UPDATE tags SET color=? WHERE id=?", (body["color"].lower(), tid))
    return {"ok": True}


def search(con, body, q):
    term = (q.get("q", [""])[0]).strip()
    if not term:
        return []
    like = "%" + term.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
    return rows(con.execute("""
        SELECT i.id, i.num, i.title, i.archived, i.project_id, p.key, p.name AS project_name, c.name AS column_name
        FROM issues i JOIN projects p ON p.id=i.project_id JOIN columns c ON c.id=i.column_id
        WHERE i.title LIKE ?1 ESCAPE '!' OR i.description LIKE ?1 ESCAPE '!'
           OR (p.key || '-' || i.num) LIKE ?1 ESCAPE '!'
           OR EXISTS (SELECT 1 FROM comments m WHERE m.issue_id=i.id AND m.body LIKE ?1 ESCAPE '!')
           OR EXISTS (SELECT 1 FROM issue_tags it JOIN tags t ON t.id=it.tag_id
                      WHERE it.issue_id=i.id AND t.name LIKE ?1 ESCAPE '!')
        ORDER BY i.updated DESC LIMIT 30""", (like,)))


def add_issue_tag(con, body, q, iid):
    if not con.execute("SELECT 1 FROM issues WHERE id=?", (iid,)).fetchone():
        raise NotFound()
    t = get_tag(con, body.get("name"))
    if not con.execute("SELECT 1 FROM issue_tags WHERE issue_id=? AND tag_id=?", (iid, t["id"])).fetchone():
        con.execute("INSERT INTO issue_tags (issue_id, tag_id) VALUES (?,?)", (iid, t["id"]))
        log(con, iid, 'tagged "%s"' % t["name"])
    return t


def remove_issue_tag(con, body, q, iid, tid):
    t = con.execute("SELECT name FROM tags WHERE id=?", (tid,)).fetchone()
    cur = con.execute("DELETE FROM issue_tags WHERE issue_id=? AND tag_id=?", (iid, tid))
    if t and cur.rowcount:
        log(con, iid, 'removed tag "%s"' % t["name"])
    return {"ok": True}


def delete_tag(con, body, q, tid):
    t = con.execute("SELECT name FROM tags WHERE id=?", (tid,)).fetchone()
    if t and t["name"].lower() == AI_TAG.lower():
        raise BadRequest("the AI added tag cannot be deleted")
    con.execute("DELETE FROM tags WHERE id=?", (tid,))
    return {"ok": True}


def create_comment(con, body, q, iid):
    text = (body.get("body") or "").strip()
    ids = [int(x) for x in body.get("attachments", [])]
    if not text and not ids:
        raise BadRequest("empty comment")
    if not con.execute("SELECT 1 FROM issues WHERE id=?", (iid,)).fetchone():
        raise NotFound()
    cur = con.execute("INSERT INTO comments (issue_id, body, created, ai) VALUES (?,?,?,?)",
                      (iid, text, time.time(), 1 if body.get("ai") else 0))
    for a in ids:
        con.execute("UPDATE attachments SET comment_id=? WHERE id=? AND issue_id=?", (cur.lastrowid, a, iid))
    con.execute("UPDATE issues SET updated=? WHERE id=?", (time.time(), iid))
    return {"id": cur.lastrowid}


def update_comment(con, body, q, cid):
    text = (body.get("body") or "").strip()
    con.execute("UPDATE comments SET body=? WHERE id=?", (text, cid))
    return {"ok": True}


def delete_comment(con, body, q, cid):
    remove_files(con, "comment_id=?", (cid,))
    con.execute("DELETE FROM comments WHERE id=?", (cid,))
    return {"ok": True}


def delete_attachment(con, body, q, aid):
    remove_files(con, "id=?", (aid,))
    con.execute("DELETE FROM attachments WHERE id=?", (aid,))
    return {"ok": True}


def add_check(con, body, q, iid):
    text = (body.get("text") or "").strip()
    if not text:
        raise BadRequest("text required")
    if not con.execute("SELECT 1 FROM issues WHERE id=?", (iid,)).fetchone():
        raise NotFound()
    pos = con.execute("SELECT COALESCE(MAX(pos),-1)+1 FROM checklist_items WHERE issue_id=?", (iid,)).fetchone()[0]
    cur = con.execute("INSERT INTO checklist_items (issue_id, text, done, pos) VALUES (?,?,0,?)", (iid, text, pos))
    log(con, iid, 'added checklist item "%s"' % text)
    con.execute("UPDATE issues SET updated=? WHERE id=?", (time.time(), iid))
    return dict(con.execute("SELECT * FROM checklist_items WHERE id=?", (cur.lastrowid,)).fetchone())


def update_check(con, body, q, kid):
    k = con.execute("SELECT * FROM checklist_items WHERE id=?", (kid,)).fetchone()
    if not k:
        raise NotFound()
    if "text" in body:
        text = (body["text"] or "").strip()
        if not text:
            raise BadRequest("text required")
        con.execute("UPDATE checklist_items SET text=? WHERE id=?", (text, kid))
    if "done" in body:
        done = 1 if body["done"] else 0
        if done != k["done"]:
            con.execute("UPDATE checklist_items SET done=? WHERE id=?", (done, kid))
            log(con, k["issue_id"], '%s "%s"' % ("checked" if done else "unchecked", k["text"]))
    con.execute("UPDATE issues SET updated=? WHERE id=?", (time.time(), k["issue_id"]))
    return {"ok": True}


def delete_check(con, body, q, kid):
    k = con.execute("SELECT * FROM checklist_items WHERE id=?", (kid,)).fetchone()
    if k:
        con.execute("DELETE FROM checklist_items WHERE id=?", (kid,))
        log(con, k["issue_id"], 'removed checklist item "%s"' % k["text"])
    return {"ok": True}


def find_by_key(con, ref):
    m = re.fullmatch(r"([A-Za-z0-9]+)-(\d+)", (ref or "").strip())
    if not m:
        return None
    return con.execute(
        "SELECT i.id, i.project_id, i.archived FROM issues i JOIN projects p ON p.id=i.project_id "
        "WHERE lower(p.key)=lower(?) AND i.num=?", (m.group(1), int(m.group(2)))).fetchone()


def resolve(con, body, q):
    r = find_by_key(con, q.get("key", [""])[0])
    if not r:
        raise NotFound()
    return dict(r)


def add_blocker(con, body, q, iid):
    other = find_by_key(con, body.get("key"))
    if not other:
        raise BadRequest("no issue with that key")
    if other["id"] == iid:
        raise BadRequest("an issue cannot block itself")
    if not con.execute("SELECT 1 FROM issues WHERE id=?", (iid,)).fetchone():
        raise NotFound()
    cur = con.execute("INSERT OR IGNORE INTO issue_blocks (blocked_id, blocker_id) VALUES (?,?)", (iid, other["id"]))
    if cur.rowcount:
        log(con, iid, "blocked by %s" % issue_key(con, other["id"]))
        log(con, other["id"], "now blocks %s" % issue_key(con, iid))
    return {"ok": True}


def remove_blocker(con, body, q, iid, bid):
    cur = con.execute("DELETE FROM issue_blocks WHERE blocked_id=? AND blocker_id=?", (iid, bid))
    if cur.rowcount:
        log(con, iid, "no longer blocked by %s" % issue_key(con, bid))
        log(con, bid, "no longer blocks %s" % issue_key(con, iid))
    return {"ok": True}


ROUTES = [
    ("GET", r"/api/projects", list_projects),
    ("POST", r"/api/projects", create_project),
    ("PATCH", r"/api/projects/(\d+)", update_project),
    ("DELETE", r"/api/projects/(\d+)", delete_project),
    ("GET", r"/api/projects/(\d+)/board", board),
    ("POST", r"/api/projects/(\d+)/columns", create_column),
    ("POST", r"/api/projects/(\d+)/issues", create_issue),
    ("PATCH", r"/api/columns/(\d+)", update_column),
    ("DELETE", r"/api/columns/(\d+)", delete_column),
    ("GET", r"/api/issues/(\d+)", get_issue),
    ("PATCH", r"/api/issues/(\d+)", update_issue),
    ("DELETE", r"/api/issues/(\d+)", delete_issue),
    ("POST", r"/api/issues/(\d+)/comments", create_comment),
    ("GET", r"/api/tags", list_tags),
    ("PATCH", r"/api/tags/(\d+)", update_tag),
    ("GET", r"/api/search", search),
    ("GET", r"/api/resolve", resolve),
    ("GET", r"/api/projects/(\d+)/archived", archived_issues),
    ("POST", r"/api/issues/(\d+)/checklist", add_check),
    ("PATCH", r"/api/checklist/(\d+)", update_check),
    ("DELETE", r"/api/checklist/(\d+)", delete_check),
    ("POST", r"/api/issues/(\d+)/blockers", add_blocker),
    ("DELETE", r"/api/issues/(\d+)/blockers/(\d+)", remove_blocker),
    ("DELETE", r"/api/tags/(\d+)", delete_tag),
    ("POST", r"/api/issues/(\d+)/tags", add_issue_tag),
    ("DELETE", r"/api/issues/(\d+)/tags/(\d+)", remove_issue_tag),
    ("PATCH", r"/api/comments/(\d+)", update_comment),
    ("DELETE", r"/api/comments/(\d+)", delete_comment),
    ("DELETE", r"/api/attachments/(\d+)", delete_attachment),
]


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Taskhole"

    def log_message(self, fmt, *args):
        pass

    def send_json(self, obj, status=200):
        data = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def read_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n))
        except ValueError:
            raise BadRequest("bad json")

    def dispatch(self, method):
        url = urlparse(self.path)
        path, query = url.path, parse_qs(url.query)
        try:
            if method == "GET" and path.startswith("/files/"):
                return self.serve_file(unquote(path[7:]))
            if method == "GET" and not path.startswith("/api/"):
                return self.serve_static(path)
            if method == "GET" and path == "/api/backup":
                return self.backup()
            if method == "POST" and path == "/api/upload":
                return self.upload(query)
            for m, pattern, fn in ROUTES:
                mt = re.fullmatch(pattern, path)
                if m == method and mt:
                    body = self.read_body() if method in ("POST", "PATCH") else {}
                    con = db()
                    try:
                        with con:
                            result = fn(con, body, query, *[int(g) for g in mt.groups()])
                    finally:
                        con.close()
                    return self.send_json(result)
            raise NotFound()
        except NotFound:
            self.send_json({"error": "not found"}, 404)
        except BadRequest as e:
            self.send_json({"error": str(e)}, 400)
        except (BrokenPipeError, ConnectionResetError):
            pass

    do_GET = lambda self: self.dispatch("GET")
    do_POST = lambda self: self.dispatch("POST")
    do_PATCH = lambda self: self.dispatch("PATCH")
    do_DELETE = lambda self: self.dispatch("DELETE")

    def backup(self):
        """Zip a consistent database snapshot plus all uploads; unzip in the app folder to restore."""
        stamp = time.strftime("%Y%m%d-%H%M")
        with tempfile.TemporaryDirectory(dir=DATA) as tmp:
            snap = os.path.join(tmp, "taskhole.db")
            src, dst = sqlite3.connect(DB_PATH), sqlite3.connect(snap)
            src.backup(dst)
            src.close()
            dst.close()
            zpath = os.path.join(tmp, "backup.zip")
            with zipfile.ZipFile(zpath, "w", zipfile.ZIP_STORED, allowZip64=True) as z:
                z.write(snap, "data/taskhole.db", compress_type=zipfile.ZIP_DEFLATED)
                for name in sorted(os.listdir(UPLOADS)):
                    z.write(os.path.join(UPLOADS, name), "data/uploads/" + name)
            size = os.path.getsize(zpath)
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Disposition", 'attachment; filename="taskhole-backup-%s.zip"' % stamp)
            self.send_header("Content-Length", str(size))
            self.end_headers()
            with open(zpath, "rb") as f:
                while True:
                    chunk = f.read(1 << 20)
                    if not chunk:
                        break
                    self.wfile.write(chunk)

    def serve_static(self, path):
        if path in ("/", ""):
            path = "/index.html"
        full = os.path.normpath(os.path.join(ROOT, "static", path.lstrip("/")))
        if not full.startswith(os.path.join(ROOT, "static") + os.sep) or not os.path.isfile(full):
            raise NotFound()
        with open(full, "rb") as f:
            data = f.read()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(full)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def upload(self, query):
        try:
            iid = int(query["issue"][0])
        except (KeyError, ValueError):
            raise BadRequest("issue required")
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > MAX_UPLOAD:
            raise BadRequest("bad size")
        name = os.path.basename(query.get("name", ["file"])[0]) or "file"
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip()
        guessed = mimetypes.guess_type(name)[0]
        mime = ctype if ctype.startswith(INLINE_TYPES) else (guessed or "application/octet-stream")
        ext = os.path.splitext(name)[1][:12]
        stored = uuid.uuid4().hex + re.sub(r"[^A-Za-z0-9.]", "", ext)
        os.makedirs(UPLOADS, exist_ok=True)
        left = n
        with open(os.path.join(UPLOADS, stored), "wb") as f:
            while left:
                chunk = self.rfile.read(min(1 << 20, left))
                if not chunk:
                    break
                f.write(chunk)
                left -= len(chunk)
        con = db()
        try:
            with con:
                if not con.execute("SELECT 1 FROM issues WHERE id=?", (iid,)).fetchone():
                    os.remove(os.path.join(UPLOADS, stored))
                    raise NotFound()
                cur = con.execute(
                    "INSERT INTO attachments (issue_id, filename, stored, mime, size, created) VALUES (?,?,?,?,?,?)",
                    (iid, name, stored, mime, n - left, time.time()))
                a = con.execute("SELECT * FROM attachments WHERE id=?", (cur.lastrowid,)).fetchone()
        finally:
            con.close()
        self.send_json(attachment_json(a))

    def serve_file(self, stored):
        con = db()
        try:
            a = con.execute("SELECT * FROM attachments WHERE stored=?", (stored,)).fetchone()
        finally:
            con.close()
        full = os.path.join(UPLOADS, stored)
        if not a or not os.path.isfile(full):
            raise NotFound()
        size = os.path.getsize(full)
        mime = a["mime"]
        inline = mime.startswith(INLINE_TYPES) and not mime.startswith("image/svg")
        start, end, status = 0, size - 1, 200
        rng = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range") or "")
        if rng and (rng.group(1) or rng.group(2)):
            if rng.group(1):
                start = int(rng.group(1))
                end = int(rng.group(2)) if rng.group(2) else size - 1
            else:
                start = max(0, size - int(rng.group(2)))
            end = min(end, size - 1)
            if start > end:
                self.send_response(416)
                self.send_header("Content-Range", "bytes */%d" % size)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            status = 206
        self.send_response(status)
        self.send_header("Content-Type", mime if inline else "application/octet-stream")
        self.send_header("Content-Disposition", "%s; filename*=UTF-8''%s" % (
            "inline" if inline else "attachment", __import__("urllib.parse").parse.quote(a["filename"])))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "private, max-age=31536000, immutable")
        if status == 206:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        with open(full, "rb") as f:
            f.seek(start)
            left = end - start + 1
            while left:
                chunk = f.read(min(1 << 20, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)


def main():
    os.makedirs(UPLOADS, exist_ok=True)
    con = db()
    with con:
        con.executescript(SCHEMA)
        if "difficulty" not in [r["name"] for r in con.execute("PRAGMA table_info(issues)")]:
            con.execute("ALTER TABLE issues ADD COLUMN difficulty INTEGER")
        if not con.execute("SELECT 1 FROM projects").fetchone():
            create_project(con, {"name": "My First Project"}, {})
        if "ai" not in [r["name"] for r in con.execute("PRAGMA table_info(comments)")]:
            con.execute("ALTER TABLE comments ADD COLUMN ai INTEGER NOT NULL DEFAULT 0")
        for table, name, decl in (("issues", "archived", "INTEGER NOT NULL DEFAULT 0"), ("issues", "due", "TEXT")):
            if name not in [r["name"] for r in con.execute("PRAGMA table_info(%s)" % table)]:
                con.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, name, decl))
        get_tag(con, AI_TAG)
    con.close()
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    srv.daemon_threads = True
    print("Taskhole on http://%s:%d" % (HOST, PORT), flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
