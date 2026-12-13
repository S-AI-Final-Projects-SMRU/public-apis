#!/usr/bin/env python3
"""R02-T004: check category placement for the Environment section of README.md.

What it does
  1. ENTRY PLACEMENT. Finds the three selected entries (AirNow, BreezoMeter Pollen,
     Calendrier Tempo) anywhere in README.md (fenced code blocks are skipped), works out which
     "### Category" each one sits under, and compares that with the named category
     ("Environment"). Original README line numbers (1-based) are kept.
  2. HEADING CHECKS for the named category: the heading must appear ONCE (REPEATED_HEADING),
     as a level-3 heading (HEADING_WRONG_LEVEL), be listed in the "## Index" with the right
     anchor (HEADING_NOT_IN_INDEX, INDEX_ANCHOR_MISMATCH) and sit in alphabetical order between
     its neighbours (HEADING_OUT_OF_ORDER).
  3. KEYWORDS ARE NOT EVIDENCE. If an entry's name or description matches keywords of another
     category (for example "Calendrier" -> Calendar) that is printed as a REVIEW-ONLY hint.
     The entry is never moved because of it.
  4. A MOVE IS PROPOSED ONLY WITH EVIDENCE. A proposal needs an evidence record (--evidence
     FILE.json) that quotes the resource's actual subject and says where that came from, and
     that names an existing category. Without it, a misplaced entry is only flagged
     (needs_evidence). Every proposal has status MANUAL_REVIEW_REQUIRED.
  5. Never edits README.md and never removes a link. The optional live mode (--live) fetches
     each selected page's title and description for a human to read; a failed request is
     recorded and changes nothing.

Usage (run from the repository root):
    python3 tools/course_checks/r02-t004.py                         # check README.md (offline)
    python3 tools/course_checks/r02-t004.py --evidence evidence.json
    python3 tools/course_checks/r02-t004.py --json
    python3 tools/course_checks/r02-t004.py --live                  # read the 3 pages (informational)
    python3 tools/course_checks/r02-t004.py --self-test             # offline tests + evidence files

evidence.json format:
    {"<exact URL>": {"subject": "what the resource is actually about, quoted from it",
                     "source": "page title / meta description / manual review",
                     "suggested_category": "Environment"}}

Exit code: 0 = nothing found; 1 = a placement/heading problem, a bad evidence record, a move
proposal, or a failed self-test assertion. Standard library only.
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
from html import unescape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SCRIPT = Path(__file__).resolve()
REPO_ROOT = SCRIPT.parents[2]
DEFAULT_README = REPO_ROOT / "README.md"
FIXTURE_DIR = SCRIPT.parent / "fixtures" / "r02-t004"
WORK_DIR = REPO_ROOT / "work" / "R02-T004"

CATEGORY = "Environment"
SELECTED = [
    ("AirNow", "https://docs.airnowapi.org/"),
    ("BreezoMeter Pollen", "https://docs.breezometer.com/api-documentation/pollen-api/v2/"),
    ("Calendrier Tempo", "https://www.calendrier-tempo.fr/api-tempo"),
]

LINK_RE = re.compile(r"^\[(.+)\]\((http.*)\)$")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
INDEX_RE = re.compile(r"^\s*\*\s+\[(.+?)\]\(#([^)]+)\)")
PENDING = "MANUAL_REVIEW_REQUIRED"

# Keyword hints are REVIEW-ONLY. They flag an entry for a human; they never move anything.
KEYWORD_HINTS = {
    "Calendar": ["calendar", "calendrier", "holiday", "schedule", "agenda"],
    "Weather": ["weather", "forecast", "meteo", "temperature"],
    "Health": ["pollen", "allergy", "allergies", "health", "disease"],
    "Finance": ["stock", "tariff", "prices", "currency"],
    "Environment": ["air quality", "emissions", "carbon", "pollution", "electricity"],
}

# live mode limits: timeout, low concurrency, small fixed list (the 3 selected URLs)
LIVE_TIMEOUT_SECONDS = 10
CONCURRENCY = 1
LIVE_READ_BYTES = 65536
USER_AGENT = "r02-t004-check/1.0"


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


def scan(lines):
    """One pass over the file (fenced code blocks skipped).
    Returns (headings, rows): headings = [{line, level, title}], rows = [{line, cells, name, url}]."""
    headings, rows, in_fence = [], [], False
    for i, line in enumerate(lines):
        if is_fence(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = HEADING_RE.match(line)
        if m:
            headings.append({"line": i + 1, "level": len(m.group(1)), "title": m.group(2)})
            continue
        if line.startswith("|") and not line.startswith("|:") and not line.startswith("|--"):
            cells = split_row(line)
            lm = LINK_RE.match(cells[0]) if cells else None
            if lm:
                rows.append({"line": i + 1, "cells": cells, "name": lm.group(1), "url": lm.group(2)})
    return headings, rows


def build_sections(headings, total_lines):
    """Level-3 headings are categories; a section ends at the next heading of level <= 3."""
    sections = []
    for idx, h in enumerate(headings):
        if h["level"] != 3:
            continue
        end = total_lines + 1
        for nxt in headings[idx + 1:]:
            if nxt["level"] <= 3:
                end = nxt["line"]
                break
        sections.append({"title": h["title"], "line": h["line"], "end": end})   # rows: line < row < end
    return sections


def category_of(row, sections):
    for s in sections:
        if s["line"] < row["line"] < s["end"]:
            return s["title"]
    return None


def slug(title):
    """GitHub-style anchor: lower-case, punctuation removed, spaces -> hyphens."""
    s = re.sub(r"[^\w\- ]", "", title.casefold())
    return s.replace(" ", "-")


# --------------------------------------------------------------------------- analysis

def keyword_hints(text, current_category, valid_categories):
    text = text.casefold()
    hints = []
    for category, words in KEYWORD_HINTS.items():
        if category == current_category or category not in valid_categories:
            continue
        matched = [w for w in words if w in text]
        if matched:
            hints.append({"category": category, "matched": matched,
                          "status": f"REVIEW_ONLY: a keyword match is not evidence; the entry stays in {current_category}"})
    return hints


def check_headings(headings, lines, category):
    """Heading checks for the named category only. Returns a list of {code, detail}."""
    problems = []
    target = category.casefold()
    same = [h for h in headings if h["title"].casefold() == target]
    if not same:
        return [{"code": "MISSING_CATEGORY", "detail": f"no heading '{category}' found"}]
    if len(same) > 1:
        problems.append({"code": "REPEATED_HEADING",
                         "detail": f"'{category}' heading appears {len(same)} times (lines {[h['line'] for h in same]})"})
    first = same[0]
    if first["level"] != 3:
        problems.append({"code": "HEADING_WRONG_LEVEL",
                         "detail": f"line {first['line']}: '{category}' is a level-{first['level']} heading, categories use ###"})

    # Index: "## Index" region up to the next heading of level <= 2
    index_idx = next((i for i, h in enumerate(headings) if h["level"] == 2 and h["title"].casefold() == "index"), None)
    if index_idx is None:
        problems.append({"code": "NO_INDEX", "detail": "no '## Index' section found"})
    else:
        start = headings[index_idx]["line"]
        end = next((h["line"] for h in headings[index_idx + 1:] if h["level"] <= 2), len(lines) + 1)
        in_fence, entries = False, []
        for n in range(start, end - 1):
            if is_fence(lines[n]):
                in_fence = not in_fence
                continue
            m = None if in_fence else INDEX_RE.match(lines[n])
            if m:
                entries.append((n + 1, m.group(1), m.group(2)))
        found = [e for e in entries if e[1].casefold() == target]
        if not found:
            problems.append({"code": "HEADING_NOT_IN_INDEX", "detail": f"'{category}' is not listed in the Index"})
        elif found[0][2] != slug(first["title"]):
            problems.append({"code": "INDEX_ANCHOR_MISMATCH",
                             "detail": f"Index line {found[0][0]} links to #{found[0][2]}, expected #{slug(first['title'])}"})

    # alphabetical order against the neighbouring level-3 headings
    h3 = [h for h in headings if h["level"] == 3]
    if first in h3:
        pos = h3.index(first)
        prev_t = h3[pos - 1]["title"] if pos > 0 else None
        next_t = h3[pos + 1]["title"] if pos + 1 < len(h3) else None
        if (prev_t and prev_t.casefold() > first["title"].casefold()) or \
                (next_t and first["title"].casefold() > next_t.casefold()):
            problems.append({"code": "HEADING_OUT_OF_ORDER",
                             "detail": f"line {first['line']}: '{category}' sits between '{prev_t}' and '{next_t}'"})
    return problems


def analyze(readme_path, selected=None, evidence=None):
    selected = selected or SELECTED
    evidence = evidence or {}
    lines = Path(readme_path).read_text(encoding="utf-8").splitlines()
    headings, rows = scan(lines)
    sections = build_sections(headings, len(lines))
    valid = {s["title"] for s in sections}
    report = {"readme": str(readme_path), "category": CATEGORY, "entries": [], "heading_problems": [],
              "evidence_problems": [], "proposals": [], "needs_evidence": [], "warnings": [], "notes": []}

    report["heading_problems"] = check_headings(headings, lines, CATEGORY)

    # --- entry placement
    for expected_name, url in selected:
        hits = [(r, category_of(r, sections)) for r in rows if r["url"] == url]
        if not hits:
            report["entries"].append({"expected_name": expected_name, "url": url, "problems": ["MISSING_ENTRY"]})
            continue
        in_expected = [h for h in hits if h[1] == CATEGORY]
        row, found_in = (in_expected or hits)[0]
        problems = []
        if not in_expected:
            problems.append("WRONG_CATEGORY")
        cells = row["cells"]
        if len(cells) < 5 or any(cells[5:]):
            problems.append("BAD_COLUMNS")
        entry = {"expected_name": expected_name, "line": row["line"], "name": row["name"], "url": row["url"],
                 "category_found": found_in, "expected_category": CATEGORY, "problems": problems}
        if len(cells) >= 2:
            entry["description"] = cells[1]
        entry["keyword_hints"] = keyword_hints(f"{row['name']} {cells[1] if len(cells) > 1 else ''}", found_in, valid)
        others = [h for h in hits if h[0] is not row]
        elsewhere = [f"line {r['line']} ({c})" for r, c in others if c != found_in]
        if elsewhere:
            report["warnings"].append(f"REPEATED_ENTRY: {expected_name} is also listed at {', '.join(elsewhere)}")
        report["entries"].append(entry)

    # --- evidence-based move proposals (never from keywords)
    by_url = {e["url"]: e for e in report["entries"] if e.get("line")}
    for url, ev in evidence.items():
        entry = by_url.get(url)
        if entry is None:
            report["notes"].append(f"EVIDENCE_UNUSED: no selected entry found for {url}")
            continue
        subject = (ev.get("subject") or "").strip()
        source = (ev.get("source") or "").strip()
        suggested = ev.get("suggested_category")
        if not subject or not source:
            report["evidence_problems"].append({"entry": entry["expected_name"], "code": "EVIDENCE_WITHOUT_SUBJECT",
                                                "detail": "a move needs a quoted subject and its source"})
        elif suggested not in valid:
            report["evidence_problems"].append({"entry": entry["expected_name"], "code": "INVALID_SUGGESTED_CATEGORY",
                                                "detail": f"{suggested!r} is not a category in the README"})
        elif suggested != entry["category_found"]:
            report["proposals"].append({
                "entry": entry["expected_name"], "line": entry["line"], "from": entry["category_found"], "to": suggested,
                "cited_subject": subject, "source": source, "status": PENDING, "reviewed": False})
    proposed = {p["entry"] for p in report["proposals"]}
    for e in report["entries"]:
        if "WRONG_CATEGORY" in e["problems"] and e["expected_name"] not in proposed:
            report["needs_evidence"].append(e["expected_name"])
    return report


def findings(report):
    """Number of things that make the command exit non-zero."""
    return (sum(1 for e in report["entries"] if e["problems"]) + len(report["heading_problems"])
            + len(report["evidence_problems"]) + len(report["proposals"]))


# --------------------------------------------------------------------------- live mode (informational)

class _TextParser:
    TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
    META_RE = re.compile(r"<meta\s+[^>]*name=[\"']description[\"'][^>]*>", re.IGNORECASE)
    CONTENT_RE = re.compile(r"content=[\"'](.*?)[\"']", re.IGNORECASE | re.DOTALL)

    @classmethod
    def parse(cls, html):
        t = cls.TITLE_RE.search(html)
        meta = cls.META_RE.search(html)
        c = cls.CONTENT_RE.search(meta.group(0)) if meta else None
        clean = lambda s: " ".join(unescape(s).split()) if s else None
        return clean(t.group(1) if t else None), clean(c.group(1) if c else None)


def fetch_subject(url, timeout=LIVE_TIMEOUT_SECONDS):
    """Read a page's title and description (redirects followed). Returns a dict, never raises."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            html = resp.read(LIVE_READ_BYTES).decode("utf-8", errors="replace")
            title, description = _TextParser.parse(html)
            return {"url": url, "status": resp.status, "title": title, "description": description, "error": None}
    except urllib.error.HTTPError as exc:
        return {"url": url, "status": exc.code, "title": None, "description": None, "error": None}
    except Exception as exc:
        return {"url": url, "status": None, "title": None, "description": None,
                "error": f"{type(exc).__name__}: {exc}"}


