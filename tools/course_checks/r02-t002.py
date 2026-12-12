#!/usr/bin/env python3
"""R02-T002: verify redirects for selected Finance entries in README.md.

Step 1: read the three selected entries from the "### Finance" section only
        (keeping their ORIGINAL README line numbers, 1-based).
Step 2: resolve each URL's redirect chain with a bounded request budget and
        classify the result:

    OK                  200 with no redirect
    MOVED               redirect(s) ending in a working page (permanent=True for 301/308 only)
    LOOP                the chain visits the same URL twice
    TOO_MANY_REDIRECTS  more than MAX_HOPS redirects
    TRANSIENT           timeout / network error / 408 / 429 / 5xx (may work if retried)
    LOGIN_WALL          401, or a redirect to a login/sign-in page
    BLOCKED             403 (often a bot block, not a real login wall)
    BROKEN              404/410/other client error, or a redirect with no Location
    BUDGET_EXHAUSTED    the global request budget ran out before an answer

Usage (run from the repository root):
    python3 tools/course_checks/r02-t002.py             # parse README only (offline)
    python3 tools/course_checks/r02-t002.py --live      # also follow the real URLs
    python3 tools/course_checks/r02-t002.py --json
    python3 tools/course_checks/r02-t002.py --self-test # offline tests + evidence files

Exit code 0 = all assertions passed, 1 = a problem / failed assertion.
Standard library only, so there is nothing to install.
"""

import argparse
import json
from datetime import datetime, timezone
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
from urllib.parse import urljoin, urlparse

SCRIPT = Path(__file__).resolve()
REPO_ROOT = SCRIPT.parents[2]
DEFAULT_README = REPO_ROOT / "README.md"
FIXTURE_DIR = SCRIPT.parent / "fixtures" / "r02-t002"
WORK_DIR = REPO_ROOT / "work" / "R02-T002"

CATEGORY = "Finance"
SELECTED = [
    ("Marketstack", "https://marketstack.com/?utm_source=Github&utm_medium=Referral&utm_campaign=Public-apis-repo-Best-sellers"),
    ("Aletheia", "https://aletheiaapi.com/"),
    ("Alpaca", "https://docs.alpaca.markets/us/docs/about-market-data-api"),
]

# ---- request limits (task requirement: bounded budget, timeout, low concurrency, small fixed list)
MAX_HOPS = 5                                   # redirects followed per URL
TOTAL_BUDGET = len(SELECTED) * (MAX_HOPS + 1)  # hard cap on requests per run (18)
TIMEOUT_SECONDS = 10
CONCURRENCY = 1                                # requests are made one at a time

REDIRECT_CODES = (301, 302, 303, 307, 308)
PERMANENT_CODES = (301, 308)
LOGIN_PATH_RE = re.compile(r"/(log-?in|sign-?in|sso|auth|authenticate)(/|$|\?)", re.IGNORECASE)
LINK_RE = re.compile(r"^\[(.+)\]\((http.*)\)$")
FAILING_OUTCOMES = {"LOOP", "TOO_MANY_REDIRECTS", "BROKEN", "LOGIN_WALL"}
USER_AGENT = "r02-t002-check/1.0"


# --------------------------------------------------------------------------- README parsing

def find_section(lines, category):
    """Return (start, end) indexes of the `### category` section (end exclusive)."""
    start = None
    for i, line in enumerate(lines):
        if line.startswith("### "):
            if start is not None:
                return start, i
            if line[4:].strip() == category:
                start = i
    return (start, len(lines)) if start is not None else (None, None)


def split_row(line):
    """Split a table row. Removes ONE leading and ONE trailing pipe so a trailing
    empty column (`| |`, used by the Finance rows) is kept as an empty cell."""
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


