#!/usr/bin/env python3
"""R02-T009: check access requirements (auth, registration, payment, environment) for three
Blockchain entries and make sure no credential is ever saved.

What it does
  1. Reads the "### Blockchain" section (fenced code skipped, ORIGINAL line numbers kept) and finds the
     three selected entries by exact URL: Bitquery, Blockscout, Chainlink.
  2. Reads an EVIDENCE file (--evidence FILE.json). Each access claim must cite the official
     resource (source_url), the date it was checked, and a short quote. A claim without all three is
     reported as UNVERIFIED, never as true. An unavailable resource is labelled UNVERIFIED, not broken.
  3. If a verified auth value differs from the README's Auth column, it creates a PROPOSAL
     (MANUAL_REVIEW_REQUIRED). The script never edits README.md.
  4. Refuses to accept any saved credential: an evidence file or the README that contains a key,
     token, password or bearer value fails with CREDENTIAL_SAVED.
  5. Optional --live: makes one GET request per selected URL (no credentials, timeout, one at a
     time) and records the status. It is informational: it never changes a claim, a proposal or a link.

Usage (run from the repository root):
    python3 tools/course_checks/r02-t009.py                            # parse README.md (offline)
    python3 tools/course_checks/r02-t009.py --evidence work/R02-T009/evidence.json
    python3 tools/course_checks/r02-t009.py --live                     # record status (informational)
    python3 tools/course_checks/r02-t009.py --self-test                # offline tests, writes work/R02-T009/

Exit code: 0 = nothing found; 1 = a parsing problem, a credential, a mismatch proposal, or a failed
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
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SCRIPT = Path(__file__).resolve()
REPO_ROOT = SCRIPT.parents[2]
DEFAULT_README = REPO_ROOT / "README.md"
FIXTURE_DIR = SCRIPT.parent / "fixtures" / "r02-t009"
WORK_DIR = REPO_ROOT / "work" / "R02-T009"

CATEGORY = "Blockchain"
SELECTED = [
    ("Bitquery", "https://graphql.bitquery.io/ide"),
    ("Blockscout", "https://dev.blockscout.com/"),
    ("Chainlink", "https://chain.link/developer-resources"),
]
CLAIMS = ["auth", "registration", "payment", "environment"]
AUTH_VALUES = ["No", "OAuth", "apiKey", "X-Mashape-Key", "User-Agent"]
LINK_RE = re.compile(r"^\[(.+)\]\((http.*)\)$")
LOGIN_PATH_RE = re.compile(r"/(log-?in|sign-?in|sso|auth|register|signup)(/|$|\?)", re.IGNORECASE)
PENDING = "MANUAL_REVIEW_REQUIRED"
VERIFIED, UNVERIFIED = "VERIFIED", "UNVERIFIED"
LIVE_TIMEOUT_SECONDS = 10
USER_AGENT = "r02-t009-check/1.0"

# A credential is a key/token/password/bearer value with a real-looking secret after it.
SECRET_RE = re.compile(
    r"(?i)(api[_-]?key|apikey|access[_-]?token|token|secret|password|passwd|bearer)"
    r"[\"'\s]*[:=]?\s*[\"']?[A-Za-z0-9_\-\.]{12,}")
SECRET_VALUE_RE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9_\-\.]{12,}")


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


def find_entries(readme_path, selected=None):
    """Selected entries in the section, matched by exact URL. Returns a list of dicts."""
    selected = selected or SELECTED
    lines = Path(readme_path).read_text(encoding="utf-8").splitlines()
    start, end = find_section(lines, CATEGORY)
    if start is None:
        return [{"expected_name": n, "url": u, "problems": ["MISSING_CATEGORY"], "readme_auth": None}
                for n, u in selected]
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
            entries.append({"expected_name": name, "url": url, "problems": ["MISSING_ENTRY"], "readme_auth": None})
            continue
        r = hits[0]
        problems = ["DUPLICATE_IN_SECTION"] if len(hits) > 1 else []
        auth = r["cells"][2].strip("`") if len(r["cells"]) > 2 else None
        if len(r["cells"]) != 5 or any(r["cells"][5:]):
            problems.append("BAD_COLUMNS")
        if auth not in AUTH_VALUES:
            problems.append("BAD_VALUE:auth")
        entries.append({"expected_name": name, "name": r["name"], "url": url, "line": r["line"],
                        "problems": problems, "readme_auth": auth,
                        "readme_description": r["cells"][1] if len(r["cells"]) > 1 else None})
    return entries


# --------------------------------------------------------------------------- credentials

def find_credentials(text):
    """Return the lines of text that look like a saved credential (the secret value is not echoed)."""
    hits = []
    for n, line in enumerate(text.splitlines(), 1):
        if SECRET_RE.search(line) or SECRET_VALUE_RE.search(line):
            hits.append(n)
    return hits


# --------------------------------------------------------------------------- evidence

def evaluate_claims(record):
    """Return {claim: {'status', 'value', 'source_url', 'checked_on', 'quote'}} for one entry's evidence."""
    out = {}
    for claim in CLAIMS:
        value = str(record.get(claim, "") or "").strip()
        source = str(record.get("source_url", "") or "").strip()
        checked = str(record.get("checked_on", "") or "").strip()
        quote = str(record.get("quote", "") or "").strip()
        if value and source.startswith(("http://", "https://")) and checked and quote:
            out[claim] = {"status": VERIFIED, "value": value, "source_url": source, "checked_on": checked, "quote": quote}
        else:
            reason = [] if value else ["no value"]
            if not source.startswith(("http://", "https://")):
                reason.append("no source URL")
            if not checked:
                reason.append("no checked_on date")
            if not quote:
                reason.append("no quote")
            out[claim] = {"status": UNVERIFIED, "value": value or None, "source_url": source or None,
                          "checked_on": checked or None, "quote": quote or None, "reason": ", ".join(reason)}
    return out


