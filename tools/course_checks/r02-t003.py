#!/usr/bin/env python3
"""R02-T003: detect probable duplicates in the Continuous Integration section of README.md.

What it does
  1. Reads the "### Continuous Integration" section only (fenced code blocks are skipped),
     keeping ORIGINAL README line numbers (1-based).
  2. Groups rows whose URLs are
        EXACT       - identical strings, or
        NORMALIZED  - equal after conservative normalization:
                      lower-case scheme and host, drop a leading "www.", http == https,
                      drop default ports (:80 / :443), empty path == "/", drop a trailing
                      slash, drop an EMPTY fragment ("#").
  3. Keeps query strings and non-empty fragments DISTINCT. Rows that differ only by
     query or fragment (for example /docs#intro and /docs#setup) are listed under
     "related" for a human to look at, and are never merged.
  4. Never edits README.md and never deletes anything. Each duplicate group produces a
     deletion PROPOSAL that pairs the row to keep with the row to delete, and its status is
     always MANUAL_REVIEW_REQUIRED.
  5. The optional live mode (--live) is informational only. A failed request is recorded
     but is never a reason to propose removing a link.

Usage (run from the repository root):
    python3 tools/course_checks/r02-t003.py             # analyse README.md (offline)
    python3 tools/course_checks/r02-t003.py --json
    python3 tools/course_checks/r02-t003.py --live      # also request the 3 selected URLs
    python3 tools/course_checks/r02-t003.py --self-test # offline tests + evidence files

Exit code: 0 = no problem and no duplicate found; 1 = a parsing problem, a duplicate group,
or a failed self-test assertion. Standard library only.
"""

import argparse
import hashlib
import json
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

SCRIPT = Path(__file__).resolve()
REPO_ROOT = SCRIPT.parents[2]
DEFAULT_README = REPO_ROOT / "README.md"
FIXTURE_DIR = SCRIPT.parent / "fixtures" / "r02-t003"
WORK_DIR = REPO_ROOT / "work" / "R02-T003"

CATEGORY = "Continuous Integration"
SELECTED = [
    ("Azure DevOps Health", "https://docs.microsoft.com/en-us/rest/api/resourcehealth"),
    ("Bitrise", "https://api-docs.bitrise.io/"),
    ("Buddy", "https://buddy.works/docs/api/getting-started/overview"),
]

LINK_RE = re.compile(r"^\[(.+)\]\((http.*)\)$")
PENDING = "MANUAL_REVIEW_REQUIRED"

# live mode limits: timeout, low concurrency, small fixed list (the 3 selected URLs)
LIVE_TIMEOUT_SECONDS = 10
CONCURRENCY = 1
USER_AGENT = "r02-t003-check/1.0"


# --------------------------------------------------------------------------- parsing

def is_fence(line):
    """A fenced code block starts/ends with a line beginning with three backticks."""
    return line.lstrip().startswith("```")