def parse_readme(readme_path):
    lines = Path(readme_path).read_text(encoding="utf-8").splitlines()
    start, end = find_section(lines, CATEGORY)
    report = {"readme": str(readme_path), "category": CATEGORY, "entries": [], "notes": []}
    if start is None:
        report["entries"] = [{"expected_name": n, "url": u, "problems": ["MISSING_CATEGORY"]} for n, u in SELECTED]
        return report

    rows = []
    for i in range(start + 1, end):
        line = lines[i]
        if line.startswith("|") and not line.startswith("|:") and not line.startswith("|--"):
            rows.append((i + 1, split_row(line)))

    for expected_name, url in SELECTED:
        hits = []
        for line_no, cells in rows:
            m = LINK_RE.match(cells[0]) if cells else None
            if m and m.group(2) == url:
                hits.append((line_no, cells))
        outside = [i + 1 for i, l in enumerate(lines)
                   if f"]({url})" in l and not (start < i < end)]
        if outside:
            report["notes"].append(
                f"{expected_name}: URL also appears on README line(s) {outside}, outside the "
                f"{CATEGORY} section; those rows are ignored (input is scoped to {CATEGORY}).")
        if not hits:
            report["entries"].append({"expected_name": expected_name, "url": url,
                                      "category": CATEGORY, "problems": ["MISSING_ENTRY"]})
            continue

        line_no, cells = hits[0]
        problems = []
        entry = {"expected_name": expected_name, "line": line_no, "category": CATEGORY}
        if len(cells) < 5 or any(cells[5:]):          # 5 columns, or a 6th that is empty
            problems.append("BAD_COLUMNS")
        else:
            m = LINK_RE.match(cells[0])
            if not m:
                problems.append("BAD_TITLE_SYNTAX")
            else:
                entry.update({"name": m.group(1), "url": m.group(2), "description": cells[1],
                              "auth": cells[2], "https": cells[3], "cors": cells[4]})
                if m.group(2).startswith("https://") != (cells[3] == "Yes"):
                    problems.append("HTTPS_COLUMN_MISMATCH")
        if len(hits) > 1:
            problems.append("DUPLICATE_IN_SECTION")
        entry["problems"] = problems
        report["entries"].append(entry)
    return report


# --------------------------------------------------------------------------- redirect resolver

class Budget:
    """Global cap on the number of requests."""
    def __init__(self, limit):
        self.limit = limit
        self.used = 0


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # never follow automatically
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def http_fetch(url, timeout):
    """One real request, redirects NOT followed. Returns (status, location, error)."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT}, method="GET")
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            return resp.status, resp.headers.get("Location"), None
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get("Location"), None
    except Exception as exc:  # timeout, DNS failure, refused connection ...
        return None, None, f"{type(exc).__name__}: {exc}"


def resolve(start_url, fetch, budget, max_hops=MAX_HOPS, timeout=TIMEOUT_SECONDS):
    """Follow redirects by hand and classify the outcome."""
    chain, seen, current = [], {start_url}, start_url
    permanent = True

    def result(outcome, detail, final=None):
        return {"start": start_url, "outcome": outcome, "final_url": final if final is not None else current,
                "hops": max(len(chain) - 1, 0), "permanent": permanent and len(chain) > 1,
                "requests": len(chain), "detail": detail, "chain": chain}

    while True:
        if budget.used >= budget.limit:
            return result("BUDGET_EXHAUSTED", f"request budget of {budget.limit} used up")
        budget.used += 1
        status, location, error = fetch(current, timeout)
        chain.append({"url": current, "status": status, "error": error})

        if error:
            return result("TRANSIENT", error)

        if status in REDIRECT_CODES:
            if not location:
                return result("BROKEN", f"{status} redirect without a Location header")
            nxt = urljoin(current, location)
            if LOGIN_PATH_RE.search(urlparse(nxt).path):
                return result("LOGIN_WALL", f"redirected to a login page ({status})", final=nxt)
            if nxt in seen:
                return result("LOOP", f"{current} redirects back to {nxt}", final=nxt)
            if len(chain) - 1 >= max_hops:
                return result("TOO_MANY_REDIRECTS", f"more than {max_hops} redirects")
            if status not in PERMANENT_CODES:
                permanent = False
            seen.add(nxt)
            current = nxt
            continue

        if status is not None and 200 <= status < 300:
            if current == start_url:
                return result("OK", f"HTTP {status}")
            return result("MOVED", f"{len(chain) - 1} redirect(s), final HTTP {status}")
        if status == 401:
            return result("LOGIN_WALL", "HTTP 401")
        if status == 403:
            return result("BLOCKED", "HTTP 403 (login wall or bot block)")
        if status in (408, 429) or (status is not None and status >= 500):
            return result("TRANSIENT", f"HTTP {status}")
        return result("BROKEN", f"HTTP {status}")


def utc_now():
    """Observation time as a UTC timestamp, e.g. 2026-12-12T13:10:00Z."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def run_live(report, fetch=http_fetch):
    budget = Budget(TOTAL_BUDGET)
    observed = utc_now()
    out = []
    for e in report["entries"]:
        if e.get("url") and not e["problems"]:
            result = resolve(e["url"], fetch, budget)
            result["line"] = e.get("line")
            result["name"] = e.get("name", e["expected_name"])
            result["observed_at_utc"] = observed
            result["final_official_url"] = result["final_url"]   # the page the link ends on
            out.append(result)
    report["observed_at_utc"] = observed
    report["live"] = out
    report["budget"] = {"limit": budget.limit, "used": budget.used}
    return out