def analyze(readme_path, evidence_text=None, evidence=None, selected=None):
    """evidence: dict keyed by URL. evidence_text: the raw file text, scanned for credentials."""
    evidence = evidence or {}
    report = {"readme": str(readme_path), "category": CATEGORY, "entries": [], "credentials": [],
              "proposals": [], "table": [], "notes": []}
    readme_text = Path(readme_path).read_text(encoding="utf-8")
    for line in find_credentials(readme_text):
        report["credentials"].append({"source": "README.md", "line": line})
    if evidence_text is not None:
        for line in find_credentials(evidence_text):
            report["credentials"].append({"source": "evidence file", "line": line})

    report["entries"] = find_entries(readme_path, selected)
    by_url = {e["url"]: e for e in report["entries"] if e.get("line")}
    for url, record in evidence.items():
        entry = by_url.get(url)
        if entry is None:
            report["notes"].append(f"EVIDENCE_UNUSED: no selected entry for {url}")
            continue
        claims = evaluate_claims(record)
        entry["claims"] = claims
        verified_auth = claims["auth"]
        if verified_auth["status"] == VERIFIED and verified_auth["value"] not in AUTH_VALUES:
            entry["problems"].append("EVIDENCE_BAD_VALUE:auth")
        elif verified_auth["status"] == VERIFIED and verified_auth["value"] != entry.get("readme_auth"):
            report["proposals"].append({
                "entry": entry["expected_name"], "line": entry["line"], "field": "auth",
                "current": entry.get("readme_auth"), "proposed": verified_auth["value"],
                "source_url": verified_auth["source_url"], "quote": verified_auth["quote"],
                "status": PENDING, "reviewed": False})

    for entry in report["entries"]:
        if not entry.get("line"):
            continue
        claims = entry.get("claims") or evaluate_claims({})
        for claim in CLAIMS:
            c = claims[claim]
            report["table"].append({"entry": entry["expected_name"], "claim": claim,
                                    "value": c["value"], "source_url": c["source_url"],
                                    "checked_on": c["checked_on"], "status": c["status"],
                                    "reason": c.get("reason")})
    return report


def findings(report):
    return (sum(1 for e in report["entries"] if e["problems"]) + len(report["credentials"])
            + len(report["proposals"]))


# --------------------------------------------------------------------------- live (informational)

class _NoAuthRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_OPENER = urllib.request.build_opener(_NoAuthRedirect)


