"""A rebuildable local SQLite catalogue and full-text index for the findings site."""

import json
import re
import sqlite3
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from . import changes
from .categories import TYPES
from .issues import RULES
from .primary import ROOT, content, read_index
from .rada import digest

DB = Path(".cache/library.sqlite3")
VERSION = 4
SCHEMA = """
CREATE TABLE build(version INTEGER, fingerprint TEXT);
CREATE TABLE comparison(revision TEXT, entries TEXT);
CREATE TABLE law(id INTEGER PRIMARY KEY, nreg TEXT NOT NULL UNIQUE, number TEXT, title TEXT NOT NULL,
    edition TEXT NOT NULL, status INTEGER, category INTEGER, sha256 TEXT, body TEXT NOT NULL);
CREATE VIRTUAL TABLE fulltext USING fts5(title, body, nreg, number, content='law', content_rowid='id',
    tokenize='unicode61 remove_diacritics 0');
CREATE TABLE citation(doc INTEGER, line INTEGER, anchor TEXT, target_nreg TEXT, label TEXT);
CREATE TABLE finding(id TEXT PRIMARY KEY, key TEXT UNIQUE, slug TEXT UNIQUE, doc INTEGER, target INTEGER,
    article TEXT, status TEXT, event TEXT, edition TEXT, registered INTEGER, search TEXT, evidence TEXT,
    category TEXT NOT NULL, cue TEXT, namesakes INTEGER NOT NULL, rule TEXT NOT NULL, target_article TEXT,
    delta TEXT NOT NULL);
CREATE TABLE exclusion(id TEXT PRIMARY KEY, revision TEXT NOT NULL, evidence TEXT NOT NULL);
CREATE TABLE decision(finding TEXT, seq INTEGER, reviewed_on TEXT, status TEXT,
    reviewer TEXT, note TEXT, evidence TEXT, PRIMARY KEY(finding,seq));
CREATE INDEX outgoing ON citation(doc,line);
CREATE INDEX incoming ON citation(target_nreg,doc);
CREATE INDEX findings_by_doc ON finding(doc,article);
CREATE INDEX findings_by_target ON finding(target,event);
CREATE INDEX findings_by_category ON finding(category,namesakes);
CREATE INDEX findings_by_rule ON finding(rule,status);
"""
BASE = """ FROM finding f LEFT JOIN law s ON s.id=f.doc LEFT JOIN law t ON t.id=f.target """
ORDER = {"issues": "CASE f.rule " + " ".join(f"WHEN '{k}' THEN {i}" for i, k in enumerate(RULES)) +
                    " END, f.registered DESC, f.edition DESC, f.id",
         "case": "f.registered DESC, CASE WHEN f.registered THEN f.id END, f.edition DESC, f.id",
         "recent": "f.edition DESC,f.id", "event": "f.event DESC,f.id",
         "article": "CAST(f.article AS INTEGER), f.article, f.id"}


def fingerprint(root):
    files = (ROOT / "manifest.json", "findings/index.json", "findings/exclusions.json")
    return digest(b"\n".join((root / p).read_bytes() for p in files))


def fold(text):
    return text.casefold().replace("’", "'").replace("ʼ", "'")


