"""Build a local Rada graph, then journal each observed full edition index."""

import argparse
import csv
import json
import sqlite3
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from .editions import delta, read_index
from .mirror import encoded, update
from .rada import digest
from .snapshots import read_export

CACHE = Path(".cache/rada")
DB = CACHE / "legislation.sqlite3"
SCHEMA = """
CREATE TABLE document(dokid INTEGER PRIMARY KEY, nreg TEXT UNIQUE NOT NULL, title TEXT NOT NULL);
CREATE TABLE relation(src INTEGER, dst INTEGER, typ TEXT, vid INTEGER);
CREATE TABLE inputs(name TEXT PRIMARY KEY, published TEXT, sha256 TEXT);
CREATE TABLE snapshot(observed TEXT PRIMARY KEY, sha256 TEXT, pairs INTEGER, changes INTEGER);
CREATE TABLE edition(nreg TEXT, ed TEXT, modified TEXT, PRIMARY KEY(nreg,ed)) WITHOUT ROWID;
CREATE TABLE event(observed TEXT, nreg TEXT, ed TEXT, kind TEXT, before TEXT, after TEXT,
                   PRIMARY KEY(observed,nreg,ed)) WITHOUT ROWID;
CREATE INDEX events_by_doc ON event(nreg, observed);
"""
VIEWS = """
CREATE INDEX from_doc ON relation(src);
CREATE INDEX to_doc ON relation(dst);
CREATE VIEW adjacent AS
  SELECT src AS doc, dst AS other, typ, vid, 'from' AS side FROM relation
  UNION ALL SELECT dst, src, typ, vid, 'to' FROM relation;
CREATE VIEW changed AS SELECT DISTINCT observed,nreg FROM event;
CREATE VIEW affected AS SELECT c.observed, c.nreg AS changed_doc, b.nreg AS related_doc
 FROM changed c JOIN document a ON c.nreg=a.nreg JOIN relation r ON a.dokid=r.src
 JOIN document b ON b.dokid=r.dst WHERE b.dokid<>a.dokid
 UNION SELECT c.observed, c.nreg, b.nreg FROM changed c JOIN document a ON c.nreg=a.nreg
 JOIN relation r ON a.dokid=r.dst JOIN document b ON b.dokid=r.src WHERE b.dokid<>a.dokid;
CREATE VIEW unmatched AS SELECT r.* FROM relation r LEFT JOIN document a ON a.dokid=r.src
 LEFT JOIN document b ON b.dokid=r.dst WHERE a.dokid IS NULL OR b.dokid IS NULL;
"""


def observe(db, raw, observed):
    stamp = datetime.fromisoformat(observed)
    if stamp.tzinfo is not None or not observed.startswith(stamp.date().isoformat()):
        raise ValueError("Use source-local ISO date or datetime")
    observed = stamp.date().isoformat() if len(observed) == 10 else stamp.isoformat()
    sha = digest(raw)
    # Lock before reading the baseline, so two imports cannot race.
    with db:
        db.execute("BEGIN IMMEDIATE")
        last = db.execute("SELECT observed,sha256 FROM snapshot ORDER BY observed DESC LIMIT 1").fetchone()
        if last and observed <= last[0]:
            if (observed, sha) == tuple(last):
                return 0
            raise ValueError("Refusing to overwrite or reorder a snapshot")
        rows = read_index(raw)
        if max(rows.values())[:10] > observed[:10]:
            raise ValueError("Index contains later observations")
        changes = []
        if last:
            old = {(n, e): t for n, e, t in db.execute("SELECT * FROM edition")}
            changes = delta(old, rows, {})
            db.executemany("INSERT INTO event VALUES (?,?,?,?,?,?)",
                           ((observed, r["nreg"], r["ed"], r["kind"], r["before"], r["after"])
                            for r in changes))
            db.executemany("DELETE FROM edition WHERE nreg=? AND ed=?",
                           ((r["nreg"], r["ed"]) for r in changes if not r["after"]))
            writes = ((r["nreg"], r["ed"], r["after"]) for r in changes if r["after"])
        else:
            writes = ((n, e, t) for (n, e), t in rows.items())
        db.executemany("INSERT OR REPLACE INTO edition VALUES(?,?,?)", writes)
        if db.execute("SELECT count(*) FROM edition").fetchone()[0] != len(rows):
            raise ValueError("Inconsistent edition count")
        db.execute("INSERT INTO snapshot VALUES (?,?,?,?)", (observed, sha, len(rows), len(changes)))
    return len(changes)


def import_graph(db, catalogue, links):
    def documents():
        for line in catalogue.decode("cp1251").splitlines():
            key, nreg, title, _, _, _, _, _, _ = line.split("\t")
            yield int(key), nreg, title

    def edges():
        lines = csv.reader(links.decode("ascii").splitlines())
        if next(lines, None) != ["from", "to", "typ", "vid"]:
            raise ValueError("Unexpected links.csv header")
        for a, b, typ, vid in lines:
            yield int(a), int(b), typ, int(vid)

    db.executescript(SCHEMA)
    with db:
        db.executemany("INSERT INTO document VALUES (?,?,?)", documents())
        db.executemany("INSERT INTO relation VALUES (?,?,?,?)", edges())
    db.executescript(VIEWS)


