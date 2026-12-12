#!/usr/bin/env python3
"""R02-T008: check the table syntax, heading and ordering of the Text Analysis list in README.md.

What it does
  1. Reads the "### Text Analysis" section only (fenced code blocks skipped). Every reported
     problem carries the ORIGINAL README line number, so a malformed fixture is rejected with a
     source line.
  2. Table syntax: every data row must be a "[Name](url)" link, have exactly five columns, and a
     valid http(s) URL with no spaces (BAD_TITLE_SYNTAX, BAD_COLUMNS, BAD_URL). Non-English text
     and Markdown link characters in names and descriptions are kept exactly as written.
  3. Heading: "### Text Analysis" must be level 3 and listed in the "## Index".
  4. Ordering: CONTRIBUTING.md asks for the alphabetical ordering in place per section. The check
     compares names case-insensitively. For each selected entry that is out of place it PROPOSES a
     move to the position the ordering requires. A proposal is only a suggestion: it is marked
     MANUAL_REVIEW_REQUIRED and the script never edits README.md.
  5. Self-check: applying the proposals in memory must give an ordered list. A proposal that
     breaks the order is itself a failure.
  6. The matching is by exact URL. Selected entries are never found by name alone.

Usage (run from the repository root):
    python3 tools/course_checks/r02-t008.py               # check README.md (offline)
    python3 tools/course_checks/r02-t008.py --json
    python3 tools/course_checks/r02-t008.py --self-test   # offline tests, writes work/R02-T008/

No live requests are made: this task checks the text of the README, not the websites.

Exit code: 0 = no problem and no proposal; 1 = a malformed row, a missing entry, a heading problem,
a move proposal, or a failed self-test assertion. Standard library only.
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
CONTRIBUTING = REPO_ROOT / "CONTRIBUTING.md"
FIXTURE_DIR = SCRIPT.parent / "fixtures" / "r02-t008"
WORK_DIR = REPO_ROOT / "work" / "R02-T008"

CATEGORY = "Text Analysis"
SELECTED = [
    ("Code Detection", "https://codedetectionapi.runtime.dev"),
    ("apilayer languagelayer", "https://languagelayer.com/"),
    ("Aylien Text Analysis", "https://docs.aylien.com/textapi/#getting-started"),
]
LINK_RE = re.compile(r"^\[(.+)\]\((http.*)\)$")
PENDING = "MANUAL_REVIEW_REQUIRED"
COLUMNS = 5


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


def heading_info(lines):
    """Return (level, line) of every heading outside fenced code blocks, as (line_no, level, title)."""
    out, in_fence = [], False
    for i, line in enumerate(lines):
        if is_fence(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = re.match(r"^(#{1,6})\s+(.*?)\s*$", line)
        if m:
            out.append((i + 1, len(m.group(1)), m.group(2)))
    return out


def find_section(lines, category):
    start, end = None, None
    for line_no, level, title in heading_info(lines):
        if start is None and level == 3 and title.strip() == category:
            start = line_no - 1
        elif start is not None and level <= 3:
            end = line_no - 1
            break
    if start is None:
        return None, None
    return start, (end if end is not None else len(lines))


def scan_rows(lines, start, end):
    """Every data row in the section (fenced code skipped), with its syntax problem if any."""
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
        row = {"line": i + 1, "raw": line.strip(), "cells": cells, "name": None, "url": None, "code": None}
        if not m:
            row["code"] = "BAD_TITLE_SYNTAX"
        else:
            row["name"], row["url"] = m.group(1), m.group(2)
            if len(cells) != COLUMNS or any(cells[COLUMNS:]):
                row["code"] = "BAD_COLUMNS"
            elif any(ch.isspace() for ch in row["url"]) or not row["url"].startswith(("http://", "https://")):
                row["code"] = "BAD_URL"
        rows.append(row)
    return rows


def key(name):
    return name.casefold()


def contributing_rule_line():
    if not CONTRIBUTING.exists():
        return None
    for i, line in enumerate(CONTRIBUTING.read_text(encoding="utf-8").splitlines(), 1):
        if "alphabetical ordering" in line:
            return i
    return None


# --------------------------------------------------------------------------- analysis

def kept_indexes(valid_rows):
    """Indexes of the longest run of rows already in alphabetical order (longest increasing subsequence).
    Rows outside this run are the ones that have to move."""
    keys = [key(r["name"]) for r in valid_rows]
    n = len(keys)
    if n == 0:
        return set()
    best, prev = [1] * n, [-1] * n
    for i in range(n):
        for j in range(i):
            if keys[j] <= keys[i] and best[j] + 1 > best[i]:
                best[i], prev[i] = best[j] + 1, j
    keep, i = set(), max(range(n), key=lambda x: best[x])
    while i != -1:
        keep.add(i)
        i = prev[i]
    return keep


def propose_moves(valid_rows, selected_rows):
    """Propose a move for each SELECTED row that is outside the in-order run. The target is the position
    the alphabetical ordering requires relative to the rows that stay. Nothing is applied."""
    keep = kept_indexes(valid_rows)
    kept_rows = [valid_rows[i] for i in sorted(keep)]
    proposals = []
    for row in selected_rows:
        if valid_rows.index(row) in keep:
            continue
        k = key(row["name"])
        before = next((r for r in kept_rows if key(r["name"]) > k), None)
        after = [r for r in kept_rows if key(r["name"]) <= k]
        proposals.append({
            "entry": row["name"], "line": row["line"], "action": "MOVE",
            "insert_before_line": before["line"] if before else None,
            "insert_before": before["name"] if before else "end of section",
            "insert_after": after[-1]["name"] if after else "start of section",
            "reason": f"alphabetical ordering per section (CONTRIBUTING.md line {contributing_rule_line() or '?'})",
            "status": PENDING, "reviewed": False,
        })
    return proposals


def unselected_out_of_order(valid_rows, selected_names):
    keep = kept_indexes(valid_rows)
    return [valid_rows[i]["name"] for i in range(len(valid_rows))
            if i not in keep and valid_rows[i]["name"] not in selected_names]


def apply_in_memory(valid_rows, proposals):
    """Names in order after applying the proposals (in memory only)."""
    names = [r["name"] for r in valid_rows]
    for p in sorted(proposals, key=lambda p: key(p["entry"])):
        names.remove(p["entry"])
        if p["insert_before"] == "end of section":
            names.append(p["entry"])
        else:
            names.insert(names.index(p["insert_before"]), p["entry"])
    return names


def analyze(readme_path, selected=None):
    selected = selected or SELECTED
    lines = Path(readme_path).read_text(encoding="utf-8").splitlines()
    report = {"readme": str(readme_path), "category": CATEGORY, "entries": [], "malformed": [],
              "heading_problems": [], "proposals": [], "order_check": None, "notes": []}
    start, end = find_section(lines, CATEGORY)
    if start is None:
        report["heading_problems"].append({"code": "MISSING_CATEGORY", "line": None,
                                           "detail": f"no '### {CATEGORY}' heading"})
        report["entries"] = [{"expected_name": n, "url": u, "problems": ["MISSING_CATEGORY"]} for n, u in selected]
        return report

    heading_line = start + 1
    level = next((lv for ln, lv, t in heading_info(lines) if ln == heading_line), None)
    if level != 3:
        report["heading_problems"].append({"code": "HEADING_WRONG_LEVEL", "line": heading_line,
                                           "detail": f"'{CATEGORY}' is level {level}, categories use ###"})
    index_entries = [ln for ln, lv, t in heading_info(lines) if lv == 2 and t.strip().lower() == "index"]
    if not index_entries:
        report["heading_problems"].append({"code": "NO_INDEX", "line": None, "detail": "no '## Index' heading"})
    elif not any(f"](#{CATEGORY.lower().replace(' ', '-')})" in l for l in lines):
        report["heading_problems"].append({"code": "HEADING_NOT_IN_INDEX", "line": heading_line,
                                           "detail": f"'{CATEGORY}' is not linked from the Index"})

    rows = scan_rows(lines, start, end)
    report["malformed"] = [{"line": r["line"], "code": r["code"], "row": r["raw"][:140]} for r in rows if r["code"]]
    valid = [r for r in rows if not r["code"]]

    selected_rows = []
    for expected_name, url in selected:
        hits = [r for r in valid if r["url"] == url]
        if not hits:
            report["entries"].append({"expected_name": expected_name, "url": url, "problems": ["MISSING_ENTRY"]})
            continue
        row = hits[0]
        selected_rows.append(row)
        report["entries"].append({"expected_name": expected_name, "name": row["name"], "url": url,
                                  "line": row["line"], "problems": []})

    report["proposals"] = propose_moves(valid, selected_rows)
    selected_names = {r["name"] for r in selected_rows}
    if report["proposals"]:
        after = apply_in_memory(valid, report["proposals"])
        stays = set(kept_indexes(valid))
        keep_names = {valid[i]["name"] for i in stays} | selected_names
        ordered_part = [n for n in after if n in keep_names]
        ordered = all(key(ordered_part[i]) <= key(ordered_part[i + 1]) for i in range(len(ordered_part) - 1))
        report["order_check"] = {"after_applying_proposals_is_ordered": ordered, "order": after}
        if not ordered:
            report["notes"].append("a proposal would break the alphabetical order: it must not be applied")
    else:
        report["order_check"] = {"after_applying_proposals_is_ordered": True, "order": None}
    for name in unselected_out_of_order(valid, selected_names):
        report["notes"].append(f"not a selected entry, not changed: '{name}' is out of alphabetical order in this section")
    return report


def findings(report):
    return (sum(1 for e in report["entries"] if e["problems"]) + len(report["malformed"])
            + len(report["heading_problems"]) + len(report["proposals"]))


# --------------------------------------------------------------------------- self-test

def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def versions():
    git = subprocess.run(["git", "--version"], capture_output=True, text=True).stdout.strip() if shutil.which("git") else None
    return {"python": platform.python_version(), "platform": platform.platform(),
            "tools": "standard library only (argparse, re, json, hashlib, pathlib)", "git": git,
            "network": "not used: this check reads text only"}


def summarize(report):
    return {
        "problems": sorted(f"{e['expected_name']}:{p}" for e in report["entries"] for p in e["problems"]),
        "malformed": sorted(f"{m['line']}:{m['code']}" for m in report["malformed"]),
        "heading_problems": sorted(h["code"] for h in report["heading_problems"]),
        "proposals": [[p["entry"], p["insert_before"]] for p in report["proposals"]],
        "lines": {e["expected_name"]: e.get("line") for e in report["entries"]},
        "ordered_after_proposals": report["order_check"]["after_applying_proposals_is_ordered"] if report["order_check"] else None,
    }


def self_test():
    failures, actual = [], {}

    def expect(label, condition, detail=""):
        if not condition:
            failures.append(f"{label} {detail}".strip())

    cases = json.loads((FIXTURE_DIR / "expected.json").read_text(encoding="utf-8"))
    protected = sorted({FIXTURE_DIR / c["readme"] for c in cases.values()})
    protected += [DEFAULT_README] if DEFAULT_README.exists() else []
    hashes_before = {str(p): sha256(p) for p in protected}

    # 1. Fixtures (success and failure cases)
    for name, exp in cases.items():
        report = analyze(FIXTURE_DIR / exp["readme"])
        got = summarize(report)
        actual[name] = got
        for key_name in ("problems", "malformed", "heading_problems", "proposals"):
            want = exp.get(key_name, [])
            if key_name != "proposals":
                want = sorted(want)
            expect(f"[{name}] {key_name}", got[key_name] == want, f"expected {want}, got {got[key_name]}")
        if "lines" in exp:
            expect(f"[{name}] line numbers", got["lines"] == exp["lines"], f"expected {exp['lines']}, got {got['lines']}")
        if "ordered_after_proposals" in exp:
            expect(f"[{name}] order after proposals", got["ordered_after_proposals"] == exp["ordered_after_proposals"])
        for bad in exp.get("not_lines", []):
            expect(f"[{name}] fenced line {bad} not reported",
                   bad not in [m["line"] for m in report["malformed"]] + [e.get("line") for e in report["entries"]])
        for p in report["proposals"]:
            expect(f"[{name}] proposal for {p['entry']} is reviewed, never applied",
                   p["status"] == PENDING and p["reviewed"] is False)
        proc = subprocess.run([sys.executable, str(SCRIPT), "--readme", str(FIXTURE_DIR / exp["readme"])],
                              capture_output=True, text=True)
        want_exit = 1 if exp.get("exit", 0) else 0
        actual[name]["exit_code"] = proc.returncode
        expect(f"[{name}] exit code", proc.returncode == want_exit, f"expected {want_exit}, got {proc.returncode}")

    # 2. Real README: parser must agree with an independent search and the proposals must be safe
    if DEFAULT_README.exists():
        lines = DEFAULT_README.read_text(encoding="utf-8").splitlines()
        report = analyze(DEFAULT_README)
        actual["README.md"] = {**summarize(report), "proposal_details": report["proposals"]}
        s, e = find_section(lines, CATEGORY)
        for entry in report["entries"]:
            independent = [i + 1 for i in range(s + 1, e) if f"]({entry['url']})" in lines[i] and lines[i].startswith("|")]
            expect(f"[README {entry['expected_name']}] line", [entry.get("line")] == independent,
                   f"parser={entry.get('line')} independent={independent}")
        expect("[README] every proposal leaves the section in alphabetical order",
               report["order_check"]["after_applying_proposals_is_ordered"], str(report["order_check"]))
        expect("[README] no malformed rows in the section", report["malformed"] == [], str(report["malformed"]))

    # 3. Nothing in README.md or the fixtures may change
    expect("README.md and fixtures unchanged after all checks",
           hashes_before == {str(p): sha256(p) for p in protected})

    # 4. Save evidence in work/R02-T008/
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
    print(f"SELF-TEST PASSED ({len(cases)} fixture cases, real README; proposals proven order-safe; "
          f"README untouched). Evidence in {WORK_DIR}")
    return 0


# --------------------------------------------------------------------------- CLI

def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--readme", default=str(DEFAULT_README), help="README file to check")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    parser.add_argument("--self-test", action="store_true", help="run offline tests and save evidence")
    args = parser.parse_args()

    if args.self_test:
        return self_test()

    report = analyze(args.readme)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for h in report["heading_problems"]:
            print(f"FAIL heading {h['code']} (line {h['line']}): {h['detail']}")
        for e in report["entries"]:
            status = "OK  " if not e["problems"] else "FAIL"
            print(f"{status} line {e.get('line', '?')}: {e.get('name', e['expected_name'])} | {e['url']}"
                  + (f"  problems={e['problems']}" if e["problems"] else ""))
        for m in report["malformed"]:
            print(f"FAIL malformed line {m['line']}: {m['code']}  ({m['row']})")
        for p in report["proposals"]:
            print(f"PROPOSAL {p['status']}: move '{p['entry']}' (line {p['line']}) to before "
                  f"'{p['insert_before']}' (line {p['insert_before_line']}); reason: {p['reason']}")
        if report["order_check"]:
            print("ORDER after proposals:", "OK" if report["order_check"]["after_applying_proposals_is_ordered"] else "NOT ORDERED")
        for n in report["notes"]:
            print("NOTE", n)
    return 1 if findings(report) else 0


if __name__ == "__main__":
    sys.exit(main())
