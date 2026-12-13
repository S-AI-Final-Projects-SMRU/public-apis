#!/usr/bin/env python3
"""R02-T006: fixture-based parser and validator for the Transportation list in README.md.

The whole suite runs with NETWORK ACCESS DISABLED. Live availability checks are optional
(--live), informational, and never change a result.

What it does
  1. Reads the "### Transportation" section only (fenced code blocks skipped, ORIGINAL line
     numbers kept).
  2. Matches the three selected entries by their exact URL, never by name. A similar name
     (for example "Aether-X Port Congestion Oracle") must not be mistaken for a selected entry.
  3. Validates every data row in the section:
       - malformed rows: not a [Name](url) link, wrong number of columns, a URL that is not
         http(s) or contains whitespace (BAD_URL)
       - selected entries: MISSING_FIELD:<field>, BAD_VALUE:<field>, MISSING_ENTRY
  4. Keeps unusual but valid URL characters exactly as written (query strings, %-encoding,
     fragments, non-ASCII letters). Nothing is re-encoded or normalised.
  5. Optional --live: requests each selected URL once (timeout, one at a time) and records the
     status. It cannot change a finding, a proposal or a file.

Usage (run from the repository root):
    python3 tools/course_checks/r02-t006.py               # offline check of README.md
    python3 tools/course_checks/r02-t006.py --json
    python3 tools/course_checks/r02-t006.py --live        # optional, informational
    python3 tools/course_checks/r02-t006.py --self-test   # offline test suite, writes work/R02-T006/

Exit code: 0 = nothing found; 1 = a malformed row, a selected-entry problem, or a failed self-test assertion.
Standard library only.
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
from urllib.parse import urlsplit

SCRIPT = Path(__file__).resolve()
REPO_ROOT = SCRIPT.parents[2]
DEFAULT_README = REPO_ROOT / "README.md"
FIXTURE_DIR = SCRIPT.parent / "fixtures" / "r02-t006"
WORK_DIR = REPO_ROOT / "work" / "R02-T006"

CATEGORY = "Transportation"
SELECTED = [
    ("ADS-B Exchange", "https://www.adsbexchange.com/data/"),
    ("Aether-X Port Congestion", "https://aether-x-oracle-production.up.railway.app/docs"),
    ("AirportMiles", "https://airportmiles.com/api"),
]
FIELDS = {"description": 1, "auth": 2, "https": 3, "cors": 4}
ALLOWED = {"auth": ["No", "OAuth", "apiKey", "X-Mashape-Key", "User-Agent"],
           "https": ["Yes", "No"], "cors": ["Yes", "No", "Unknown"]}
LINK_RE = re.compile(r"^\[(.+)\]\((.*)\)$")

LIVE_TIMEOUT_SECONDS = 10
CONCURRENCY = 1
USER_AGENT = "r02-t006-check/1.0"


# --------------------------------------------------------------------------- parsing

def is_fence(line):
    return line.lstrip().startswith("```")


def split_row(line):
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def find_section(lines, category):
    start, in_fence = None, False
    for i, line in enumerate(lines):
        if is_fence(line):
            in_fence = not in_fence
            continue
        if in_fence or not line.startswith("### "):
            continue
        if start is not None:
            return start, i
        if line[4:].strip() == category:
            start = i
    return (start, len(lines)) if start is not None else (None, None)


def section_rows(lines, start, end):
    """(line_number, raw_line) for every data row (starts with '|') inside the section, fences skipped."""
    rows, in_fence = [], False
    for i in range(start + 1, end):
        line = lines[i]
        if is_fence(line):
            in_fence = not in_fence
            continue
        if in_fence or not line.startswith("|") or line.startswith("|:") or line.startswith("|--"):
            continue
        rows.append((i + 1, line))
    return rows


def url_problem(url):
    """None if the URL is usable as written; otherwise a reason. Unusual characters are allowed."""
    if not url or any(ch.isspace() for ch in url):
        return "contains whitespace or is empty"
    p = urlsplit(url)
    if p.scheme not in ("http", "https") or not p.netloc:
        return "not an http(s) URL"
    return None


def parse_row(line):
    """Return (name, url, cells, problem_code_or_None)."""
    cells = split_row(line)
    if not cells or not cells[0]:
        return None, None, cells, "BAD_TITLE_SYNTAX"
    m = LINK_RE.match(cells[0])
    if not m:
        return None, None, cells, "BAD_TITLE_SYNTAX"
    name, url = m.group(1), m.group(2)
    if len(cells) < 5 or any(cells[5:]):
        return name, url, cells, "BAD_COLUMNS"
    return name, url, cells, None


# --------------------------------------------------------------------------- analysis

def analyze(readme_path, selected=None):
    selected = selected or SELECTED
    lines = Path(readme_path).read_text(encoding="utf-8").splitlines()
    start, end = find_section(lines, CATEGORY)
    report = {"readme": str(readme_path), "category": CATEGORY, "entries": [], "malformed": [], "notes": []}
    if start is None:
        report["entries"] = [{"expected_name": n, "url": u, "problems": ["MISSING_CATEGORY"], "values": {}}
                             for n, u in selected]
        return report

    parsed = []
    for line_no, raw in section_rows(lines, start, end):
        name, url, cells, code = parse_row(raw)
        if code is None:
            reason = url_problem(url)
            if reason:
                code = f"BAD_URL ({reason})"
        if code:
            report["malformed"].append({"line": line_no, "code": code, "row": raw[:120]})
        parsed.append({"line": line_no, "name": name, "url": url, "cells": cells, "code": code})

    for expected_name, url in selected:
        hits = [p for p in parsed if p["url"] == url]          # exact URL, never the name
        if not hits:
            report["entries"].append({"expected_name": expected_name, "url": url,
                                      "problems": ["MISSING_ENTRY"], "values": {}})
            continue
        row = hits[0]
        problems, values = [], {}
        if len(hits) > 1:
            problems.append("DUPLICATE_IN_SECTION")
        if row["code"] and row["code"] != "BAD_COLUMNS":
            problems.append(row["code"].split(" ")[0])
        cells = row["cells"]
        for field, idx in FIELDS.items():
            if idx >= len(cells) or not cells[idx]:
                problems.append(f"MISSING_FIELD:{field}")
                continue
            value = cells[idx].strip("`") if field == "auth" else cells[idx]
            values[field] = value
            if field in ALLOWED and value not in ALLOWED[field]:
                problems.append(f"BAD_VALUE:{field}")
        if row["code"] == "BAD_COLUMNS":
            problems.append("BAD_COLUMNS")
        report["entries"].append({"expected_name": expected_name, "name": row["name"], "url": url,
                                  "line": row["line"], "problems": problems, "values": values})
    selected_urls = [u for _, u in selected]
    for p in parsed:
        if p["name"] and p["url"] not in selected_urls:
            for expected_name, _ in selected:
                if expected_name.lower() in p["name"].lower():
                    report["notes"].append(f"line {p['line']}: '{p['name']}' has a similar name to the selected "
                                           f"entry '{expected_name}'; it is not matched because the URL differs")
    return report


def findings(report):
    return sum(1 for e in report["entries"] if e["problems"]) + len(report["malformed"])


# --------------------------------------------------------------------------- optional live check

def fetch_status(url, timeout=LIVE_TIMEOUT_SECONDS):
    """One request, redirects followed, body not read. Never raises."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return {"url": url, "status": resp.status, "error": None}
    except urllib.error.HTTPError as exc:
        return {"url": url, "status": exc.code, "error": None}
    except Exception as exc:
        return {"url": url, "status": None, "error": f"{type(exc).__name__}: {exc}"}


