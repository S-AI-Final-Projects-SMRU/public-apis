#!/usr/bin/env python3
"""R02-T010: one-command scoped maintenance report for the Events entries of README.md.

The report has three separate parts, so facts are never mixed with recommendations:
  1. BEFORE: the README rows exactly as written, with their ORIGINAL line numbers.
  2. OBSERVED FACTS: each stored field (description, Auth, HTTPS, CORS) as read from the README,
     and any problem found by the rules (missing field, value outside the CONTRIBUTING.md vocabulary).
  3. RECOMMENDATIONS: only what a person recorded in a decisions file (--decisions FILE.json). Each
     recommendation names the reviewer source it relies on. Nothing is applied to README.md.

The output is deterministic: no timestamps, sorted by the fixed entry list, so the same fixtures always
give the same report. Offline only: no network is used.

Usage (run from the repository root):
    python3 tools/course_checks/r02-t010.py                                  # report to the screen
    python3 tools/course_checks/r02-t010.py --out work/R02-T010/report.md    # report to a file
    python3 tools/course_checks/r02-t010.py --decisions work/R02-T010/decisions.json
    python3 tools/course_checks/r02-t010.py --self-test                      # offline tests, writes evidence

decisions.json format (keyed by exact URL):
    {"<url>": {"decision": "keep" | "change", "field": "auth", "to": "No",
               "reason": "...", "reviewer_source": "<official page URL>"}}

Exit code: 0 = no problem found; 1 = a parsing problem, a bad value, a decision without a source, or a
failed self-test assertion. Standard library only.
"""

import argparse
import hashlib
import json
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve()
REPO_ROOT = SCRIPT.parents[2]
DEFAULT_README = REPO_ROOT / "README.md"
FIXTURE_DIR = SCRIPT.parent / "fixtures" / "r02-t010"
WORK_DIR = REPO_ROOT / "work" / "R02-T010"

CATEGORY = "Events"
SELECTED = [
    ("Eventbrite", "https://www.eventbrite.com/platform/api/"),
    ("FindLocal", "https://findlocal.community/docs"),
    ("SeatGeek", "https://platform.seatgeek.com/"),
]
FIELDS = {"description": 1, "auth": 2, "https": 3, "cors": 4}
ALLOWED = {"auth": ["No", "OAuth", "apiKey", "X-Mashape-Key", "User-Agent"],
           "https": ["Yes", "No"], "cors": ["Yes", "No", "Unknown"]}
LINK_RE = re.compile(r"^\[(.+)\]\((http.*)\)$")
CHANGE, KEEP = "change", "keep"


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


