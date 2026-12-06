#!/usr/bin/env python3
"""R02-T001: parse selected Cryptocurrency entries from README.md.

For three selected entries (Coinlayer, 0x, 1inch) this check extracts:
display name, URL, category, description, Auth, HTTPS, CORS, and the
ORIGINAL README line number (1-based, same as an editor or `grep -n`).
It then validates each entry against the rules in CONTRIBUTING.md.

Usage (run from the repository root):
    python3 tools/course_checks/r02-t001.py                # check README.md
    python3 tools/course_checks/r02-t001.py --json         # machine-readable output
    python3 tools/course_checks/r02-t001.py --live         # also test the URLs (needs internet)
    python3 tools/course_checks/r02-t001.py --self-test    # offline tests + evidence files

Exit code: 0 = all assertions passed, 1 = a problem / failed assertion.
Standard library only, so there is nothing to install.
"""

import argparse
import http.server
import json
import platform
import re
import shutil
import socketserver
import string
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SCRIPT = Path(__file__).resolve()
REPO_ROOT = SCRIPT.parents[2]
DEFAULT_README = REPO_ROOT / "README.md"
FIXTURE_DIR = SCRIPT.parent / "fixtures" / "r02-t001"
WORK_DIR = REPO_ROOT / "work" / "R02-T001"

CATEGORY = "Cryptocurrency"

# The small, fixed entry list for this task (name, exact URL as written in README).
SELECTED = [
    ("Coinlayer", "https://coinlayer.com?utm_source=Github&utm_medium=Referral&utm_campaign=Public-apis-repo-Best-sellers"),
    ("0x", "https://docs.0x.org/"),
    ("1inch", "https://business.1inch.com/portal/documentation"),
]

# Rules copied from CONTRIBUTING.md / scripts/validate/format.py
AUTH_KEYS = ["apiKey", "OAuth", "X-Mashape-Key", "User-Agent", "No"]
HTTPS_KEYS = ["Yes", "No"]
CORS_KEYS = ["Yes", "No", "Unknown"]
MAX_DESCRIPTION = 100
NUM_COLUMNS = 5
LINK_RE = re.compile(r"^\[(.+)\]\((http.*)\)$")
TLD_RE = re.compile(r"\.(com|org|net|io|dev|app|co)$", re.IGNORECASE)

# Live-request limits required by the task: timeout, low concurrency, small fixed list.
LIVE_TIMEOUT_SECONDS = 10
LIVE_MAX_WORKERS = 2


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
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def check_entry(cells):
    """Validate one row's cells. Returns a list of problem codes."""
    if len(cells) != NUM_COLUMNS:
        return ["BAD_COLUMNS"]
    title, desc, auth, https, cors = cells
    problems = []

    match = LINK_RE.match(title)
    if not match:
        problems.append("BAD_TITLE_SYNTAX")
    else:
        name, url = match.groups()
        if name.upper().endswith(" API"):
            problems.append("TITLE_ENDS_WITH_API")
        if TLD_RE.search(name):
            problems.append("TITLE_HAS_TLD")
        if not url.startswith("https://"):
            problems.append("URL_NOT_HTTPS")

    if not desc:
        problems.append("DESC_EMPTY")
    else:
        if desc[0].upper() != desc[0]:
            problems.append("DESC_NOT_CAPITALIZED")
        if desc[-1] in string.punctuation:
            problems.append("DESC_TRAILING_PUNCTUATION")
        if len(desc) > MAX_DESCRIPTION:
            problems.append("DESC_TOO_LONG")

    if auth != "No" and not (auth.startswith("`") and auth.endswith("`")):
        problems.append("AUTH_NOT_BACKTICKED")
    if auth.replace("`", "") not in AUTH_KEYS:
        problems.append("BAD_AUTH")
    if https not in HTTPS_KEYS:
        problems.append("BAD_HTTPS")
    if cors not in CORS_KEYS:
        problems.append("BAD_CORS")
    return problems