def populate(db, root):
    db.executescript(SCHEMA)
    rows = read_index(root)
    with db:
        for key, row in rows.items():
            body, links = content(root, row)
            db.execute("INSERT INTO law VALUES (?,?,?,?,?,?,?,?,?)", (
                key, row["nreg"], row["number"], row["title"], row["edition"], row["status"],
                row["perv"], row["text_sha256"], body.decode()))
            db.executemany("INSERT INTO citation VALUES (?,?,?,?,?)", ((key, *link) for link in links))
        db.execute("INSERT INTO fulltext(fulltext) VALUES('rebuild')")
        cases = json.loads((root / "findings/index.json").read_bytes())
        try:
            revision, entries = changes.snapshot(root, cases)
        except (FileNotFoundError, subprocess.CalledProcessError):
            # A portable copy can still serve the complete register without Git.
            revision, entries = "", []
        db.execute("INSERT INTO comparison VALUES (?,?)", (revision, json.dumps(entries, ensure_ascii=False)))
        differences = {row["key"]: row["change"] for row in entries}
        for r in cases:
            facts = r["current"] or {}
            other = facts.get("comparison", {})
            kind = r["classification"]
            if TYPES[kind["code"]][0] != kind["label"]:
                raise ValueError(f"Stale category in {r['id']}")
            words = [r["id"], r["key"], r["source"], r["target"], r["article"], r["event"],
                     facts.get("quote", ""), facts.get("source_edition", ""), kind["label"],
                     r["rule_label"], other.get("summary", ""), other.get("target_quote", "")]
            for key in (r["source_id"], r["target_id"]):
                if key in rows:
                    words.extend([rows[key]["nreg"], rows[key]["number"]])
            words.extend(item["note"] for item in r["history"])
            db.execute("INSERT INTO finding VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                r["id"], r["key"], "F-" + digest(r["key"].encode())[:10], r["source_id"], r["target_id"],
                r["article"], r["status"], r["event"], facts.get("source_edition"), int(bool(r["history"])),
                fold(" ".join(words)), json.dumps(r, ensure_ascii=False),
                kind["code"], kind["cue"], len(r["namesakes"]), r["rule"],
                other.get("target_article") or facts.get("context", {}).get("article"),
                differences.get(r["key"], "")))
            for i, decision in enumerate(r["history"], 1):
                db.execute("INSERT INTO decision VALUES (?,?,?,?,?,?,?)", (
                    r["id"], i, decision["on"], decision["status"], decision["reviewer"],
                    decision["note"], decision["evidence"]))
        log = json.loads((root / "findings/exclusions.json").read_bytes())
        if not re.fullmatch("[a-f0-9]{40}", log["revision"]):
            raise ValueError("Invalid archive revision")
        db.executemany("INSERT INTO exclusion VALUES (?,?,?)", (
            (r["id"], log["revision"], json.dumps(r, ensure_ascii=False)) for r in log["items"]))
        db.execute("INSERT INTO build VALUES (?,?)", (VERSION, fingerprint(root)))
        db.execute("INSERT INTO fulltext(fulltext,rank) VALUES('integrity-check',1)")
    if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
        raise ValueError("Invalid SQLite file")


def build(root, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent) as tmp:
        path = Path(tmp) / "library.sqlite3"
        db = sqlite3.connect(path)
        try:
            populate(db, root)
        finally:
            db.close()
        path.replace(dest)


def connect(path):
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def current(root, dest):
    if not dest.is_file():
        return False
    db = connect(dest)
    try:
        return tuple(db.execute("SELECT * FROM build").fetchone()) == (VERSION, fingerprint(root))
    finally:
        db.close()


def number(value, default=1):
    return min(1000000, max(1, int(value))) if value.isascii() and value.isdigit() and len(value) < 10 else default


def where(params):
    clauses, values = ["1"], []
    for name in ("doc", "target", "status", "category"):
        value = params.get(name, "")
        if value:
            clauses.append("f." + name + "=?")
            values.append(value)
    if params.get("article"):
        clauses.append("(f.article=? OR f.target_article=?)")
        values.extend([params["article"]]*2)
    if params.get("rule") == "text":
        clauses.append("f.rule != 'repealed'")
    elif params.get("rule"):
        clauses.append("f.rule=?")
        values.append(params["rule"])
    if params.get("namesake") in ("yes", "no"):
        clauses.append("f.namesakes > 0" if params["namesake"] == "yes" else "f.namesakes = 0")
    if params.get("queue") in {"registered", "automatic"}:
        clauses.append("f.registered=?")
        values.append(int(params["queue"] == "registered"))
    if params.get("queue") == "updates":
        clauses.append("f.delta NOT IN ('','same','unrelated')")
    period = {"before": "<", "on": "=", "after": ">", "since": ">="}.get(params.get("period"))
    if period:
        clauses.append(f"f.event != '' AND f.edition {period} f.event")
    for term in fold(params.get("q", "")[:240]).split()[:16]:
        clauses.append("instr(f.search,?) > 0")
        values.append(term)
    return BASE + "WHERE " + " AND ".join(clauses), values


