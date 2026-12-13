#!/usr/bin/env python3
"""R02-T007: classify request failures for the Geocoding entries in README.md.

Each selected URL gets ONE label, so different problems are never mixed up:

    SUCCESS            2xx (HEAD, or GET after HEAD was refused with 405/501)
    MISSING_RESOURCE   404 or 410. A CANDIDATE for removal only after a person confirms it
    FORBIDDEN          403 (access refused; the resource may still exist)
    RATE_LIMITED       429 (too many requests; try again later)
    SERVER_ERROR       5xx (the provider has a problem)
    TIMEOUT            the request did not finish in time
    DNS_FAILURE        the host name does not resolve
    CONNECTION_ERROR   refused, reset or other network error
    UNEXPECTED_STATUS  any other status code

Rules
  - HEAD is tried first. Only when HEAD is refused (405 or 501) is GET used instead.
  - A single failed request never removes or proposes removal of anything. Only a
    MISSING_RESOURCE label becomes a CANDIDATE, and that still needs a person to confirm it.
  - The three selected entries are matched by exact URL in the "### Geocoding" section.
  - The offline suite runs with network access blocked. Live checks (--live) are optional,
    sequential, use a 10-second timeout, and only the three selected URLs.
  - README.md is never edited.

Usage (run from the repository root):
    python3 tools/course_checks/r02-t007.py               # parse README.md (offline)
    python3 tools/course_checks/r02-t007.py --live        # classify the 3 real URLs (needs internet)
    python3 tools/course_checks/r02-t007.py --json
    python3 tools/course_checks/r02-t007.py --self-test   # offline tests, writes work/R02-T007/

Exit code: 0 = all selected entries found and no removal candidate; 1 = a parsing problem, a
removal candidate, or a failed self-test assertion. A failed live request alone does not
change the exit code. Standard library only.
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
FIXTURE_DIR = SCRIPT.parent / "fixtures" / "r02-t007"
WORK_DIR = REPO_ROOT / "work" / "R02-T007"

CATEGORY = "Geocoding"
SELECTED = [
    ("17NAS", "https://17nas.com"),
    ("IPstack", "https://ipstack.com/?utm_source=Github&utm_medium=Referral&utm_campaign=Public-apis-repo-Best-sellers"),
    ("ipapi.com", "https://ipapi.com/?utm_source=Github&utm_medium=Referral&utm_campaign=Public-apis-repo-Best-sellers"),
]

SUCCESS, MISSING, FORBIDDEN = "SUCCESS", "MISSING_RESOURCE", "FORBIDDEN"
RATE, SERVER, TIMEOUT = "RATE_LIMITED", "SERVER_ERROR", "TIMEOUT"
DNS, CONN, UNEXPECTED = "DNS_FAILURE", "CONNECTION_ERROR", "UNEXPECTED_STATUS"
CANDIDATE = "CANDIDATE: manual confirmation required before any removal"
NO_ACTION = "NONE"

LINK_RE = re.compile(r"^\[(.+)\]\((http.*)\)$")
LIVE_TIMEOUT_SECONDS = 10
CONCURRENCY = 1
USER_AGENT = "r02-t007-check/1.0"


# --------------------------------------------------------------------------- README parsing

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


def find_entries(readme_path, selected=None):
    """Return (entries, notes). Matches by exact URL inside the section; fenced code skipped."""
    selected = selected or SELECTED
    lines = Path(readme_path).read_text(encoding="utf-8").splitlines()
    start, end = find_section(lines, CATEGORY)
    if start is None:
        return [{"expected_name": n, "url": u, "problems": ["MISSING_CATEGORY"]} for n, u in selected], []
    rows, in_fence = [], False
    for i in range(start + 1, end):
        line = lines[i]
        if is_fence(line):
            in_fence = not in_fence
            continue
        if in_fence or not line.startswith("|") or line.startswith("|:") or line.startswith("|--"):
            continue
        cells = split_row(line)
        m = LINK_RE.match(cells[0]) if cells else None
        if m:
            rows.append({"line": i + 1, "name": m.group(1), "url": m.group(2), "cells": cells})
    entries = []
    for name, url in selected:
        hits = [r for r in rows if r["url"] == url]
        if not hits:
            entries.append({"expected_name": name, "url": url, "problems": ["MISSING_ENTRY"]})
            continue
        r = hits[0]
        problems = ["DUPLICATE_IN_SECTION"] if len(hits) > 1 else []
        entries.append({"expected_name": name, "url": url, "line": r["line"], "name": r["name"], "problems": problems})
    return entries, []


# --------------------------------------------------------------------------- classification

def label_for(result):
    """One label from one request result: {'status': int|None, 'error': str|None}."""
    status, error = result.get("status"), result.get("error")
    if error:
        low = error.lower()
        if "timed out" in low or "timeout" in low:
            return TIMEOUT, error
        if "errno -2" in low or "name or service not known" in low or "nodename nor servname" in low \
                or "getaddrinfo" in low:
            return DNS, error
        return CONN, error
    if status is None:
        return CONN, "no status and no error"
    if 200 <= status < 300:
        return SUCCESS, f"HTTP {status}"
    if status in (404, 410):
        return MISSING, f"HTTP {status}"
    if status == 403:
        return FORBIDDEN, "HTTP 403"
    if status == 429:
        return RATE, "HTTP 429"
    if 500 <= status < 600:
        return SERVER, f"HTTP {status}"
    return UNEXPECTED, f"HTTP {status}"


def classify(url, fetch, timeout=LIVE_TIMEOUT_SECONDS):
    """Classify one URL. HEAD first; GET only if HEAD is refused with 405 or 501."""
    head = fetch(url, "HEAD", timeout)
    steps = [{"method": "HEAD", **head}]
    method, result = "HEAD", head
    if head.get("status") in (405, 501):
        get = fetch(url, "GET", timeout)
        steps.append({"method": "GET", **get})
        method, result = "GET", get
    label, detail = label_for(result)
    return {"url": url, "label": label, "detail": detail, "method": method, "steps": steps,
            "removal": CANDIDATE if label == MISSING else NO_ACTION}


def run_live(report, fetch):
    """Classify each selected entry once, sequentially. Records results only; changes nothing."""
    out = []
    for e in report["entries"]:
        if e.get("url") and e.get("line"):
            out.append(classify(e["url"], fetch, LIVE_TIMEOUT_SECONDS) | {"line": e["line"]})
    report["live"] = out
    return out


def real_fetch(url, method, timeout):
    """One real request with redirects followed. Never raises."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return {"status": resp.status, "error": None}
    except urllib.error.HTTPError as exc:
        return {"status": exc.code, "error": None}
    except Exception as exc:
        return {"status": None, "error": f"{type(exc).__name__}: {exc}"}