def fetch_status(url, timeout=LIVE_TIMEOUT_SECONDS):
    """One GET with no credentials and no automatic redirect. Never raises."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT}, method="GET")
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            return {"status": resp.status, "location": resp.headers.get("Location"), "error": None}
    except urllib.error.HTTPError as exc:
        return {"status": exc.code, "location": exc.headers.get("Location"), "error": None}
    except Exception as exc:
        return {"status": None, "location": None, "error": f"{type(exc).__name__}: {exc}"}


def classify_live(url, result):
    """Describe what the live request shows. It never decides an access claim by itself."""
    status, location, error = result.get("status"), result.get("location"), result.get("error")
    observed = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if error:
        return {"url": url, "observed_at_utc": observed, "label": "UNVERIFIED",
                "detail": f"request failed: {error}"}
    if status in (301, 302, 303, 307, 308) and location and LOGIN_PATH_RE.search(location):
        return {"url": url, "observed_at_utc": observed, "label": "LOGIN_REDIRECT",
                "detail": f"HTTP {status} to a sign-in page: {location}"}
    if status and 200 <= status < 300:
        return {"url": url, "observed_at_utc": observed, "label": "RESPONDS",
                "detail": f"HTTP {status} without credentials"}
    if status in (401, 403):
        return {"url": url, "observed_at_utc": observed, "label": "REFUSES_ANONYMOUS",
                "detail": f"HTTP {status}: an account, key or permission may be needed"}
    return {"url": url, "observed_at_utc": observed, "label": "UNVERIFIED",
            "detail": f"HTTP {status}: not conclusive"}


def run_live(report, fetch=fetch_status):
    out = []
    for e in report["entries"]:
        if e.get("url") and e.get("line"):
            out.append(classify_live(e["url"], fetch(e["url"], LIVE_TIMEOUT_SECONDS)) | {"line": e["line"]})
    report["live"] = out
    return out


# --------------------------------------------------------------------------- self-test

class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == "/open":
            status, loc = 200, None
        elif self.path == "/needs-account":
            status, loc = 401, None
        elif self.path == "/gated":
            status, loc = 302, "/account/login?next=/gated"
        elif self.path == "/slow":
            time.sleep(2)
            status, loc = 200, None
        else:
            status, loc = 404, None
        try:
            self.send_response(status)
            if loc:
                self.send_header("Location", loc)
            self.send_header("Content-Length", "0")
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError):
            pass


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def versions():
    git = subprocess.run(["git", "--version"], capture_output=True, text=True).stdout.strip() if shutil.which("git") else None
    return {"python": platform.python_version(), "platform": platform.platform(),
            "tools": "standard library only (argparse, re, json, urllib, http.server, hashlib, datetime)", "git": git,
            "limits": {"live_timeout_seconds": LIVE_TIMEOUT_SECONDS, "concurrency": 1, "live_entries": len(SELECTED)}}


def summarize(report):
    return {
        "problems": sorted(f"{e['expected_name']}:{p}" for e in report["entries"] for p in e["problems"]),
        "credentials": sorted(c["source"] for c in report["credentials"]),
        "proposals": [[p["entry"], p["field"], p["current"], p["proposed"]] for p in report["proposals"]],
        "table": sorted([t["entry"], t["claim"], t["status"]] for t in report["table"]),
        "lines": {e["expected_name"]: e.get("line") for e in report["entries"]},
    }


def self_test():
    failures, actual = [], {}

    def expect(label, condition, detail=""):
        if not condition:
            failures.append(f"{label} {detail}".strip())

    cases = json.loads((FIXTURE_DIR / "expected.json").read_text(encoding="utf-8"))
    protected = sorted({FIXTURE_DIR / c["readme"] for c in cases.values()} | {FIXTURE_DIR / c["evidence"] for c in cases.values() if c.get("evidence")})
    protected += [DEFAULT_README] if DEFAULT_README.exists() else []
    hashes_before = {str(p): sha256(p) for p in protected}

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
        # 1. Fixtures: parsing, claims, proposals, credential refusal
        for name, exp in cases.items():
            evidence_path = FIXTURE_DIR / exp["evidence"] if exp.get("evidence") else None
            evidence_text = evidence_path.read_text(encoding="utf-8") if evidence_path else None
            evidence = json.loads(evidence_text) if evidence_text else None
            report = analyze(FIXTURE_DIR / exp["readme"], evidence_text, evidence)
            got = summarize(report)
            actual[name] = got
            for key_name in ("problems", "credentials", "proposals"):
                want = exp.get(key_name, [])
                if key_name != "proposals":
                    want = sorted(want)
                expect(f"[{name}] {key_name}", got[key_name] == want, f"expected {want}, got {got[key_name]}")
            if "table" in exp:
                for entry, claim, status in exp["table"]:
                    expect(f"[{name}] {entry}/{claim} is {status}", [entry, claim, status] in got["table"],
                           f"table has {[t for t in got['table'] if t[0] == entry and t[1] == claim]}")
            if "lines" in exp:
                expect(f"[{name}] line numbers", got["lines"] == exp["lines"], f"expected {exp['lines']}, got {got['lines']}")
            for p in report["proposals"]:
                expect(f"[{name}] proposal for {p['entry']} cites a source and awaits review",
                       bool(p["source_url"]) and p["status"] == PENDING and p["reviewed"] is False)
            proc = subprocess.run([sys.executable, str(SCRIPT), "--readme", str(FIXTURE_DIR / exp["readme"])]
                                  + (["--evidence", str(evidence_path)] if evidence_path else []),
                                  capture_output=True, text=True)
            want_exit = 1 if exp.get("exit", 0) else 0
            actual[name]["exit_code"] = proc.returncode
            expect(f"[{name}] exit code", proc.returncode == want_exit, f"expected {want_exit}, got {proc.returncode}")
            if exp.get("credentials"):
                expect(f"[{name}] the credential value is not printed",
                       "abcdef" not in proc.stdout and "abcdef" not in proc.stderr)
    finally:
        for n, f in saved.items():
            setattr(socket, n, f)
    expect("[offline] no network attempt during fixtures", attempts == [], str(attempts))

    # 2. Live classification (scripted): no result may change a claim or a proposal
    base = analyze(FIXTURE_DIR / "success_all_verified.md",
                   (FIXTURE_DIR / "evidence_all_verified.json").read_text(encoding="utf-8"),
                   json.loads((FIXTURE_DIR / "evidence_all_verified.json").read_text(encoding="utf-8")))
    scripted = {
        "responds": lambda u, t: {"status": 200, "location": None, "error": None},
        "refuses": lambda u, t: {"status": 401, "location": None, "error": None},
        "login_redirect": lambda u, t: {"status": 302, "location": "/account/login?next=/x", "error": None},
        "timeout": lambda u, t: {"status": None, "location": None, "error": "TimeoutError: timed out"},
        "not_found": lambda u, t: {"status": 404, "location": None, "error": None},
    }
    for label, fetch in scripted.items():
        rep = analyze(FIXTURE_DIR / "success_all_verified.md",
                      (FIXTURE_DIR / "evidence_all_verified.json").read_text(encoding="utf-8"),
                      json.loads((FIXTURE_DIR / "evidence_all_verified.json").read_text(encoding="utf-8")))
        run_live(rep, fetch)
        expect(f"[live {label}] claims and proposals unchanged",
               rep["table"] == base["table"] and rep["proposals"] == base["proposals"] and rep["entries"] == base["entries"])
        expect(f"[live {label}] three results recorded, no credential sent",
               len(rep["live"]) == 3 and all(r["label"] in ("RESPONDS", "REFUSES_ANONYMOUS", "LOGIN_REDIRECT", "UNVERIFIED") for r in rep["live"]))
        actual[f"live:{label}"] = [r["label"] for r in rep["live"]]
    expect("[live] a 401 is labelled REFUSES_ANONYMOUS, not as broken",
           classify_live("https://x.test/", {"status": 401})["label"] == "REFUSES_ANONYMOUS")
    expect("[live] a 404 is labelled UNVERIFIED, not removed",
           classify_live("https://x.test/", {"status": 404})["label"] == "UNVERIFIED")

    # 3. The real request function against a local server (no external network)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    root = f"http://127.0.0.1:{server.server_address[1]}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    for path, want in {"/open": "RESPONDS", "/needs-account": "REFUSES_ANONYMOUS",
                       "/gated": "LOGIN_REDIRECT", "/missing": "UNVERIFIED"}.items():
        r = classify_live(root + path, fetch_status(root + path, 3))
        actual[f"local:{path}"] = r["label"]
        expect(f"[local {path}] label", r["label"] == want, f"expected {want}, got {r['label']} ({r['detail']})")
    r = classify_live(root + "/slow", fetch_status(root + "/slow", 0.5))
    expect("[local /slow] timeout is UNVERIFIED", r["label"] == "UNVERIFIED", str(r))
    server.shutdown()

    # 4. Real README: parser agrees with an independent search, and no credential is in it
    if DEFAULT_README.exists():
        lines = DEFAULT_README.read_text(encoding="utf-8").splitlines()
        s, e = find_section(lines, CATEGORY)
        entries = find_entries(DEFAULT_README)
        actual["README.md"] = {e_["expected_name"]: e_.get("line") for e_ in entries}
        for entry in entries:
            independent = [i + 1 for i in range(s + 1, e) if f"]({entry['url']})" in lines[i] and lines[i].startswith("|")]
            expect(f"[README {entry['expected_name']}] line", [entry.get("line")] == independent,
                   f"parser={entry.get('line')} independent={independent}")
            expect(f"[README {entry['expected_name']}] problems", entry["problems"] == [], str(entry["problems"]))
        expect("[README] no saved credential in README.md", find_credentials(DEFAULT_README.read_text(encoding="utf-8")) == [])

    # 5. Nothing in README.md or the fixtures changes
    expect("README.md and fixtures unchanged after all checks",
           hashes_before == {str(p): sha256(p) for p in protected})

    # 6. Save evidence (never a credential) in work/R02-T009/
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
    print(f"SELF-TEST PASSED ({len(cases)} fixture cases, 5 scripted live cases, 4 local-server cases, real README; "
          f"network blocked for fixtures; README untouched). Evidence in {WORK_DIR}")
    return 0


# --------------------------------------------------------------------------- CLI

def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--readme", default=str(DEFAULT_README), help="README file to check")
    parser.add_argument("--evidence", help="JSON file with the evidence records, keyed by URL")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    parser.add_argument("--live", action="store_true", help="record status without credentials (informational)")
    parser.add_argument("--self-test", action="store_true", help="run offline tests and save evidence")
    args = parser.parse_args()

    if args.self_test:
        return self_test()

    evidence_text = Path(args.evidence).read_text(encoding="utf-8") if args.evidence else None
    evidence = json.loads(evidence_text) if evidence_text else None
    report = analyze(args.readme, evidence_text, evidence)
    if args.live:
        run_live(report)

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for e in report["entries"]:
            status = "OK  " if not e["problems"] else "FAIL"
            print(f"{status} line {e.get('line', '?')}: {e.get('name', e['expected_name'])} "
                  f"| README Auth: {e.get('readme_auth')}" + (f"  problems={e['problems']}" if e["problems"] else ""))
        if report["table"]:
            print("\nAccess claims")
            print("| Entry | Claim | Value | Source | Checked on | Status |")
            print("|---|---|---|---|---|---|")
            for t in report["table"]:
                print(f"| {t['entry']} | {t['claim']} | {t['value'] or '-'} | {t['source_url'] or '-'} | "
                      f"{t['checked_on'] or '-'} | {t['status']} |")
        for c in report["credentials"]:
            print(f"FAIL CREDENTIAL_SAVED in {c['source']} at line {c['line']} (value not printed)")
        for p in report["proposals"]:
            print(f"PROPOSAL {p['status']}: {p['entry']} auth {p['current']!r} -> {p['proposed']!r} "
                  f"(source: {p['source_url']})")
        for n in report["notes"]:
            print("NOTE", n)
        for r in report.get("live", []):
            print(f"LIVE line {r['line']}: {r['label']} ({r['detail']}) observed {r['observed_at_utc']}  -> no action")
    return 1 if findings(report) else 0


if __name__ == "__main__":
    sys.exit(main())