def run_live(report, fetch=fetch_status):
    out = []
    for e in report["entries"]:
        if e.get("line"):
            r = fetch(e["url"], LIVE_TIMEOUT_SECONDS)
            r["line"] = e["line"]
            r["action"] = "NONE: informational; a failed request never changes a result"
            out.append(r)
    report["live"] = out
    return out


# --------------------------------------------------------------------------- self-test

class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        status = 200 if self.path == "/ok" else 404
        if self.path == "/slow":
            time.sleep(2)
            status = 200
        try:
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError):
            pass


NETWORK_ATTEMPTS = []


def _blocked_network(name):
    def blocked(*args, **kwargs):
        NETWORK_ATTEMPTS.append(f"{name}{args[:1]}")   # recorded even if the caller swallows the error
        raise OSError(f"offline test: {name} is blocked")
    return blocked


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def versions():
    git = subprocess.run(["git", "--version"], capture_output=True, text=True).stdout.strip() if shutil.which("git") else None
    return {"python": platform.python_version(), "platform": platform.platform(),
            "tools": "standard library only (argparse, re, json, urllib, http.server, hashlib)", "git": git,
            "network_during_offline_tests": "disabled by design: fetch_status is replaced by a function that fails if called",
            "limits": {"live_timeout_seconds": LIVE_TIMEOUT_SECONDS, "concurrency": CONCURRENCY,
                       "live_entries": len(SELECTED)}}