# --------------------------------------------------------------------------- self-test

class _Handler(BaseHTTPRequestHandler):
    ROUTES = {"/ok": 200, "/missing": 404, "/limited": 429, "/forbidden": 403, "/server": 500, "/slow": 200}

    def log_message(self, *args):
        pass

    def _reply(self, method):
        if self.path == "/nohead":
            status = 405 if method == "HEAD" else 200
        else:
            status = self.ROUTES.get(self.path, 404)
        if self.path == "/slow":
            time.sleep(2)
        try:
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_HEAD(self):
        self._reply("HEAD")

    def do_GET(self):
        self._reply("GET")


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def versions():
    git = subprocess.run(["git", "--version"], capture_output=True, text=True).stdout.strip() if shutil.which("git") else None
    return {"python": platform.python_version(), "platform": platform.platform(),
            "tools": "standard library only (argparse, re, json, urllib, http.server, hashlib)", "git": git,
            "limits": {"live_timeout_seconds": LIVE_TIMEOUT_SECONDS, "concurrency": CONCURRENCY,
                       "live_entries": len(SELECTED)}}


def scripted(responses):
    """A fake network: answers from a fixed table, never touches the internet."""
    def fetch(url, method, timeout):
        if method not in responses:
            return {"status": None, "error": f"not scripted: {method}"}
        return dict(responses[method])
    return fetch