def read_entries(readme_path, selected=None):
    selected = selected or SELECTED
    lines = Path(readme_path).read_text(encoding="utf-8").splitlines()
    start, end = find_section(lines, CATEGORY)
    if start is None:
        return [{"name": n, "url": u, "line": None, "raw": None, "problems": ["MISSING_CATEGORY"], "facts": {}}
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
            rows.append({"line": i + 1, "raw": line.strip(), "cells": cells, "url": m.group(2), "name": m.group(1)})
    out = []
    for name, url in selected:
        hits = [r for r in rows if r["url"] == url]
        if not hits:
            out.append({"name": name, "url": url, "line": None, "raw": None, "problems": ["MISSING_ENTRY"], "facts": {}})
            continue
        r = hits[0]
        problems = ["DUPLICATE_IN_SECTION"] if len(hits) > 1 else []
        if len(r["cells"]) != 5 or any(r["cells"][5:]):
            problems.append("BAD_COLUMNS")
        facts = {}
        for field, idx in FIELDS.items():
            value = r["cells"][idx] if idx < len(r["cells"]) else ""
            if field == "auth":
                value = value.strip("`")
            facts[field] = value
            if not value:
                problems.append(f"MISSING_FIELD:{field}")
            elif field in ALLOWED and value not in ALLOWED[field]:
                problems.append(f"BAD_VALUE:{field}")
        out.append({"name": r["name"], "url": url, "line": r["line"], "raw": r["raw"],
                    "problems": problems, "facts": facts})
    return out


# --------------------------------------------------------------------------- decisions

def read_decisions(decisions):
    """Return (accepted, problems). A change needs a field, a value in the vocabulary and a reviewer source."""
    accepted, problems = {}, []
    for url, d in (decisions or {}).items():
        kind = d.get("decision")
        if kind == KEEP:
            accepted[url] = d
            continue
        if kind != CHANGE:
            problems.append({"url": url, "code": "DECISION_UNKNOWN", "detail": f"decision must be keep or change, not {kind!r}"})
            continue
        field, to = d.get("field"), d.get("to")
        if not str(d.get("reviewer_source", "")).startswith(("http://", "https://")):
            problems.append({"url": url, "code": "CHANGE_WITHOUT_SOURCE", "detail": "a change needs the official page it relies on"})
            continue
        if field not in FIELDS or (field in ALLOWED and to not in ALLOWED[field]):
            problems.append({"url": url, "code": "CHANGE_BAD_VALUE", "detail": f"{field!r} -> {to!r} is not allowed"})
            continue
        accepted[url] = d
    return accepted, problems


def build_report(readme_path, decisions=None, selected=None):
    entries = read_entries(readme_path, selected)
    accepted, decision_problems = read_decisions(decisions)
    recs = []
    for e in entries:
        d = accepted.get(e["url"])
        if d and d.get("decision") == CHANGE:
            recs.append({"name": e["name"], "field": d["field"], "before": e["facts"].get(d["field"]),
                         "after": d["to"], "reason": d.get("reason", ""), "source": d["reviewer_source"]})
        elif d and d.get("decision") == KEEP:
            recs.append({"name": e["name"], "field": None, "before": None, "after": None,
                         "reason": d.get("reason", "keep"), "source": d.get("reviewer_source")})
    return {"category": CATEGORY, "readme": str(readme_path), "entries": entries,
            "decision_problems": decision_problems, "recommendations": recs}


def findings(report):
    return (sum(1 for e in report["entries"] if e["problems"]) + len(report["decision_problems"]))


def render(report):
    """Stable Markdown. Facts, then recommendations. No timestamps."""
    out = [f"# Maintenance report: {report['category']}", "",
           "## Before (README, as written)", "", "| Entry | README line | Row |", "|---|---|---|"]
    for e in report["entries"]:
        out.append(f"| {e['name']} | {e['line'] if e['line'] else 'not found'} | `{e['raw'] or '-'}` |")
    out += ["", "## Observed facts (from the README)", ""]
    for e in report["entries"]:
        if not e["line"]:
            out.append(f"- {e['name']}: not found in the {CATEGORY} section ({', '.join(e['problems'])})")
            continue
        f = e["facts"]
        out.append(f"- {e['name']} (line {e['line']}): Auth `{f['auth']}`, HTTPS `{f['https']}`, CORS `{f['cors']}`"
                   + (f"; problems: {', '.join(e['problems'])}" if e["problems"] else "; no problems"))
    out += ["", "## Recommendations (recorded decisions only, not applied to README.md)", ""]
    if not report["recommendations"]:
        out.append("- none recorded: every entry is kept as it is")
    for r in report["recommendations"]:
        if r["field"]:
            out.append(f"- {r['name']}: change {r['field']} from `{r['before']}` to `{r['after']}`. "
                       f"Reason: {r['reason'] or '-'}. Source: {r['source']}")
        else:
            out.append(f"- {r['name']}: keep. Reason: {r['reason'] or '-'}")
    if report["decision_problems"]:
        out += ["", "## Decision problems", ""]
        for p in report["decision_problems"]:
            out.append(f"- {p['url']}: {p['code']}: {p['detail']}")
    return "\n".join(out) + "\n"


# --------------------------------------------------------------------------- self-test

def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def versions():
    git = subprocess.run(["git", "--version"], capture_output=True, text=True).stdout.strip() if shutil.which("git") else None
    return {"python": platform.python_version(), "platform": platform.platform(),
            "tools": "standard library only (argparse, re, json, hashlib, pathlib)", "git": git,
            "network": "not used: the report reads text only"}


def self_test():
    failures, actual = [], {}

    def expect(label, condition, detail=""):
        if not condition:
            failures.append(f"{label} {detail}".strip())

    cases = json.loads((FIXTURE_DIR / "expected.json").read_text(encoding="utf-8"))
    protected = sorted({FIXTURE_DIR / c["readme"] for c in cases.values()} | {FIXTURE_DIR / "golden_report.md"})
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
        for name, exp in cases.items():
            decisions = json.loads((FIXTURE_DIR / exp["decisions"]).read_text(encoding="utf-8")) if exp.get("decisions") else None
            report = build_report(FIXTURE_DIR / exp["readme"], decisions)
            text = render(report)
            actual[name] = {"problems": sorted(f"{e['name']}:{p}" for e in report["entries"] for p in e["problems"]),
                            "lines": {e["name"]: e["line"] for e in report["entries"]},
                            "decision_problems": sorted(p["code"] for p in report["decision_problems"]),
                            "recommendations": len(report["recommendations"])}
            for key_name in ("problems", "decision_problems"):
                want = sorted(exp.get(key_name, []))
                expect(f"[{name}] {key_name}", actual[name][key_name] == want, f"expected {want}, got {actual[name][key_name]}")
            if "lines" in exp:
                expect(f"[{name}] line numbers", actual[name]["lines"] == exp["lines"], str(actual[name]["lines"]))
            if "recommendations" in exp:
                expect(f"[{name}] recommendations", actual[name]["recommendations"] == exp["recommendations"])
            for bad in exp.get("not_lines", []):
                expect(f"[{name}] fenced line {bad} not reported", bad not in [e["line"] for e in report["entries"]])
            expect(f"[{name}] same input gives the same text", render(build_report(FIXTURE_DIR / exp["readme"], decisions)) == text)
            cmd = [sys.executable, str(SCRIPT), "--readme", str(FIXTURE_DIR / exp["readme"])]
            if exp.get("decisions"):
                cmd += ["--decisions", str(FIXTURE_DIR / exp["decisions"])]
            proc = subprocess.run(cmd, capture_output=True, text=True)
            want_exit = 1 if exp.get("exit", 0) else 0
            actual[name]["exit_code"] = proc.returncode
            expect(f"[{name}] exit code", proc.returncode == want_exit, f"expected {want_exit}, got {proc.returncode}")

        # The golden report: the same fixture must always give the same report text
        golden = (FIXTURE_DIR / "golden_report.md").read_text(encoding="utf-8")
        expect("[golden] report text matches the stored golden report",
               render(build_report(FIXTURE_DIR / "success_report.md", None)) == golden)
    finally:
        for n, f in saved.items():
            setattr(socket, n, f)
    expect("[offline] no network attempt was made", attempts == [], str(attempts))

    # Real README: the parser must agree with an independent search of the section
    if DEFAULT_README.exists():
        lines = DEFAULT_README.read_text(encoding="utf-8").splitlines()
        s, e = find_section(lines, CATEGORY)
        report = build_report(DEFAULT_README)
        actual["README.md"] = {e_["name"]: e_["line"] for e_ in report["entries"]}
        for entry in report["entries"]:
            independent = [i + 1 for i in range(s + 1, e) if f"]({entry['url']})" in lines[i] and lines[i].startswith("|")]
            expect(f"[README {entry['name']}] line", [entry["line"]] == independent, f"parser={entry['line']} independent={independent}")
            expect(f"[README {entry['name']}] no problems", entry["problems"] == [], str(entry["problems"]))
    expect("README.md and fixtures unchanged after all checks",
           hashes_before == {str(p): sha256(p) for p in protected})

    WORK_DIR.mkdir(parents=True, exist_ok=True)
    inputs = WORK_DIR / "inputs"
    inputs.mkdir(exist_ok=True)
    for f in FIXTURE_DIR.glob("*"):
        if f.is_file():
            shutil.copy(f, inputs / f.name)
    (WORK_DIR / "report.md").write_text(render(build_report(DEFAULT_README)), encoding="utf-8")
    (WORK_DIR / "expected.json").write_text(json.dumps(cases, indent=2), encoding="utf-8")
    (WORK_DIR / "actual.json").write_text(json.dumps(actual, indent=2, sort_keys=True), encoding="utf-8")
    (WORK_DIR / "versions.json").write_text(json.dumps(versions(), indent=2), encoding="utf-8")
    (WORK_DIR / "result.txt").write_text(
        ("FAILED\n" + "\n".join(failures) if failures else "PASSED: all assertions held") + "\n", encoding="utf-8")

    if failures:
        print("SELF-TEST FAILED:")
        for f in failures:
            print("  -", f)
        return 1
    print(f"SELF-TEST PASSED ({len(cases)} fixture cases, golden report, real README, network blocked; "
          f"README untouched). Evidence in {WORK_DIR}")
    return 0


# --------------------------------------------------------------------------- CLI

def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--readme", default=str(DEFAULT_README), help="README file to report on")
    parser.add_argument("--decisions", help="JSON file with recorded keep/change decisions, keyed by URL")
    parser.add_argument("--out", help="also write the report to this file")
    parser.add_argument("--self-test", action="store_true", help="run offline tests and save evidence")
    args = parser.parse_args()

    if args.self_test:
        return self_test()

    decisions = json.loads(Path(args.decisions).read_text(encoding="utf-8")) if args.decisions else None
    report = build_report(args.readme, decisions)
    text = render(report)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(text, encoding="utf-8")
    print(text, end="")
    return 1 if findings(report) else 0


if __name__ == "__main__":
    sys.exit(main())