def parse_readme(readme_path, selected=None):
    """Parse the selected entries and return a report dict.
    `selected` (list of (name, url)) overrides SELECTED; used by the fixtures."""
    selected = selected or SELECTED
    lines = Path(readme_path).read_text(encoding="utf-8").splitlines()
    start, end = find_section(lines, CATEGORY)
    report = {"readme": str(readme_path), "category": CATEGORY, "entries": [], "warnings": []}
    if start is None:
        report["entries"] = [
            {"expected_name": n, "url": u, "problems": ["MISSING_CATEGORY"]} for n, u in selected
        ]
        return report

    # Every table row in the category: (line_number, cells)
    rows = []
    in_fence = False
    for i in range(start + 1, end):
        line = lines[i]
        if is_fence(line):          # skip everything between the opening and closing fence
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        if line.startswith("|") and not line.startswith("|:") and not line.startswith("|--"):
            rows.append((i + 1, split_row(line)))

    for expected_name, url in selected:
        hits = [(n, c) for n, c in rows if c and LINK_RE.match(c[0]) and LINK_RE.match(c[0]).group(2) == url]
        if not hits:
            report["entries"].append({"expected_name": expected_name, "url": url,
                                      "category": CATEGORY, "problems": ["MISSING_ENTRY"]})
            continue
        line_no, cells = hits[0]
        problems = check_entry(cells)
        if len(hits) > 1:
            problems.append("DUPLICATE_ENTRY")
        entry = {"expected_name": expected_name, "line": line_no, "category": CATEGORY, "problems": problems}
        if len(cells) == NUM_COLUMNS:
            m = LINK_RE.match(cells[0])
            entry.update({
                "name": m.group(1) if m else None,
                "url": m.group(2) if m else None,
                "description": cells[1], "auth": cells[2], "https": cells[3], "cors": cells[4],
            })
        report["entries"].append(entry)

    # Alphabetical-order evidence (CONTRIBUTING.md rule). Reported as a warning only:
    # the repository's own validator already flags this category.
    names = []
    for line_no, cells in rows:
        m = LINK_RE.match(cells[0]) if cells else None
        if m:
            names.append((line_no, m.group(1).upper()))
    for idx, (line_no, name) in enumerate(names):
        if not any(e.get("line") == line_no for e in report["entries"]):
            continue
        prev_name = names[idx - 1][1] if idx > 0 else None
        next_name = names[idx + 1][1] if idx + 1 < len(names) else None
        if (prev_name and prev_name > name) or (next_name and name > next_name):
            report["warnings"].append(
                f"ORDER: line {line_no} '{name}' is out of alphabetical order "
                f"(previous: {prev_name}, next: {next_name})")
    return report


def report_ok(report):
    return all(not e["problems"] for e in report["entries"])


# --------------------------------------------------------------------------- live check