def summarize(report):
    return {
        "problems": sorted(f"{e['expected_name']}:{p}" for e in report["entries"] for p in e["problems"]),
        "malformed": sorted(f"{m['line']}:{m['code']}" for m in report["malformed"]),
        "lines": {e["expected_name"]: e.get("line") for e in report["entries"]},
        "urls": {e["expected_name"]: e["url"] for e in report["entries"]},
        "values": {e["expected_name"]: e.get("values") for e in report["entries"]},
    }


def self_test():
    failures, actual = [], {}

    def expect(label, condition, detail=""):
        if not condition:
            failures.append(f"{label} {detail}".strip())

    cases = json.loads((FIXTURE_DIR / "expected.json").read_text(encoding="utf-8"))
    protected = sorted({FIXTURE_DIR / c["readme"] for c in cases.values()} | {FIXTURE_DIR / "expected.json"})
    protected += [DEFAULT_README] if DEFAULT_README.exists() else []
    hashes_before = {str(p): sha256(p) for p in protected}

    def no_network(url, timeout):
        raise AssertionError(f"offline test tried to reach the network: {url}")

    # 1. Fixtures, with socket creation blocked so the offline suite cannot reach the network
    import socket
    saved = {n: getattr(socket, n) for n in ("socket", "getaddrinfo", "create_connection")}
    socket.socket = _blocked_network("socket.socket")
    socket.getaddrinfo = _blocked_network("socket.getaddrinfo")
    socket.create_connection = _blocked_network("socket.create_connection")
    NETWORK_ATTEMPTS.clear()
    try:
        for name, exp in cases.items():
            report = analyze(FIXTURE_DIR / exp["readme"])
            got = summarize(report)
            actual[name] = got
            expect(f"[{name}] problems", got["problems"] == sorted(exp.get("problems", [])),
                   f"expected {sorted(exp.get('problems', []))}, got {got['problems']}")
            expect(f"[{name}] malformed", got["malformed"] == sorted(exp.get("malformed", [])),
                   f"expected {sorted(exp.get('malformed', []))}, got {got['malformed']}")
            for key in ("lines", "urls", "values"):
                if key in exp:
                    expect(f"[{name}] {key}", got[key] == exp[key], f"expected {exp[key]}, got {got[key]}")
            for bad in exp.get("not_lines", []):
                expect(f"[{name}] fenced line {bad} not reported",
                       bad not in [e.get("line") for e in report["entries"]] + [m["line"] for m in report["malformed"]])
            if exp.get("notes"):
                expect(f"[{name}] similar-name note printed", any("similar name" in n for n in report["notes"]), str(report["notes"]))
            run_proc = subprocess.run([sys.executable, str(SCRIPT), "--readme", str(FIXTURE_DIR / exp["readme"])],
                                      capture_output=True, text=True)
            want = 1 if exp.get("exit", 0) else 0
            actual[name]["exit_code"] = run_proc.returncode
            expect(f"[{name}] exit code", run_proc.returncode == want, f"expected {want}, got {run_proc.returncode}")
    finally:
        for n, f in saved.items():
            setattr(socket, n, f)
    expect("[offline] no network attempt was made by the fixture cases", NETWORK_ATTEMPTS == [], str(NETWORK_ATTEMPTS))

    # 2. Optional live check: a failed or hostile response changes nothing
    base_report = analyze(FIXTURE_DIR / "success_valid_rows.md")
    base_findings = findings(base_report)
    for label, fetch in (("http_404", lambda u, t: {"url": u, "status": 404, "error": None}),
                         ("timeout", lambda u, t: {"url": u, "status": None, "error": "TimeoutError: timed out"}),
                         ("status_200_but_say_no_key", lambda u, t: {"url": u, "status": 200, "error": None})):
        rep = analyze(FIXTURE_DIR / "success_valid_rows.md")
        run_live(rep, fetch)
        expect(f"[live {label}] findings unchanged", findings(rep) == base_findings)
        expect(f"[live {label}] entries unchanged", rep["entries"] == base_report["entries"])
        expect(f"[live {label}] every request recorded as no-action",
               len(rep["live"]) == 3 and all(r["action"].startswith("NONE") for r in rep["live"]))
        actual[f"live:{label}"] = {"findings": findings(rep), "recorded": len(rep["live"])}

    # 3. The real request function against a local server (no external network)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    base = f"http://127.0.0.1:{server.server_address[1]}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    r = fetch_status(base + "/ok", 3)
    expect("[local /ok] status 200", r["status"] == 200 and r["error"] is None, str(r))
    r = fetch_status(base + "/gone", 3)
    expect("[local /gone] status 404 recorded", r["status"] == 404, str(r))
    r = fetch_status(base + "/slow", 0.5)
    expect("[local /slow] timeout reported as an error", r["status"] is None and r["error"] is not None, str(r))
    server.shutdown()

    # 4. Real README: parser must agree with an independent search of the same section
    if DEFAULT_README.exists():
        lines = DEFAULT_README.read_text(encoding="utf-8").splitlines()
        s, e = find_section(lines, CATEGORY)
        report = analyze(DEFAULT_README)
        actual["README.md"] = {**summarize(report), "notes": report["notes"]}
        for entry in report["entries"]:
            independent = [i + 1 for i in range(s + 1, e) if f"]({entry['url']})" in lines[i] and lines[i].startswith("|")]
            expect(f"[README {entry['expected_name']}] line", [entry.get("line")] == independent,
                   f"parser={entry.get('line')} independent={independent}")
            expect(f"[README {entry['expected_name']}] problems", entry["problems"] == [], str(entry["problems"]))
        # Known finding, verified by this checker: one row (Transport for Finland) has a space
        # inside its URL. The checker reports it; it is not one of the three selected entries,
        # so README.md is not changed for it in this task.
        known = ["2857:BAD_URL (contains whitespace or is empty)"]
        got_mal = sorted(f"{m['line']}:{m['code']}" for m in report["malformed"])
        expect("[README] malformed rows are exactly the known finding", got_mal == known, str(got_mal))

    # 5. The suite must not change README.md or any fixture
    expect("README.md and fixtures unchanged after all checks",
           hashes_before == {str(p): sha256(p) for p in protected})

    # 6. Save evidence in work/R02-T006/
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    inputs = WORK_DIR / "inputs"
    inputs.mkdir(exist_ok=True)
    for f in FIXTURE_DIR.glob("*"):
        shutil.copy(f, inputs / f.name)
    (WORK_DIR / "expected.json").write_text(json.dumps(cases, indent=2), encoding="utf-8")
    (WORK_DIR / "actual.json").write_text(json.dumps(actual, indent=2), encoding="utf-8")
    (WORK_DIR / "versions.json").write_text(json.dumps(versions(), indent=2), encoding="utf-8")
    (WORK_DIR / "result.txt").write_text(
        ("FAILED\n" + "\n".join(failures) if failures else "PASSED: all assertions held") + "\n", encoding="utf-8")

    if failures:
        print("SELF-TEST FAILED:")
        for f in failures:
            print("  -", f)
        return 1
    print(f"SELF-TEST PASSED ({len(cases)} fixture cases, 3 live cases, 3 local-server cases, real README; "
          f"network disabled for offline tests; README untouched). Evidence in {WORK_DIR}")
    return 0


# --------------------------------------------------------------------------- CLI

def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--readme", default=str(DEFAULT_README), help="README file to check")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    parser.add_argument("--live", action="store_true", help="optional live status check (informational)")
    parser.add_argument("--self-test", action="store_true", help="run the offline test suite and save evidence")
    args = parser.parse_args()

    if args.self_test:
        return self_test()

    report = analyze(args.readme)
    if args.live:
        run_live(report)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for e in report["entries"]:
            status = "OK  " if not e["problems"] else "FAIL"
            print(f"{status} line {e.get('line', '?')}: {e.get('name', e['expected_name'])} | {e['url']}"
                  + (f"  problems={e['problems']}" if e["problems"] else ""))
        for m in report["malformed"]:
            print(f"FAIL malformed line {m['line']}: {m['code']}  ({m['row']})")
        for n in report["notes"]:
            print("NOTE", n)
        for r in report.get("live", []):
            print(f"LIVE line {r['line']}: status={r['status']} error={r['error']}  -> no action")
    return 1 if findings(report) else 0


if __name__ == "__main__":
    sys.exit(main())