def findings(db, params, export=False):
    base, values = where(params)
    page = number(params.get("page", ""))
    order = ORDER.get(params.get("sort"), ORDER["issues"])
    sql = "SELECT f.id,f.evidence,f.delta,s.nreg AS source_nreg,t.nreg AS target_nreg" + base + " ORDER BY " + order
    if not export:
        sql += " LIMIT 12 OFFSET ?"
        values = values + [(page-1)*12]
    for row in db.execute(sql, values):
        r = json.loads(row["evidence"])
        yield {**r, "delta": row["delta"] if params.get("queue") == "updates" else "",
               "source_nreg": row["source_nreg"] or "", "target_nreg": row["target_nreg"] or ""}


def counts(db, params):
    base, vals = where(params)
    return db.execute("SELECT count(*), count(DISTINCT f.doc), count(DISTINCT f.target)" + base, vals).fetchone()


def groups(db, params, by):
    base, vals = where(params)
    if by == "rule":
        result = dict(db.execute("SELECT f.rule,count(*)" + base + " GROUP BY f.rule", vals))
        return [dict(id=k, title=title, description=desc, n=result[k])
                for k, (title, desc) in RULES.items() if k in result]
    if by == "category":
        rows = db.execute("SELECT f.category,count(*) AS n" + base +
                          " GROUP BY f.category ORDER BY n DESC, f.category", vals)
        return [dict(id=code, title=TYPES[code][0], description=TYPES[code][1], n=n) for code, n in rows]
    key, alias = {"target": ("target", "t"), "doc": ("doc", "s")}[by]
    return db.execute(f"SELECT f.{key} AS id,{alias}.title,{alias}.nreg,count(*) AS n" +
                      base + f" GROUP BY f.{key} ORDER BY n DESC, {alias}.title", vals).fetchall()


def search(db, params):
    # Only literal tokens are passed to FTS, including for punctuation-heavy law numbers.
    tokens = re.findall(r"[^\W_]+", params.get("q", "")[:240])[:16]
    query = " AND ".join('"' + t + '"*' for t in tokens)
    values, conditions = [], []
    tables = " FROM law l"
    order = "l.edition DESC, l.id"
    term = params.get("q", "").strip()
    if re.fullmatch(r"[\d][\w/-]*[-/][\w/-]+", term):
        hits = db.execute("SELECT id FROM law WHERE nreg=? OR number=? OR number=?",
                          (term.casefold(), term, term.upper())).fetchall()
        if hits:
            conditions.append("l.id IN (" + ",".join("?" for _ in hits) + ")")
            values.extend(r[0] for r in hits)
            query = ""
    if query:
        tables += " JOIN fulltext ON l.id=fulltext.rowid"
        match = "{title nreg number} : (" + query + ")" if params.get("fields") == "title" else query
        conditions.append("fulltext MATCH ?")
        values.append(match)
        order = "bm25(fulltext,10,1,20,20), l.id"
    if params.get("state"):
        conditions.append("l.status=?")
        values.append(params["state"])
    if params.get("cases") == "yes":
        conditions.append("EXISTS(SELECT 1 FROM finding f WHERE f.doc=l.id OR f.target=l.id)")
    if conditions:
        tables += " WHERE " + " AND ".join(conditions)
    count = db.execute("SELECT count(*)" + tables, values).fetchone()[0]
    offset = (number(params.get("page", ""))-1)*12
    preview = "snippet(fulltext,1,char(1),char(2),'…',23)" if query else "''"
    rows = db.execute("SELECT l.id,l.title,l.nreg,l.edition,l.number,l.status," + preview +
                      " AS snippet, (SELECT count(*) FROM finding f WHERE f.doc=l.id OR f.target=l.id) AS n" +
                      tables + " ORDER BY " + order + " LIMIT 12 OFFSET ?", values + [offset]).fetchall()
    return count, rows