def check_url(url, timeout=LIVE_TIMEOUT_SECONDS):
    req = urllib.request.Request(url, headers={"User-Agent": "r02-t001-check/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return {"url": url, "status": resp.status, "error": None}
    except urllib.error.HTTPError as exc:
        return {"url": url, "status": exc.code, "error": None}
    except Exception as exc:  # timeout, DNS failure, refused connection ...
        return {"url": url, "status": None, "error": f"{type(exc).__name__}: {exc}"}


def run_live(report):
    urls = [e["url"] for e in report["entries"] if e.get("url")]
    with ThreadPoolExecutor(max_workers=LIVE_MAX_WORKERS) as pool:
        results = list(pool.map(check_url, urls))
    for r in results:
        # Websites can block bots, so a live failure is a warning, not a failed assertion.
        if r["error"] or (r["status"] and r["status"] >= 400):
            report["warnings"].append(f"LIVE: {r['url']} -> {r['status'] or r['error']}")
    report["live"] = results


# --------------------------------------------------------------------------- self-test

def versions():
    return {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "tools": "standard library only (argparse, re, json, urllib, http.server)",
        "git": (subprocess.run(["git", "--version"], capture_output=True, text=True).stdout.strip()
                if shutil.which("git") else None),
    }


def self_test():
    failures = []
    actual = {}

    def expect(label, condition, detail=""):
        if not condition:
            failures.append(f"{label} {detail}".strip())

    expected = json.loads((FIXTURE_DIR / "expected.json").read_text(encoding="utf-8"))

    # 1. Offline fixtures: success + failure cases
    for fixture, exp in expected.items():
        selected = [tuple(x) for x in exp["selected"]] if "selected" in exp else None
        report = parse_readme(FIXTURE_DIR / fixture, selected)
        got_problems = sorted({p for e in report["entries"] for p in e["problems"]})
        got_lines = {e["expected_name"]: e.get("line") for e in report["entries"]}
        actual[fixture] = {"problems": got_problems, "lines": got_lines}
        expect(f"[{fixture}] problems", got_problems == sorted(exp["problems"]),
               f"expected {sorted(exp['problems'])}, got {got_problems}")
        if "lines" in exp:
            expect(f"[{fixture}] line numbers", got_lines == exp["lines"],
                   f"expected {exp['lines']}, got {got_lines}")
        by_name = {e["expected_name"]: e for e in report["entries"]}
        for name, want in exp.get("fields", {}).items():       # e.g. the URL must keep its #fragment
            for key, value in want.items():
                expect(f"[{fixture}] {name}.{key}", by_name[name].get(key) == value,
                       f"expected {value!r}, got {by_name[name].get(key)!r}")
        for bad_line in exp.get("not_lines", []):               # rows inside ``` blocks must not be reported
            expect(f"[{fixture}] fenced line {bad_line} not reported",
                   all(e.get("line") != bad_line for e in report["entries"]))
        # exit code of the real command line must match
        cmd = [sys.executable, str(SCRIPT), "--readme", str(FIXTURE_DIR / fixture)]
        for name, url in (selected or []):
            cmd += ["--entry", f"{name}={url}"]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        expect(f"[{fixture}] exit code", proc.returncode == (1 if exp["problems"] else 0),
               f"got {proc.returncode}")
        actual[fixture]["exit_code"] = proc.returncode

    # 2. Real README: values must match an independent line search
    if DEFAULT_README.exists():
        readme_lines = DEFAULT_README.read_text(encoding="utf-8").splitlines()
        report = parse_readme(DEFAULT_README)
        actual["README.md"] = {"entries": report["entries"], "warnings": report["warnings"]}
        for e in report["entries"]:
            independent = [i + 1 for i, l in enumerate(readme_lines) if f"]({e['url']})" in l]
            expect(f"[README {e['expected_name']}] line", [e.get("line")] == independent,
                   f"parser={e.get('line')} independent={independent}")
            expect(f"[README {e['expected_name']}] problems", e["problems"] == [], str(e["problems"]))
            expect(f"[README {e['expected_name']}] name", e.get("name") == e["expected_name"])

    # 3. Live-check function, tested offline against a local server (timeout + errors)
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if self.path == "/ok" else 404)
            self.end_headers()

        def log_message(self, *args):
            pass

    with socketserver.TCPServer(("127.0.0.1", 0), Handler) as server:
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        ok = check_url(f"http://127.0.0.1:{port}/ok", timeout=3)
        missing = check_url(f"http://127.0.0.1:{port}/nope", timeout=3)
        server.shutdown()
    refused = check_url(f"http://127.0.0.1:{port}/ok", timeout=3)  # server now closed
    actual["live_function"] = {"ok": ok["status"], "missing": missing["status"],
                               "refused_error": bool(refused["error"])}
    expect("[live] 200 handled", ok["status"] == 200)
    expect("[live] 404 handled", missing["status"] == 404)
    expect("[live] refused connection handled", bool(refused["error"]))

    # 4. Save evidence in work/R02-T001/
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    inputs = WORK_DIR / "inputs"
    inputs.mkdir(exist_ok=True)
    for f in FIXTURE_DIR.glob("*"):
        shutil.copy(f, inputs / f.name)
    if DEFAULT_README.exists():
        excerpt = DEFAULT_README.read_text(encoding="utf-8").splitlines()
        s, e = find_section(excerpt, CATEGORY)
        (inputs / "README_cryptocurrency_excerpt.txt").write_text(
            "\n".join(f"{i + 1}: {excerpt[i]}" for i in range(s, min(s + 12, e))) + "\n", encoding="utf-8")
    (WORK_DIR / "expected.json").write_text(json.dumps(expected, indent=2), encoding="utf-8")
    (WORK_DIR / "actual.json").write_text(json.dumps(actual, indent=2), encoding="utf-8")
    (WORK_DIR / "versions.json").write_text(json.dumps(versions(), indent=2), encoding="utf-8")
    (WORK_DIR / "result.txt").write_text(
        ("FAILED\n" + "\n".join(failures) if failures else "PASSED: all assertions held") + "\n",
        encoding="utf-8")

    if failures:
        print("SELF-TEST FAILED:")
        for f in failures:
            print("  -", f)
        return 1
    print(f"SELF-TEST PASSED ({len(expected)} fixtures + real README + live function). Evidence in {WORK_DIR}")
    return 0


# --------------------------------------------------------------------------- CLI

def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--readme", default=str(DEFAULT_README), help="README file to check")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    parser.add_argument("--entry", action="append", default=[], metavar="NAME=URL",
                        help="override the selected entries (used by the fixtures); repeatable")
    parser.add_argument("--live", action="store_true", help="also request each URL (timeout, 2 workers)")
    parser.add_argument("--self-test", action="store_true", help="run offline tests and save evidence")
    args = parser.parse_args()

    if args.self_test:
        return self_test()

    selected = [tuple(e.partition("=")[0::2]) for e in args.entry] or None
    report = parse_readme(args.readme, selected)
    if args.live:
        run_live(report)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for e in report["entries"]:
            status = "OK  " if not e["problems"] else "FAIL"
            print(f"{status} line {e.get('line', '?')}: {e.get('name', e['expected_name'])} "
                  f"| {e.get('url')} | auth={e.get('auth')} https={e.get('https')} cors={e.get('cors')}"
                  + (f"  problems={e['problems']}" if e["problems"] else ""))
        for w in report["warnings"]:
            print("WARN", w)
    return 0 if report_ok(report) else 1


if __name__ == "__main__":
    sys.exit(main())
