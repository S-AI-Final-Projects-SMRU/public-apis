#!/usr/bin/env python3
"""R02-T005: verify entry metadata for the Photography section of README.md.

What it does
  1. Reads the "### Photography" section (fenced code blocks skipped, ORIGINAL line numbers kept).
     For each selected entry it checks the fields this catalogue actually stores:
     description, Auth, HTTPS and CORS. A missing field is MISSING_FIELD:<field>; a value outside
     the CONTRIBUTING.md vocabulary is BAD_VALUE:<field>.
  2. Builds an EVIDENCE TABLE. For each entry and each stored field it shows the README value,
     the source URL the observed value came from, the observed value, the proposed value and a
     status: MATCHES, CHANGE PROPOSED, or NOT VERIFIED (no evidence was supplied).
  3. A proposed change needs an evidence record (--evidence FILE.json) with a source_url. Without a
     source URL the record is rejected (EVIDENCE_WITHOUT_SOURCE). Every proposal is
     MANUAL_REVIEW_REQUIRED. The script never edits README.md.
  4. The optional --live mode requests each selected documentation page and records its status and
     title. It is informational only: it cannot reliably read Auth or CORS from a web page, and a
     failed request never creates, changes or removes a proposal.

Usage (run from the repository root):
    python3 tools/course_checks/r02-t005.py                          # check README.md, print the table
    python3 tools/course_checks/r02-t005.py --evidence evidence.json # allow proposals from evidence
    python3 tools/course_checks/r02-t005.py --json
    python3 tools/course_checks/r02-t005.py --live                   # record page status (informational)
    python3 tools/course_checks/r02-t005.py --self-test              # offline tests + evidence files

evidence.json format (keyed by the exact URL in README.md):
    {"<url>": {"source_url": "<official docs page>", "auth": "apiKey", "https": "Yes", "cors": "Unknown"}}
    Any field may be left out. Values must use the CONTRIBUTING.md vocabulary.

Exit code: 0 = nothing found; 1 = a missing field, bad value, bad evidence, a proposal, or a failed
self-test assertion. Standard library only.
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

SCRIPT = Path(__file__).resolve()
REPO_ROOT = SCRIPT.parents[2]
DEFAULT_README = REPO_ROOT / "README.md"
FIXTURE_DIR = SCRIPT.parent / "fixtures" / "r02-t005"
WORK_DIR = REPO_ROOT / "work" / "R02-T005"

CATEGORY = "Photography"
SELECTED = [
    ("Screenshotlayer", "https://screenshotlayer.com?utm_source=Github&utm_medium=Referral&utm_campaign=Public-apis-repo-Best-sellers"),
    ("APITemplate.io", "https://apitemplate.io"),
    ("CheetahO", "https://cheetaho.com/docs/getting-started/"),
]
# column index of each stored field: | title | description | Auth | HTTPS | CORS |
COLUMNS = {"description": 1, "auth": 2, "https": 3, "cors": 4}
FIELDS = ["auth", "https", "cors"]
ALLOWED = {
    "auth": ["No", "OAuth", "apiKey", "X-Mashape-Key", "User-Agent"],
    "https": ["Yes", "No"],
    "cors": ["Yes", "No", "Unknown"],
}
LINK_RE = re.compile(r"^\[(.+)\]\((http.*)\)$")
PENDING = "MANUAL_REVIEW_REQUIRED"
MATCHES, CHANGE, NOT_VERIFIED = "MATCHES", "CHANGE PROPOSED", "NOT VERIFIED"

LIVE_TIMEOUT_SECONDS = 10
CONCURRENCY = 1
LIVE_READ_BYTES = 65536
USER_AGENT = "r02-t005-check/1.0"


# --------------------------------------------------------------------------- parsing

def is_fence(line):
    """A fenced code block starts/ends with a line beginning with three backticks."""
    return line.lstrip().startswith("```")


def split_row(line):
    """Split a table row; removes ONE leading and ONE trailing pipe."""
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def find_section(lines, category):
    """Return (start, end) of the `### category` section (end exclusive). Fenced headings ignored."""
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
    """(line_number, cells) for table rows inside the section, fenced code skipped."""
    rows, in_fence = [], False
    for i in range(start + 1, end):
        line = lines[i]
        if is_fence(line):
            in_fence = not in_fence
            continue
        if in_fence or not line.startswith("|") or line.startswith("|:") or line.startswith("|--"):
            continue
        rows.append((i + 1, split_row(line)))
    return rows


# --------------------------------------------------------------------------- analysis

def analyze(readme_path, evidence=None):
    evidence = evidence or {}
    lines = Path(readme_path).read_text(encoding="utf-8").splitlines()
    start, end = find_section(lines, CATEGORY)
    report = {"readme": str(readme_path), "category": CATEGORY, "entries": [], "evidence_problems": [],
              "proposals": [], "table": [], "notes": []}
    if start is None:
        report["entries"] = [{"expected_name": n, "url": u, "problems": ["MISSING_CATEGORY"], "values": {}}
                             for n, u in SELECTED]
        return report

    rows = section_rows(lines, start, end)
    for name, url in SELECTED:
        hits = []
        for line_no, cells in rows:
            m = LINK_RE.match(cells[0])
            if m and m.group(2) == url:
                hits.append((line_no, cells, m.group(1)))
        if not hits:
            report["entries"].append({"expected_name": name, "url": url, "problems": ["MISSING_ENTRY"], "values": {}})
            continue
        line_no, cells, display = hits[0]
        problems, values = [], {}
        if len(hits) > 1:
            problems.append("DUPLICATE_IN_SECTION")
        if len(cells) > 5 and any(cells[5:]):
            problems.append("BAD_COLUMNS")
        for field, idx in COLUMNS.items():
            if idx >= len(cells) or not cells[idx]:
                problems.append(f"MISSING_FIELD:{field}")
                continue
            value = cells[idx].strip("`") if field == "auth" else cells[idx]
            values[field] = value
            if field in ALLOWED and value not in ALLOWED[field]:
                problems.append(f"BAD_VALUE:{field}")
        report["entries"].append({"expected_name": name, "name": display, "url": url, "line": line_no,
                                  "problems": problems, "values": values})

    # evidence-based proposals (a source URL is mandatory)
    by_url = {e["url"]: e for e in report["entries"] if e.get("line")}
    for url, ev in evidence.items():
        entry = by_url.get(url)
        if entry is None:
            report["notes"].append(f"EVIDENCE_UNUSED: no selected entry for {url}")
            continue
        source = str(ev.get("source_url", "")).strip()
        if not source:
            report["evidence_problems"].append({"entry": entry["expected_name"], "code": "EVIDENCE_WITHOUT_SOURCE",
                                                "detail": "each observed value needs the source URL it came from"})
            continue
        for field in FIELDS:
            if field not in ev:
                continue
            observed = str(ev[field]).strip()
            if observed not in ALLOWED[field]:
                report["evidence_problems"].append({"entry": entry["expected_name"],
                                                    "code": f"EVIDENCE_BAD_VALUE:{field}",
                                                    "detail": f"{observed!r} is not an accepted {field} value"})
                continue
            current = entry["values"].get(field)
            if current != observed:
                proposed = f"`{observed}`" if field == "auth" and observed != "No" else observed
                report["proposals"].append({"entry": entry["expected_name"], "field": field, "line": entry["line"],
                                            "current": current, "observed": observed, "source_url": source,
                                            "proposed": proposed, "status": PENDING, "reviewed": False})

    # the evidence table: one row per entry and stored field
    for entry in report["entries"]:
        if not entry.get("line"):
            continue
        ev = evidence.get(entry["url"], {})
        source = str(ev.get("source_url", "")).strip()
        for field in FIELDS:
            proposal = next((p for p in report["proposals"] if p["entry"] == entry["expected_name"] and p["field"] == field), None)
            if proposal:
                status = CHANGE
            elif source and field in ev and str(ev[field]).strip() in ALLOWED[field]:
                status = MATCHES
            else:
                status = NOT_VERIFIED
            report["table"].append({"entry": entry["expected_name"], "field": field,
                                    "readme": entry["values"].get(field), "source_url": source or None,
                                    "observed": str(ev[field]).strip() if field in ev else None,
                                    "proposed": proposal["proposed"] if proposal else None, "status": status})
    return report


def findings(report):
    """Number of things that make the command exit non-zero."""
    return (sum(1 for e in report["entries"] if e["problems"]) + len(report["evidence_problems"])
            + len(report["proposals"]))


# --------------------------------------------------------------------------- live mode (informational)

def fetch_page(url, timeout=LIVE_TIMEOUT_SECONDS):
    """Request one documentation page and record its status and title. Never raises."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(LIVE_READ_BYTES).decode("utf-8", errors="replace")
            t = re.search(r"<title[^>]*>(.*?)</title>", body, re.IGNORECASE | re.DOTALL)
            return {"url": url, "status": resp.status, "final_url": resp.geturl(),
                    "title": " ".join(t.group(1).split()) if t else None, "error": None}
    except urllib.error.HTTPError as exc:
        return {"url": url, "status": exc.code, "final_url": url, "title": None, "error": None}
    except Exception as exc:
        return {"url": url, "status": None, "final_url": None, "title": None,
                "error": f"{type(exc).__name__}: {exc}"}