def run_live(report, fetch=fetch_subject):
    """Read the selected pages one at a time and record what they say. Informational only:
    this never creates, changes or removes a proposal, a problem or a link."""
    out = []
    for e in report["entries"]:
        if e.get("url") and e.get("line"):
            r = fetch(e["url"], LIVE_TIMEOUT_SECONDS)
            r.update({"line": e["line"], "action": "NONE: for a human to read; a failed request never removes a link"})
            out.append(r)
    report["live"] = out
    return out


# --------------------------------------------------------------------------- self-test

class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        body, status = b"", 200
        if self.path == "/page":
            body = (b"<html><head><title> Air &amp; Pollen  Docs </title>"
                    b"<meta name=\"description\" content=\"Hourly air quality data\"></head></html>")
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
        "problems": sorted({p for e in report["entries"] for p in e["problems"]}),
        "heading_problems": sorted(h["code"] for h in report["heading_problems"]),
        "evidence_problems": sorted(p["code"] for p in report["evidence_problems"]),
        "proposals": [[p["entry"], p["from"], p["to"]] for p in report["proposals"]],
        "needs_evidence": sorted(report["needs_evidence"]),
        "lines": {e["expected_name"]: e.get("line") for e in report["entries"]},
        "categories": {e["expected_name"]: e.get("category_found") for e in report["entries"]},
        "hints": {e["expected_name"]: sorted(h["category"] for h in e.get("keyword_hints", []))
                  for e in report["entries"] if e.get("keyword_hints")},
        "warning_codes": sorted(w.split(":")[0] for w in report["warnings"]),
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

    # 1. README fixtures (+ optional evidence): success and failure cases
    for name, exp in cases.items():
        selected = [tuple(x) for x in exp["selected"]] if "selected" in exp else None
        evidence = json.loads((FIXTURE_DIR / exp["evidence"]).read_text(encoding="utf-8")) if exp.get("evidence") else None
        report = analyze(FIXTURE_DIR / exp["readme"], selected, evidence)
        got = summarize(report)
        actual[name] = got
        for key in ("problems", "heading_problems", "evidence_problems", "proposals", "needs_evidence"):
            want = exp.get(key, [])
            if key in ("problems", "heading_problems", "evidence_problems", "needs_evidence"):
                want = sorted(want)
            expect(f"[{name}] {key}", got[key] == want, f"expected {want}, got {got[key]}")
        for key in ("lines", "categories", "warning_codes"):
            if key in exp:
                expect(f"[{name}] {key}", got[key] == exp[key], f"expected {exp[key]}, got {got[key]}")
        for entry_name, cats in exp.get("hints", {}).items():           # keyword hints are flags only
            expect(f"[{name}] {entry_name} keyword hints", set(cats) <= set(got["hints"].get(entry_name, [])),
                   f"expected {cats} in {got['hints'].get(entry_name)}")
        by_name = {e["expected_name"]: e for e in report["entries"]}
        for entry_name, want in exp.get("fields", {}).items():           # e.g. a URL keeps its #fragment
            for key, value in want.items():
                expect(f"[{name}] {entry_name}.{key}", by_name[entry_name].get(key) == value,
                       f"expected {value!r}, got {by_name[entry_name].get(key)!r}")
        for bad in exp.get("not_lines", []):                             # rows/headings inside ``` are ignored
            reported = [e.get("line") for e in report["entries"]] + [p["line"] for p in report["proposals"]]
            expect(f"[{name}] fenced line {bad} not reported", bad not in reported)
        for p in report["proposals"]:                                    # a move must cite the real subject
            expect(f"[{name}] proposal for {p['entry']} cites subject and source and awaits review",
                   p["cited_subject"] and p["source"] and p["status"] == PENDING and p["reviewed"] is False)
        expect(f"[{name}] keyword hint never moves an entry",
               all(not (e.get("keyword_hints") and e["category_found"] != p["from"])
                   for e in report["entries"] for p in report["proposals"] if p["entry"] == e["expected_name"]))
        cmd = [sys.executable, str(SCRIPT), "--readme", str(FIXTURE_DIR / exp["readme"])]
        if exp.get("evidence"):
            cmd += ["--evidence", str(FIXTURE_DIR / exp["evidence"])]
        for entry_name, url in (selected or []):
            cmd += ["--entry", f"{entry_name}={url}"]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        want_exit = 1 if exp.get("exit", 0) else 0
        actual[name]["exit_code"] = proc.returncode
        expect(f"[{name}] exit code", proc.returncode == want_exit, f"expected {want_exit}, got {proc.returncode}")

    # 2. Live mode must never move or remove anything, whatever the pages say or fail to say
    base_report = analyze(FIXTURE_DIR / "success_correct_placement.md")
    trap_fetch = lambda u, t: {"url": u, "status": 200, "error": None,
                               "title": "Calendar of holidays and weather forecast", "description": "A calendar app"}
    for label, fetch in (("http_404", lambda u, t: {"url": u, "status": 404, "title": None, "description": None, "error": None}),
                         ("timeout", lambda u, t: {"url": u, "status": None, "title": None, "description": None, "error": "TimeoutError: timed out"}),
                         ("page_full_of_other_keywords", trap_fetch)):
        rep = analyze(FIXTURE_DIR / "success_correct_placement.md")
        run_live(rep, fetch)
        expect(f"[live {label}] no proposal, no problem created",
               rep["proposals"] == [] and rep["needs_evidence"] == [] and findings(rep) == findings(base_report))
        expect(f"[live {label}] all 3 requests recorded as no-action",
               len(rep["live"]) == 3 and all(r["action"].startswith("NONE") for r in rep["live"]))
        expect(f"[live {label}] categories unchanged", rep["entries"] == base_report["entries"])
        actual[f"live:{label}"] = {"proposals": len(rep["proposals"]), "recorded": len(rep["live"])}

    # 3. The real page reader against a local server (title/description, 404, timeout)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    base = f"http://127.0.0.1:{server.server_address[1]}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    r = fetch_subject(base + "/page", 3)
    actual["local:/page"] = {k: r[k] for k in ("status", "title", "description")}
    expect("[local /page] title and description read", r["status"] == 200 and r["title"] == "Air & Pollen Docs"
           and r["description"] == "Hourly air quality data", str(r))
    r = fetch_subject(base + "/gone", 3)
    expect("[local /gone] 404 recorded, no text", r["status"] == 404 and r["title"] is None, str(r))
    r = fetch_subject(base + "/slow", 0.5)
    actual["local:/slow"] = r["error"]
    expect("[local /slow] timeout reported as an error", r["status"] is None and r["error"] is not None, str(r))
    server.shutdown()

    # 4. Real README: parser must agree with an independent search
    if DEFAULT_README.exists():
        lines = DEFAULT_README.read_text(encoding="utf-8").splitlines()
        report = analyze(DEFAULT_README)
        actual["README.md"] = {**summarize(report), "heading_details": report["heading_problems"],
                               "warnings": report["warnings"]}
        for entry in report["entries"]:
            url = entry["url"]
            independent = [i + 1 for i, l in enumerate(lines) if f"]({url})" in l and l.startswith("|")]
            expect(f"[README {entry['expected_name']}] line", [entry.get("line")] == independent,
                   f"parser={entry.get('line')} independent={independent}")
            up = next((lines[j][4:].strip() for j in range(entry["line"] - 1, -1, -1) if lines[j].startswith("### ")), None)
            expect(f"[README {entry['expected_name']}] category", entry.get("category_found") == up,
                   f"parser={entry.get('category_found')} independent={up}")
            expect(f"[README {entry['expected_name']}] problems", entry["problems"] == [], str(entry["problems"]))
            expect(f"[README {entry['expected_name']}] name", entry.get("name") == entry["expected_name"])
        count = sum(1 for l in lines if re.match(rf"^#{{1,6}}\s+{re.escape(CATEGORY)}\s*$", l))
        repeated = any(h["code"] == "REPEATED_HEADING" for h in report["heading_problems"])
        expect("[README] heading count agrees with an independent count", (count > 1) == repeated, f"count={count}")

    # 5. The checker must never modify README.md, the fixtures or the evidence files
    hashes_after = {str(p): sha256(p) for p in protected}
    expect("README.md, fixtures and evidence files unchanged after all checks", hashes_before == hashes_after)

    # 6. Save evidence in work/R02-T004/
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    inputs = WORK_DIR / "inputs"
    inputs.mkdir(exist_ok=True)
    for f in FIXTURE_DIR.glob("*"):
        shutil.copy(f, inputs / f.name)
    if DEFAULT_README.exists():
        _, section_start = None, next((i for i, l in enumerate(lines) if l == f"### {CATEGORY}"), 0)
        (inputs / "README_environment_excerpt.txt").write_text(
            "\n".join(f"{i + 1}: {lines[i][:170]}" for i in range(section_start, section_start + 8)) + "\n", encoding="utf-8")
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
    parser.add_argument("--evidence", help="JSON file with evidence records (needed to propose a move)")
    parser.add_argument("--entry", action="append", default=[], metavar="NAME=URL",
                        help="override the selected entries (used by the fixtures); repeatable")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    parser.add_argument("--live", action="store_true", help="read the selected pages (informational only)")
    parser.add_argument("--self-test", action="store_true", help="run offline tests and save evidence")
    args = parser.parse_args()

    if args.self_test:
        return self_test()

    selected = [tuple(e.partition("=")[0::2]) for e in args.entry] or None
    evidence = json.loads(Path(args.evidence).read_text(encoding="utf-8")) if args.evidence else None
    report = analyze(args.readme, selected, evidence)
    if args.live:
        run_live(report)

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for e in report["entries"]:
            status = "OK  " if not e["problems"] else "FAIL"
            where = f" | category: {e['category_found']}" if e.get("line") else ""
            print(f"{status} line {e.get('line', '?')}: {e.get('name', e['expected_name'])}{where}"
                  + (f"  problems={e['problems']}" if e["problems"] else ""))
            for h in e.get("keyword_hints", []):
                print(f"     hint (review only): could be '{h['category']}' because of {h['matched']}; stays in {e['category_found']}")
        if not report["heading_problems"]:
            print(f"OK   heading '{CATEGORY}': appears once, level 3, in the Index, in order")
        for h in report["heading_problems"]:
            print(f"FAIL heading {h['code']}: {h['detail']}")
        for p in report["evidence_problems"]:
            print(f"FAIL evidence {p['code']} ({p['entry']}): {p['detail']}")
        for name in report["needs_evidence"]:
            print(f"FLAG {name} is misplaced but has no evidence record, so no move is proposed")
        for p in report["proposals"]:
            print(f"PROPOSAL {p['status']}: move {p['entry']} (line {p['line']}) from {p['from']} to {p['to']}")
            print(f"    subject: {p['cited_subject']}  [source: {p['source']}]")
        for w in report["warnings"]:
            print("WARN", w)
        for n in report["notes"]:
            print("NOTE", n)
        for r in report.get("live", []):
            print(f"LIVE line {r['line']}: status={r['status']} title={r['title']!r} error={r['error']}  -> no action")
    return 1 if findings(report) else 0


if __name__ == "__main__":
    sys.exit(main())