def find_section(lines, category):
    """Return (start, end) indexes of the `### category` section (end exclusive).
    Headings inside fenced code blocks are ignored."""
    start = None
    in_fence = False
    for i, line in enumerate(lines):
        if is_fence(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if line.startswith("### "):
            if start is not None:
                return start, i
            if line[4:].strip() == category:
                start = i
    return (start, len(lines)) if start is not None else (None, None)


def split_row(line):
    """Split a table row; removes ONE leading and ONE trailing pipe."""
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def all_rows(lines):
    """Every table row outside fenced code blocks whose first cell is a [Name](url) link."""
    rows, in_fence = [], False
    for i, line in enumerate(lines):
        if is_fence(line):
            in_fence = not in_fence
            continue
        if in_fence or not line.startswith("|") or line.startswith("|:") or line.startswith("|--"):
            continue
        cells = split_row(line)
        m = LINK_RE.match(cells[0]) if cells else None
        if m:
            rows.append({"line": i + 1, "cells": cells, "name": m.group(1), "url": m.group(2)})
    return rows


# --------------------------------------------------------------------------- URL normalization

def normalize_url(url):
    """Conservative normalization. Query and non-empty fragment are kept exactly as written."""
    p = urlsplit(url.strip())
    scheme = p.scheme.lower()
    try:
        host, port = (p.hostname or "").lower(), p.port
    except ValueError:                      # unparsable port: fall back to the raw host text
        host, port = p.netloc.lower(), None
    if host.startswith("www."):
        host = host[4:]
    if port and port != {"http": 80, "https": 443}.get(scheme):
        host = f"{host}:{port}"
    path = p.path or "/"
    if path != "/":
        path = path.rstrip("/") or "/"
    if scheme in ("http", "https"):
        scheme = "https"
    return urlunsplit((scheme, host, path, p.query, p.fragment))   # empty fragment is dropped


def page_key(normalized):
    """Same page ignoring query and fragment (used only to list 'related' rows)."""
    p = urlsplit(normalized)
    return urlunsplit((p.scheme, p.netloc, p.path, "", ""))


# --------------------------------------------------------------------------- analysis

def analyze(readme_path, selected=None):
    selected = selected or SELECTED
    lines = Path(readme_path).read_text(encoding="utf-8").splitlines()
    start, end = find_section(lines, CATEGORY)
    report = {"readme": str(readme_path), "category": CATEGORY, "entries": [], "groups": [],
              "related": [], "proposals": [], "notes": [], "warnings": []}
    if start is None:
        report["entries"] = [{"expected_name": n, "url": u, "problems": ["MISSING_CATEGORY"]} for n, u in selected]
        return report

    rows = all_rows(lines)
    in_section = lambda r: start < r["line"] - 1 < end
    section = [r for r in rows if in_section(r)]
    outside = [r for r in rows if not in_section(r)]

    # --- the selected entries
    for expected_name, url in selected:
        hits = [r for r in section if r["url"] == url]
        if not hits:
            report["entries"].append({"expected_name": expected_name, "url": url,
                                      "category": CATEGORY, "problems": ["MISSING_ENTRY"]})
            continue
        r = hits[0]
        cells = r["cells"]
        problems = []
        if len(cells) < 5 or any(cells[5:]):          # 5 columns, or a 6th that is empty
            problems.append("BAD_COLUMNS")
        entry = {"expected_name": expected_name, "line": r["line"], "category": CATEGORY,
                 "name": r["name"], "url": r["url"], "problems": problems}
        if not problems:
            entry.update({"description": cells[1], "auth": cells[2], "https": cells[3], "cors": cells[4]})
            if r["url"].startswith("https://") != (cells[3] == "Yes"):
                report["warnings"].append(
                    f"HTTPS_COLUMN_MISMATCH: line {r['line']} {r['name']}: URL scheme is "
                    f"{r['url'].split(':')[0]} but the HTTPS column says {cells[3]!r} (informational)")
        report["entries"].append(entry)
        twins = [o["line"] for o in outside if normalize_url(o["url"]) == normalize_url(url)]
        if twins:
            report["notes"].append(
                f"{expected_name}: a matching URL also appears on line(s) {twins} outside the {CATEGORY} "
                f"section. Cross-section matches are not part of this check; review them by hand.")

    # --- duplicate groups (exact + normalized), in order of first appearance
    buckets = {}
    for r in section:
        buckets.setdefault(normalize_url(r["url"]), []).append(r)
    for key, members in buckets.items():
        if len(members) < 2:
            continue
        kind = "EXACT" if len({m["url"] for m in members}) == 1 else "NORMALIZED"
        keep = members[0]
        report["groups"].append({
            "kind": kind, "normalized": key, "keep_line": keep["line"],
            "members": [{"line": m["line"], "name": m["name"], "url": m["url"]} for m in members]})
        for m in members[1:]:
            report["proposals"].append({
                "kind": kind, "keep_line": keep["line"], "delete_line": m["line"],
                "keep_row": lines[keep["line"] - 1], "delete_row": lines[m["line"] - 1],
                "status": PENDING, "reviewed": False})

    # --- related: same page, different query or fragment (kept distinct, never merged)
    by_page = {}
    for key, members in buckets.items():
        by_page.setdefault(page_key(key), []).append((key, members))
    for page, variants in by_page.items():
        if len(variants) > 1:
            report["related"].append({
                "page": page, "reason": "same page with a different query or fragment: kept distinct, not merged",
                "members": [{"line": m["line"], "name": m["name"], "url": m["url"]}
                            for _, ms in variants for m in ms]})
    return report


def findings(report):
    """Number of things that make the command exit non-zero."""
    return sum(1 for e in report["entries"] if e["problems"]) + len(report["groups"])


# --------------------------------------------------------------------------- live mode (informational)

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def http_fetch(url, timeout=LIVE_TIMEOUT_SECONDS):
    """One real request, redirects not followed. Returns (status, location, error)."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT}, method="GET")
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            return resp.status, resp.headers.get("Location"), None
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get("Location"), None
    except Exception as exc:
        return None, None, f"{type(exc).__name__}: {exc}"


def run_live(report, fetch=http_fetch):
    """Request the selected URLs one at a time. The result is recorded, nothing else:
    it never creates, changes or removes a proposal."""
    out = []
    for e in report["entries"]:
        if e.get("url") and e.get("line"):
            status, location, error = fetch(e["url"], LIVE_TIMEOUT_SECONDS)
            out.append({"line": e["line"], "url": e["url"], "status": status, "location": location, "error": error,
                        "action": "NONE: informational only; one failed request is never a reason to remove a link"})
    report["live"] = out
    return out


# --------------------------------------------------------------------------- self-test

class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/slow":
            time.sleep(2)
        status = {"/ok": 200, "/moved": 301, "/slow": 200}.get(self.path, 404)
        try:
            self.send_response(status)
            if status == 301:
                self.send_header("Location", "/ok")
            self.send_header("Content-Length", "0")
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError):
            pass


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def versions():
    git = subprocess.run(["git", "--version"], capture_output=True, text=True).stdout.strip() if shutil.which("git") else None
    return {"python": platform.python_version(), "platform": platform.platform(),
            "tools": "standard library only (argparse, re, json, urllib, http.server, hashlib)", "git": git,
            "limits": {"live_timeout_seconds": LIVE_TIMEOUT_SECONDS, "concurrency": CONCURRENCY,
                       "live_entries": len(SELECTED)}}


def summarize(report):
    return {"problems": sorted({p for e in report["entries"] for p in e["problems"]}),
            "lines": {e["expected_name"]: e.get("line") for e in report["entries"]},
            "groups": [{"kind": g["kind"], "lines": [m["line"] for m in g["members"]]} for g in report["groups"]],
            "proposals": [[p["keep_line"], p["delete_line"]] for p in report["proposals"]],
            "related_pages": len(report["related"]), "notes": len(report["notes"])}


def self_test():
    failures, actual = [], {}

    def expect(label, condition, detail=""):
        if not condition:
            failures.append(f"{label} {detail}".strip())

    expected = json.loads((FIXTURE_DIR / "expected.json").read_text(encoding="utf-8"))
    protected = [FIXTURE_DIR / f for f in expected] + ([DEFAULT_README] if DEFAULT_README.exists() else [])
    hashes_before = {str(p): sha256(p) for p in protected}

    # 1. README fixtures: success and failure cases
    for fixture, exp in expected.items():
        selected = [tuple(x) for x in exp["selected"]] if "selected" in exp else None
        report = analyze(FIXTURE_DIR / fixture, selected)
        got = summarize(report)
        actual[fixture] = got
        expect(f"[{fixture}] problems", got["problems"] == sorted(exp["problems"]), f"expected {exp['problems']}, got {got['problems']}")
        expect(f"[{fixture}] groups", got["groups"] == exp["groups"], f"expected {exp['groups']}, got {got['groups']}")
        expect(f"[{fixture}] proposals (keep, delete)", got["proposals"] == exp["proposals"], f"expected {exp['proposals']}, got {got['proposals']}")
        if "lines" in exp:
            expect(f"[{fixture}] line numbers", got["lines"] == exp["lines"], f"expected {exp['lines']}, got {got['lines']}")
        expect(f"[{fixture}] related pages", got["related_pages"] == exp.get("related_pages", 0), f"got {got['related_pages']}")
        expect(f"[{fixture}] cross-section notes", got["notes"] == exp.get("notes", 0), f"got {got['notes']}")
        by_name = {e["expected_name"]: e for e in report["entries"]}
        for name, want in exp.get("fields", {}).items():                 # e.g. a URL keeps its #fragment
            for key, value in want.items():
                expect(f"[{fixture}] {name}.{key}", by_name[name].get(key) == value, f"expected {value!r}, got {by_name[name].get(key)!r}")
        for bad in exp.get("not_lines", []):                              # rows inside ``` must not be reported
            reported = [e.get("line") for e in report["entries"]] + [m["line"] for g in report["groups"] for m in g["members"]]
            expect(f"[{fixture}] fenced line {bad} not reported", bad not in reported)
        for p in report["proposals"]:                                     # every deletion needs a manual review
            expect(f"[{fixture}] proposal {p['keep_line']}->{p['delete_line']} awaits manual review",
                   p["status"] == PENDING and p["reviewed"] is False and p["keep_row"] and p["delete_row"])
        cmd = [sys.executable, str(SCRIPT), "--readme", str(FIXTURE_DIR / fixture)]
        for name, url in (selected or []):
            cmd += ["--entry", f"{name}={url}"]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        want_exit = 1 if (exp["problems"] or exp["groups"]) else 0
        actual[fixture]["exit_code"] = proc.returncode
        expect(f"[{fixture}] exit code", proc.returncode == want_exit, f"expected {want_exit}, got {proc.returncode}")

    # 2. A failed live request must never create a proposal or remove anything
    clean = analyze(FIXTURE_DIR / "success_no_duplicates.md")
    for label, fetch in (("http_404", lambda u, t: (404, None, None)),
                         ("timeout", lambda u, t: (None, None, "TimeoutError: timed out")),
                         ("http_503", lambda u, t: (503, None, None))):
        rep = analyze(FIXTURE_DIR / "success_no_duplicates.md")
        run_live(rep, fetch)
        expect(f"[live failure {label}] no proposal created", rep["proposals"] == [] and rep["groups"] == [])
        expect(f"[live failure {label}] every request recorded as no-action",
               len(rep["live"]) == 3 and all(r["action"].startswith("NONE") for r in rep["live"]))
        expect(f"[live failure {label}] report otherwise identical", rep["entries"] == clean["entries"])
        actual[f"live_failure:{label}"] = {"proposals": len(rep["proposals"]), "live_results": len(rep["live"])}

    # 3. The real HTTP fetcher against a local server (200, 404, no auto-redirect, timeout)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    base = f"http://127.0.0.1:{server.server_address[1]}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    cases = {"/ok": 200, "/gone": 404, "/moved": 301}
    for path, want in cases.items():
        status, _, error = http_fetch(base + path, 3)
        actual[f"local:{path}"] = status
        expect(f"[local {path}] status", status == want and error is None, f"got {status}, {error}")
    status, _, error = http_fetch(base + "/slow", 0.5)
    actual["local:/slow"] = error
    expect("[local /slow] timeout reported as an error, not a status", status is None and error is not None)
    server.shutdown()

    # 4. Real README: parser must agree with an independent search of the section
    if DEFAULT_README.exists():
        lines = DEFAULT_README.read_text(encoding="utf-8").splitlines()
        s, e = find_section(lines, CATEGORY)
        report = analyze(DEFAULT_README)
        actual["README.md"] = {**summarize(report), "warnings": report["warnings"], "note_text": report["notes"]}
        for entry in report["entries"]:
            url = entry["url"]
            independent = [i + 1 for i in range(s + 1, e) if f"]({url})" in lines[i]]
            in_group = [m["line"] for g in report["groups"] for m in g["members"] if m["url"] == url]
            parser_lines = in_group or [entry.get("line")]
            expect(f"[README {entry['expected_name']}] lines", parser_lines == independent, f"parser={parser_lines} independent={independent}")
            expect(f"[README {entry['expected_name']}] problems", entry["problems"] == [], str(entry["problems"]))
            expect(f"[README {entry['expected_name']}] name", entry.get("name") == entry["expected_name"])

    # 5. The checker must never modify README.md or the fixtures
    hashes_after = {str(p): sha256(p) for p in protected}
    expect("README.md and fixtures unchanged after all checks", hashes_before == hashes_after)

    # 6. Save evidence in work/R02-T003/
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    inputs = WORK_DIR / "inputs"
    inputs.mkdir(exist_ok=True)
    for f in FIXTURE_DIR.glob("*"):
        shutil.copy(f, inputs / f.name)
    if DEFAULT_README.exists():
        (inputs / "README_ci_excerpt.txt").write_text(
            "\n".join(f"{i + 1}: {lines[i][:170]}" for i in range(s, min(s + 10, e))) + "\n", encoding="utf-8")
    (WORK_DIR / "expected.json").write_text(json.dumps(expected, indent=2), encoding="utf-8")
    (WORK_DIR / "actual.json").write_text(json.dumps(actual, indent=2), encoding="utf-8")
    (WORK_DIR / "versions.json").write_text(json.dumps(versions(), indent=2), encoding="utf-8")
    (WORK_DIR / "result.txt").write_text(
        ("FAILED\n" + "\n".join(failures) if failures else "PASSED: all assertions held") + "\n", encoding="utf-8")

    if failures:
        print("SELF-TEST FAILED:")
        for f in failures:
            print("  -", f)
        return 1
    print(f"SELF-TEST PASSED ({len(expected)} README fixtures, 3 live-failure cases, 4 local-server cases, "
          f"real README, README untouched). Evidence in {WORK_DIR}")
    return 0


# --------------------------------------------------------------------------- CLI

def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--readme", default=str(DEFAULT_README), help="README file to check")
    parser.add_argument("--entry", action="append", default=[], metavar="NAME=URL",
                        help="override the selected entries (used by the fixtures); repeatable")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    parser.add_argument("--live", action="store_true", help="request the selected URLs (informational only)")
    parser.add_argument("--self-test", action="store_true", help="run offline tests and save evidence")
    args = parser.parse_args()

    if args.self_test:
        return self_test()

    selected = [tuple(e.partition("=")[0::2]) for e in args.entry] or None
    report = analyze(args.readme, selected)
    if args.live:
        run_live(report)

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for e in report["entries"]:
            status = "OK  " if not e["problems"] else "FAIL"
            print(f"{status} line {e.get('line', '?')}: {e.get('name', e['expected_name'])} | {e.get('url')}"
                  + (f"  problems={e['problems']}" if e["problems"] else ""))
        if not report["groups"]:
            print(f"No duplicate URLs found in the {CATEGORY} section.")
        for g in report["groups"]:
            print(f"DUPLICATE ({g['kind']}) lines {[m['line'] for m in g['members']]}: {g['normalized']}")
        for p in report["proposals"]:
            print(f"PROPOSAL {p['status']}: keep line {p['keep_line']}, delete line {p['delete_line']}")
            print(f"    keep  : {p['keep_row'][:150]}")
            print(f"    delete: {p['delete_row'][:150]}")
        for r in report["related"]:
            print(f"RELATED (not merged) lines {[m['line'] for m in r['members']]}: {r['page']}")
        for n in report["notes"]:
            print("NOTE", n)
        for w in report["warnings"]:
            print("WARN", w)
        for r in report.get("live", []):
            print(f"LIVE line {r['line']}: status={r['status']} error={r['error']}  -> no action")
    return 1 if findings(report) else 0


if __name__ == "__main__":
    sys.exit(main())