def run_live(report, fetch=fetch_page):
    """Record page status and title for a person to compare with the table. Changes nothing."""
    out = []
    for e in report["entries"]:
        if e.get("url") and e.get("line"):
            r = fetch(e["url"], LIVE_TIMEOUT_SECONDS)
            r["line"] = e["line"]
            r["action"] = "NONE: informational; a person compares the page with the table"
            out.append(r)
    report["live"] = out
    return out


# --------------------------------------------------------------------------- self-test

class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        body, status = b"", 200
        if self.path == "/docs":
            body = b"<html><head><title> Screenshot   API Docs </title></head><body></body></html>"
        elif self.path == "/slow":
            time.sleep(2)
        elif self.path != "/ok":
            status = 404
        try:
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def versions():
    git = subprocess.run(["git", "--version"], capture_output=True, text=True).stdout.strip() if shutil.which("git") else None
    return {"python": platform.python_version(), "platform": platform.platform(),
            "tools": "standard library only (argparse, re, json, urllib, http.server, hashlib)", "git": git,
            "limits": {"live_timeout_seconds": LIVE_TIMEOUT_SECONDS, "concurrency": CONCURRENCY,
                       "live_entries": len(SELECTED), "live_read_bytes": LIVE_READ_BYTES}}


def summarize(report):
    return {
        "problems": sorted(f"{e['expected_name']}:{p}" for e in report["entries"] for p in e["problems"]),
        "evidence_problems": sorted(f"{p['entry']}:{p['code']}" for p in report["evidence_problems"]),
        "proposals": [[p["entry"], p["field"], p["proposed"]] for p in report["proposals"]],
        "lines": {e["expected_name"]: e.get("line") for e in report["entries"]},
        "table": [[t["entry"], t["field"], t["status"]] for t in report["table"]],
    }