def self_test():
    failures, actual = [], {}

    def expect(label, condition, detail=""):
        if not condition:
            failures.append(f"{label} {detail}".strip())

    scenarios = json.loads((FIXTURE_DIR / "scenarios.json").read_text(encoding="utf-8"))
    readme_cases = json.loads((FIXTURE_DIR / "readme_expected.json").read_text(encoding="utf-8"))
    protected = sorted({FIXTURE_DIR / f for f in ["scenarios.json", "readme_expected.json"]}
                       | {FIXTURE_DIR / c["readme"] for c in readme_cases.values()})
    protected += [DEFAULT_README] if DEFAULT_README.exists() else []
    hashes_before = {str(p): sha256(p) for p in protected}

    # Offline section: network sockets and DNS are blocked, and any attempt is recorded
    import socket
    attempts = []

    def blocked(name):
        def f(*a, **k):
            attempts.append(name)
            raise OSError(f"offline test: {name} is blocked")
        return f
    saved = {n: getattr(socket, n) for n in ("socket", "getaddrinfo", "create_connection")}
    socket.socket = blocked("socket.socket")
    socket.getaddrinfo = blocked("socket.getaddrinfo")
    socket.create_connection = blocked("socket.create_connection")
    try:
        # 1. Scripted classification scenarios (success, failure and the HEAD->GET fallback)
        for name, sc in scenarios.items():
            res = classify("https://example.test/" + name, scripted(sc["responses"]))
            actual[name] = {k: res[k] for k in ("label", "method", "removal")}
            for key, want in sc["expect"].items():
                expect(f"[{name}] {key}", res[key] == want, f"expected {want!r}, got {res[key]!r}")
            expect(f"[{name}] only MISSING_RESOURCE may be a removal candidate",
                   (res["removal"] == CANDIDATE) == (res["label"] == MISSING), str(res))
            expect(f"[{name}] the checker never proposes an automatic removal",
                   "REMOVE" not in res["removal"].upper().replace("REMOVAL", ""))

        # 2. README fixtures: exact-URL matching inside the Geocoding section
        for name, exp in readme_cases.items():
            entries, _ = find_entries(FIXTURE_DIR / exp["readme"])
            got = {e["expected_name"]: e.get("line") for e in entries}
            actual[name] = {"lines": got, "problems": {e["expected_name"]: e["problems"] for e in entries}}
            expect(f"[{name}] problems", {e["expected_name"]: e["problems"] for e in entries} == exp["problems"],
                   f"got {actual[name]['problems']}")
            if "lines" in exp:
                expect(f"[{name}] line numbers", got == exp["lines"], f"expected {exp['lines']}, got {got}")
    finally:
        for n, f in saved.items():
            setattr(socket, n, f)
    expect("[offline] no network attempt was made by the fixture and scripted cases", attempts == [], str(attempts))

    # 3. Live path: any result for the three entries, including a 404, changes no entry and no problem
    base = find_entries(FIXTURE_DIR / "success_geocoding_rows.md")
    base_entries = base[0]
    for label, responses in (
            ("missing_404", {"HEAD": {"status": 404, "error": None}}),
            ("timeout", {"HEAD": {"status": None, "error": "TimeoutError: timed out"}}),
            ("dns", {"HEAD": {"status": None, "error": "URLError: <urlopen error [Errno -2] Name or service not known>"}})):
        report = {"entries": [dict(e) for e in base_entries]}
        run_live(report, scripted(responses))
        expect(f"[live {label}] entries unchanged", report["entries"] == base_entries)
        expect(f"[live {label}] three results recorded", len(report["live"]) == 3)
        expect(f"[live {label}] only a 404 can carry a removal candidate",
               all((r["removal"] == CANDIDATE) == (r["label"] == MISSING) for r in report["live"]))
        actual[f"live:{label}"] = [r["label"] for r in report["live"]]

    # 4. Real HTTP path against a local server (no external network)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    root = f"http://127.0.0.1:{server.server_address[1]}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    real_cases = {"/ok": (SUCCESS, "HEAD"), "/missing": (MISSING, "HEAD"), "/limited": (RATE, "HEAD"),
                  "/forbidden": (FORBIDDEN, "HEAD"), "/server": (SERVER, "HEAD"), "/nohead": (SUCCESS, "GET")}
    for path, (want_label, want_method) in real_cases.items():
        res = classify(root + path, real_fetch, timeout=3)
        actual[f"local:{path}"] = res["label"]
        expect(f"[local {path}] label", res["label"] == want_label, f"expected {want_label}, got {res['label']} ({res['detail']})")
        expect(f"[local {path}] method", res["method"] == want_method, f"expected {want_method}, got {res['method']}")
    res = classify(root + "/slow", real_fetch, timeout=0.5)
    actual["local:/slow"] = res["label"]
    expect("[local /slow] timeout labelled TIMEOUT", res["label"] == TIMEOUT, str(res))
    server.shutdown()

    # 5. Real README: exact-URL matches must agree with an independent search of the section
    if DEFAULT_README.exists():
        lines = DEFAULT_README.read_text(encoding="utf-8").splitlines()
        s, e = find_section(lines, CATEGORY)
        entries, _ = find_entries(DEFAULT_README)
        actual["README.md"] = {e_["expected_name"]: e_.get("line") for e_ in entries}
        for entry in entries:
            independent = [i + 1 for i in range(s + 1, e) if f"]({entry['url']})" in lines[i] and lines[i].startswith("|")]
            expect(f"[README {entry['expected_name']}] line", [entry.get("line")] == independent,
                   f"parser={entry.get('line')} independent={independent}")
            expect(f"[README {entry['expected_name']}] no problems", entry["problems"] == [], str(entry["problems"]))

    # 6. Nothing in README.md or the fixtures may change
    expect("README.md and fixtures unchanged after all checks",
           hashes_before == {str(p): sha256(p) for p in protected})

    # 7. Save evidence in work/R02-T007/
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    inputs = WORK_DIR / "inputs"
    inputs.mkdir(exist_ok=True)
    for f in FIXTURE_DIR.glob("*"):
        shutil.copy(f, inputs / f.name)
    (WORK_DIR / "expected.json").write_text(json.dumps({"scenarios": scenarios, "readme": readme_cases},
                                                       indent=2), encoding="utf-8")
    (WORK_DIR / "actual.json").write_text(json.dumps(actual, indent=2), encoding="utf-8")
    (WORK_DIR / "versions.json").write_text(json.dumps(versions(), indent=2), encoding="utf-8")
    (WORK_DIR / "result.txt").write_text(
        ("FAILED\n" + "\n".join(failures) if failures else "PASSED: all assertions held") + "\n", encoding="utf-8")

    if failures:
        print("SELF-TEST FAILED:")
        for f in failures:
            print("  -", f)
        return 1
    print(f"SELF-TEST PASSED ({len(scenarios)} scripted scenarios, {len(readme_cases)} README fixtures, "
          f"3 live cases, 6 local-server cases; network blocked for offline tests; README untouched). "
          f"Evidence in {WORK_DIR}")
    return 0


# --------------------------------------------------------------------------- CLI

def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--readme", default=str(DEFAULT_README), help="README file to check")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    parser.add_argument("--live", action="store_true", help="classify the 3 real URLs (needs internet)")
    parser.add_argument("--self-test", action="store_true", help="run offline tests and save evidence")
    args = parser.parse_args()

    if args.self_test:
        return self_test()

    entries, notes = find_entries(args.readme)
    report = {"readme": str(args.readme), "entries": entries, "notes": notes}
    if args.live:
        run_live(report, real_fetch)

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for e in entries:
            status = "OK  " if not e["problems"] else "FAIL"
            print(f"{status} line {e.get('line', '?')}: {e.get('name', e['expected_name'])} | {e['url']}"
                  + (f"  problems={e['problems']}" if e["problems"] else ""))
        for r in report.get("live", []):
            print(f"LIVE line {r['line']}: {r['label']} via {r['method']} ({r['detail']})  -> {r['removal']}")
    removal = any(r["removal"] != NO_ACTION for r in report.get("live", []))
    parsing = any(e["problems"] for e in entries)
    return 1 if (parsing or removal) else 0


if __name__ == "__main__":
    sys.exit(main())