def report_ok(report, live_failures_count=0):
    return all(not e["problems"] for e in report["entries"]) and live_failures_count == 0


# --------------------------------------------------------------------------- self-test

def fake_fetch_from(responses):
    """Build a fetch() that serves scripted responses: url -> [status, location] or ["ERROR", text]."""
    def fetch(url, timeout):
        r = responses.get(url)
        if r is None:
            return 404, None, None
        if r[0] == "ERROR":
            return None, None, r[1]
        return r[0], r[1], None
    return fetch


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        p = self.path
        routes = {
            "/ok": (200, None), "/moved": (301, "/ok"), "/temp": (302, "/ok"),
            "/rel": (301, "ok"), "/loop1": (302, "/loop2"), "/loop2": (302, "/loop1"),
            "/flaky": (503, None), "/rate": (429, None), "/wall": (302, "/account/login?next=/"),
            "/unauth": (401, None), "/blocked": (403, None), "/gone": (404, None),
            "/nolocation": (302, None),
        }
        if p.startswith("/chain/"):
            n = int(p.rsplit("/", 1)[1])
            status, loc = (302, f"/chain/{n + 1}") if n < 10 else (200, None)
        elif p == "/slow":
            time.sleep(2)
            status, loc = 200, None
        else:
            status, loc = routes.get(p, (404, None))
        try:
            self.send_response(status)
            if loc:
                self.send_header("Location", loc)
            self.send_header("Content-Length", "0")
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError):
            pass


# (path, timeout, expected fields)  -- {base} is replaced with the local server address
LOCAL_CASES = [
    ("/ok", 3, {"outcome": "OK", "hops": 0}),
    ("/moved", 3, {"outcome": "MOVED", "final_url": "{base}/ok", "hops": 1, "permanent": True}),
    ("/temp", 3, {"outcome": "MOVED", "final_url": "{base}/ok", "hops": 1, "permanent": False}),
    ("/rel", 3, {"outcome": "MOVED", "final_url": "{base}/ok", "hops": 1}),
    ("/loop1", 3, {"outcome": "LOOP"}),
    ("/chain/0", 3, {"outcome": "TOO_MANY_REDIRECTS", "hops": MAX_HOPS}),
    ("/flaky", 3, {"outcome": "TRANSIENT"}),
    ("/rate", 3, {"outcome": "TRANSIENT"}),
    ("/slow", 0.5, {"outcome": "TRANSIENT"}),
    ("/wall", 3, {"outcome": "LOGIN_WALL"}),
    ("/unauth", 3, {"outcome": "LOGIN_WALL"}),
    ("/blocked", 3, {"outcome": "BLOCKED"}),
    ("/gone", 3, {"outcome": "BROKEN"}),
    ("/nolocation", 3, {"outcome": "BROKEN"}),
]


def versions():
    git = subprocess.run(["git", "--version"], capture_output=True, text=True).stdout.strip() if shutil.which("git") else None
    return {"python": platform.python_version(), "platform": platform.platform(),
            "tools": "standard library only (argparse, re, json, urllib, http.server)", "git": git,
            "limits": {"max_hops": MAX_HOPS, "total_budget": TOTAL_BUDGET,
                       "timeout_seconds": TIMEOUT_SECONDS, "concurrency": CONCURRENCY}}