def self_test():
    failures, actual = [], {}

    def expect(label, condition, detail=""):
        if not condition:
            failures.append(f"{label} {detail}".strip())

    cases = json.loads((FIXTURE_DIR / "expected.json").read_text(encoding="utf-8"))
    protected = sorted({FIXTURE_DIR / f for c in cases.values() for f in (c["readme"], c.get("evidence")) if f})
    protected += [DEFAULT_README] if DEFAULT_README.exists() else []
    hashes_before = {str(p): sha256(p) for p in protected}

    # 1. Fixtures: success and failure cases (including a missing required field)
    for name, exp in cases.items():
        evidence = json.loads((FIXTURE_DIR / exp["evidence"]).read_text(encoding="utf-8")) if exp.get("evidence") else None
        report = analyze(FIXTURE_DIR / exp["readme"], evidence)
        got = summarize(report)
        actual[name] = got
        for key in ("problems", "evidence_problems", "proposals"):
            expect(f"[{name}] {key}", got[key] == sorted(exp.get(key, [])) if key != "proposals" else got[key] == exp.get(key, []),
                   f"expected {exp.get(key, [])}, got {got[key]}")
        if "lines" in exp:
            expect(f"[{name}] line numbers", got["lines"] == exp["lines"], f"expected {exp['lines']}, got {got['lines']}")
        for entry, field, status in exp.get("table", []):
            expect(f"[{name}] table {entry}/{field}", [entry, field, status] in got["table"],
                   f"expected {status}, table has {[t for t in got['table'] if t[0] == entry and t[1] == field]}")
        for bad in exp.get("not_lines", []):
            reported = [e.get("line") for e in report["entries"]]
            expect(f"[{name}] fenced line {bad} not reported", bad not in reported)
        for p in report["proposals"]:
            expect(f"[{name}] proposal {p['entry']}/{p['field']} cites a source and awaits review",
                   bool(p["source_url"]) and p["status"] == PENDING and p["reviewed"] is False)
        proc = subprocess.run([sys.executable, str(SCRIPT), "--readme", str(FIXTURE_DIR / exp["readme"])]
                              + (["--evidence", str(FIXTURE_DIR / exp["evidence"])] if exp.get("evidence") else []),
                              capture_output=True, text=True)
        want_exit = 1 if exp.get("exit", 0) else 0
        actual[name]["exit_code"] = proc.returncode
        expect(f"[{name}] exit code", proc.returncode == want_exit, f"expected {want_exit}, got {proc.returncode}")

    # 2. Live failures must never create, change or remove a proposal or a problem
    base = analyze(FIXTURE_DIR / "success_fields_complete.md")
    trap = lambda u, t: {"url": u, "status": 200, "final_url": u, "title": "Free screenshot API, no key needed", "error": None}
    for label, fetch in (("http_404", lambda u, t: {"url": u, "status": 404, "final_url": u, "title": None, "error": None}),
                         ("timeout", lambda u, t: {"url": u, "status": None, "final_url": None, "title": None, "error": "TimeoutError: timed out"}),
                         ("page_says_no_key", trap)):
        rep = analyze(FIXTURE_DIR / "success_fields_complete.md")
        run_live(rep, fetch)
        expect(f"[live {label}] no proposal or problem created", rep["proposals"] == [] and findings(rep) == findings(base))
        expect(f"[live {label}] table and entries unchanged", rep["table"] == base["table"] and rep["entries"] == base["entries"])
        expect(f"[live {label}] every request recorded as no-action",
               len(rep["live"]) == 3 and all(r["action"].startswith("NONE") for r in rep["live"]))
        actual[f"live:{label}"] = {"proposals": len(rep["proposals"]), "recorded": len(rep["live"])}

    # 3. The real page reader against a local server
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    base_url = f"http://127.0.0.1:{server.server_address[1]}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    r = fetch_page(base_url + "/docs", 3)
    actual["local:/docs"] = {"status": r["status"], "title": r["title"]}
    expect("[local /docs] status and title read", r["status"] == 200 and r["title"] == "Screenshot API Docs", str(r))
    r = fetch_page(base_url + "/gone", 3)
    expect("[local /gone] 404 recorded", r["status"] == 404 and r["title"] is None, str(r))
    r = fetch_page(base_url + "/slow", 0.5)
    actual["local:/slow"] = r["error"]
    expect("[local /slow] timeout reported as an error", r["status"] is None and r["error"] is not None, str(r))
    server.shutdown()

    # 4. Real README: parser must agree with an independent search and split of the same row
    if DEFAULT_README.exists():
        lines = DEFAULT_README.read_text(encoding="utf-8").splitlines()
        s, e = find_section(lines, CATEGORY)
        report = analyze(DEFAULT_README)
        actual["README.md"] = {**summarize(report), "warnings": report["notes"]}
        for entry in report["entries"]:
            url = entry["url"]
            independent = [i + 1 for i in range(s + 1, e) if f"]({url})" in lines[i] and lines[i].startswith("|")]
            expect(f"[README {entry['expected_name']}] line", [entry.get("line")] == independent,
                   f"parser={entry.get('line')} independent={independent}")
            if independent:
                cells = [c.strip() for c in lines[independent[0] - 1].strip().strip("|").split("|")]
                expect(f"[README {entry['expected_name']}] auth/https/cors match an independent split",
                       entry["values"].get("https") == cells[3] and entry["values"].get("cors") == cells[4]
                       and entry["values"].get("auth") == cells[2].strip("`"), str(cells))
            expect(f"[README {entry['expected_name']}] problems", entry["problems"] == [], str(entry["problems"]))
        expect("[README] no evidence supplied, so nothing is proposed", report["proposals"] == [])

    # 5. The checker must never modify README.md, the fixtures or the evidence files
    expect("README.md and fixtures unchanged after all checks",
           hashes_before == {str(p): sha256(p) for p in protected})

    # 6. Save evidence in work/R02-T005/
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    inputs = WORK_DIR / "inputs"
    inputs.mkdir(exist_ok=True)
    for f in FIXTURE_DIR.glob("*"):
        shutil.copy(f, inputs / f.name)
    if DEFAULT_README.exists():
        (inputs / "README_photography_excerpt.txt").write_text(
            "\n".join(f"{i + 1}: {lines[i][:170]}" for i in range(s, min(s + 8, e))) + "\n", encoding="utf-8")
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
    print(f"SELF-TEST PASSED ({len(cases)} fixture cases, 3 live cases, 3 local-server cases, real README, "
          f"README untouched). Evidence in {WORK_DIR}")
    return 0