def build(db, config, folder=CACHE):
    def raw(key):
        return folder / config[key]["file"]
    with ZipFile(raw("links")) as z:
        if z.namelist() != ["links.csv"] or z.getinfo("links.csv").file_size > 100_000_000:
            raise ValueError("Unexpected relationship export")
        links = z.read("links.csv")
    docs = raw("catalogue").read_bytes()
    import_graph(db, docs, links)
    with db:
        for name, blob in (("links", links), ("catalogue", docs)):
            db.execute("INSERT INTO inputs VALUES(?,?,?)", (name, config[name]["date"], digest(blob)))
    del links, docs
    for name in ("previous", "index"):
        observe(db, read_export(raw(name)), config[name]["date"])
    if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
        raise ValueError("Database check failed")


def records(db, query, params=()):
    cursor = db.execute(query, params)
    fields = [d[0] for d in cursor.description]
    return [dict(zip(fields, row)) for row in cursor]


def describe(db):
    result = {}
    for table in ("document", "relation", "edition", "event"):
        result[table] = db.execute("SELECT count(*) FROM " + table).fetchone()[0]
    result["connected"] = db.execute(
        "SELECT count(*) FROM document WHERE dokid IN (SELECT src FROM relation UNION SELECT dst FROM relation)"
    ).fetchone()[0]
    result["codes"] = dict(db.execute("SELECT typ,count(*) FROM relation GROUP BY typ ORDER BY typ"))
    result["inputs"] = records(db, "SELECT * FROM inputs ORDER BY name")
    result["history"] = records(db, "SELECT * FROM snapshot ORDER BY observed")
    result["unmatched"] = records(db, """
        SELECT u.*, a.nreg AS src_nreg, b.nreg AS dst_nreg FROM unmatched u
        LEFT JOIN document a ON a.dokid=u.src LEFT JOIN document b ON b.dokid=u.dst
        ORDER BY u.src,u.dst,u.typ,u.vid""")
    result["related_documents"] = db.execute(
        "SELECT count(DISTINCT related_doc) FROM affected WHERE observed=(SELECT max(observed) FROM snapshot)"
    ).fetchone()[0]
    return result


def lookup(db, nreg):
    docs = records(db, "SELECT * FROM document WHERE nreg=?", (nreg,))
    editions = records(db, "SELECT ed,modified FROM edition WHERE nreg=? ORDER BY ed", (nreg,))
    changes = records(db, "SELECT * FROM event WHERE nreg=? ORDER BY observed,ed", (nreg,))
    if not docs and not editions and not changes:
        raise ValueError(f"No record for {nreg}")
    neighbors = records(db, """
        SELECT r.side,r.typ,r.vid,r.other,b.nreg,b.title FROM adjacent r
        LEFT JOIN document b ON r.other=b.dokid
        WHERE r.doc=(SELECT dokid FROM document WHERE nreg=?)
        ORDER BY r.side,r.other,r.typ,r.vid""", (nreg,))
    return dict(document=docs[0] if docs else None, editions=editions, changes=changes, relations=neighbors)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DB)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("build", help="Create a new database without overwriting existing history")
    commands.add_parser("stats")
    commands.add_parser("report", help="Export the graph snapshot to reports/graph.json")
    commands.add_parser("show").add_argument("nreg")
    refresh = commands.add_parser("observe", help="Append a later raw doc-update.txt or ZIP")
    refresh.add_argument("index", type=Path)
    refresh.add_argument("--as-of", required=True)
    args = parser.parse_args()
    if args.action == "build":
        if args.db.exists():
            raise SystemExit("Database exists. Use observe or specify another --db path.")
        args.db.parent.mkdir(exist_ok=True, parents=True)
        with TemporaryDirectory(dir=args.db.parent) as temp:
            path = Path(temp) / "build.sqlite3"
            db = sqlite3.connect(path)
            try:
                build(db, json.loads(Path("reports/sources.json").read_bytes()))
            finally:
                db.close()
            args.db.hardlink_to(path)
        print(args.db)
        return
    if not args.db.is_file():
        raise SystemExit("Run build first")
    db = sqlite3.connect(args.db)
    try:
        if args.action == "observe":
            print(observe(db, read_export(args.index), args.as_of))
        elif args.action == "show":
            print(json.dumps(lookup(db, args.nreg), ensure_ascii=False, indent=2))
        elif args.action == "report":
            update(Path.cwd(), {Path("reports/graph.json"): encoded(describe(db))})
        else:
            print(json.dumps(describe(db), ensure_ascii=False, indent=2))
    finally:
        db.close()


if __name__ == "__main__":
    main()