def self_test():
    failures, actual = [], {}

    def expect(label, condition, detail=""):
        if not condition:
            failures.append(f"{label} {detail}".strip())

    readme_expected = json.loads((FIXTURE_DIR / "readme_expected.json").read_text(encoding="utf-8"))
    scenarios = json.loads((FIXTURE_DIR / "scenarios.json").read_text(encoding="utf-8"))

    # 1. README fixtures (parsing, scope, exit code)
    for fixture, exp in readme_expected.items():
        rep = parse_readme(FIXTURE_DIR / fixture)
        problems = sorted({p for e in rep["entries"] for p in e["problems"]})
        lines = {e["expected_name"]: e.get("line") for e in rep["entries"]}
        actual[fixture] = {"problems": problems, "lines": lines, "notes": rep["notes"]}
        expect(f"[{fixture}] problems", problems == sorted(exp["problems"]), f"expected {exp['problems']}, got {problems}")
        if "lines" in exp:
            expect(f"[{fixture}] line numbers", lines == exp["lines"], f"expected {exp['lines']}, got {lines}")
        if exp.get("note_count") is not None:
            expect(f"[{fixture}] out-of-scope notes", len(rep["notes"]) == exp["note_count"], str(rep["notes"]))
        proc = subprocess.run([sys.executable, str(SCRIPT), "--readme", str(FIXTURE_DIR / fixture)],
                              capture_output=True, text=True)
        actual[fixture]["exit_code"] = proc.returncode
        expect(f"[{fixture}] exit code", proc.returncode == (1 if exp["problems"] else 0), f"got {proc.returncode}")

    # 2. Redirect classification on scripted (fake network) scenarios
    for name, sc in scenarios.items():
        budget = Budget(sc.get("budget", 50))
        res = resolve(sc["start"], fake_fetch_from(sc["responses"]), budget, max_hops=MAX_HOPS)
        actual[f"scenario:{name}"] = {k: res[k] for k in ("outcome", "final_url", "hops", "permanent", "requests")}
        for key, want in sc["expect"].items():
            expect(f"[scenario {name}] {key}", res[key] == want, f"expected {want!r}, got {res[key]!r}")

    # 2b. Live report carries a UTC observation date and the final official URL on every result
    live_rep = parse_readme(FIXTURE_DIR / "finance_success.md")
    run_live(live_rep, fake_fetch_from({}))
    stamp_ok = re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", live_rep["observed_at_utc"]) is not None
    expect("[live report] observed_at_utc is a UTC timestamp", stamp_ok, str(live_rep.get("observed_at_utc")))
    expect("[live report] every result has observed_at_utc and final_official_url",
           all(r.get("observed_at_utc") == live_rep["observed_at_utc"] and "final_official_url" in r for r in live_rep["live"]))
    actual["live_report_fields"] = sorted(live_rep["live"][0].keys()) if live_rep["live"] else []

    # 3. The real HTTP fetcher against a local server (timeout, no auto-redirect, relative Location)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    base = f"http://127.0.0.1:{server.server_address[1]}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    budget = Budget(1000)
    for path, timeout, want in LOCAL_CASES:
        res = resolve(base + path, http_fetch, budget, max_hops=MAX_HOPS, timeout=timeout)
        actual[f"local:{path}"] = {k: res[k] for k in ("outcome", "final_url", "hops", "permanent", "requests")}
        for key, value in want.items():
            value = value.replace("{base}", base) if isinstance(value, str) else value
            expect(f"[local {path}] {key}", res[key] == value, f"expected {value!r}, got {res[key]!r}")
    # request budget must stop a long chain early
    small = Budget(2)
    res = resolve(base + "/chain/0", http_fetch, small, max_hops=MAX_HOPS, timeout=3)
    actual["local:budget"] = {"outcome": res["outcome"], "used": small.used}
    expect("[local budget] outcome", res["outcome"] == "BUDGET_EXHAUSTED", res["outcome"])
    expect("[local budget] requests capped", small.used == 2, str(small.used))
    server.shutdown()

    # 4. Real README: values must match an independent search limited to the Finance section
    if DEFAULT_README.exists():
        lines = DEFAULT_README.read_text(encoding="utf-8").splitlines()
        s, e = find_section(lines, CATEGORY)
        rep = parse_readme(DEFAULT_README)
        actual["README.md"] = {"entries": rep["entries"], "notes": rep["notes"]}
        for entry in rep["entries"]:
            independent = [i + 1 for i in range(s + 1, e) if f"]({entry['url']})" in lines[i]]
            expect(f"[README {entry['expected_name']}] line", [entry.get("line")] == independent,
                   f"parser={entry.get('line')} independent={independent}")
            expect(f"[README {entry['expected_name']}] problems", entry["problems"] == [], str(entry["problems"]))
            expect(f"[README {entry['expected_name']}] name", entry.get("name") == entry["expected_name"])

    # 5. Save evidence in work/R02-T002/
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    inputs = WORK_DIR / "inputs"
    inputs.mkdir(exist_ok=True)
    for f in FIXTURE_DIR.glob("*"):
        shutil.copy(f, inputs / f.name)
    if DEFAULT_README.exists():
        s, e = find_section(lines, CATEGORY)
        (inputs / "README_finance_excerpt.txt").write_text(
            "\n".join(f"{i + 1}: {lines[i][:160]}" for i in range(s, min(s + 12, e))) + "\n", encoding="utf-8")
    expected_all = {"readme_fixtures": readme_expected, "scenarios": {k: v["expect"] for k, v in scenarios.items()},
                    "local_server": {p: w for p, _, w in LOCAL_CASES}}
    (WORK_DIR / "expected.json").write_text(json.dumps(expected_all, indent=2), encoding="utf-8")
    (WORK_DIR / "actual.json").write_text(json.dumps(actual, indent=2), encoding="utf-8")
    (WORK_DIR / "versions.json").write_text(json.dumps(versions(), indent=2), encoding="utf-8")
    (WORK_DIR / "result.txt").write_text(
        ("FAILED\n" + "\n".join(failures) if failures else "PASSED: all assertions held") + "\n", encoding="utf-8")

    if failures:
        print("SELF-TEST FAILED:")
        for f in failures:
            print("  -", f)
        return 1
    print(f"SELF-TEST PASSED ({len(readme_expected)} README fixtures, {len(scenarios)} scripted scenarios, "
          f"{len(LOCAL_CASES) + 1} local-server cases, real README). Evidence in {WORK_DIR}")
    return 0