# --------------------------------------------------------------------------- CLI

def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--readme", default=str(DEFAULT_README), help="README file to check")
    parser.add_argument("--evidence", help="JSON file with evidence records keyed by URL")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    parser.add_argument("--live", action="store_true", help="record page status (informational only)")
    parser.add_argument("--self-test", action="store_true", help="run offline tests and save evidence")
    args = parser.parse_args()

    if args.self_test:
        return self_test()

    evidence = json.loads(Path(args.evidence).read_text(encoding="utf-8")) if args.evidence else None
    report = analyze(args.readme, evidence)
    if args.live:
        run_live(report)

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for e in report["entries"]:
            status = "OK  " if not e["problems"] else "FAIL"
            print(f"{status} line {e.get('line', '?')}: {e.get('name', e['expected_name'])}"
                  + (f"  problems={e['problems']}" if e["problems"] else ""))
        if report["table"]:
            print("\nEvidence table")
            print("| Entry | Field | README | Source URL | Observed | Proposed | Status |")
            print("|---|---|---|---|---|---|---|")
            for t in report["table"]:
                print(f"| {t['entry']} | {t['field']} | {t['readme']} | {t['source_url'] or '-'} | "
                      f"{t['observed'] or '-'} | {t['proposed'] or '-'} | {t['status']} |")
        for p in report["evidence_problems"]:
            print(f"FAIL evidence {p['code']} ({p['entry']}): {p['detail']}")
        for p in report["proposals"]:
            print(f"PROPOSAL {p['status']}: {p['entry']} {p['field']}: {p['current']!r} -> {p['proposed']!r} "
                  f"(source: {p['source_url']})")
        for n in report["notes"]:
            print("NOTE", n)
        for r in report.get("live", []):
            print(f"LIVE line {r['line']}: status={r['status']} title={r['title']!r} error={r['error']}  -> no action")
    return 1 if findings(report) else 0


if __name__ == "__main__":
    sys.exit(main())