# --------------------------------------------------------------------------- CLI

def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--readme", default=str(DEFAULT_README), help="README file to check")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    parser.add_argument("--live", action="store_true", help="follow the real URLs (needs internet)")
    parser.add_argument("--save", metavar="FILE", help="with --live, also write the full report (JSON) to FILE")
    parser.add_argument("--self-test", action="store_true", help="run offline tests and save evidence")
    args = parser.parse_args()

    if args.self_test:
        return self_test()

    report = parse_readme(args.readme)
    live_failures = 0
    if args.live:
        run_live(report)
        live_failures = sum(1 for r in report["live"] if r["outcome"] in FAILING_OUTCOMES)

    if args.save:
        if not args.live:
            parser.error("--save needs --live")
        Path(args.save).parent.mkdir(parents=True, exist_ok=True)
        Path(args.save).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for e in report["entries"]:
            status = "OK  " if not e["problems"] else "FAIL"
            print(f"{status} line {e.get('line', '?')}: {e.get('name', e['expected_name'])} | {e.get('url')}"
                  + (f"  problems={e['problems']}" if e["problems"] else ""))
        for n in report["notes"]:
            print("NOTE", n)
        for r in report.get("live", []):
            final = f" -> {r['final_official_url']}" if r["final_official_url"] != r["start"] else ""
            print(f"LIVE {r['outcome']:<18} {r['start']}{final}  ({r['detail']}, {r['requests']} request(s), "
                  f"observed {r['observed_at_utc']})")
        if "budget" in report:
            print(f"LIVE budget used: {report['budget']['used']}/{report['budget']['limit']}")
    return 0 if report_ok(report, live_failures) else 1


if __name__ == "__main__":
    sys.exit(main())
