#!/usr/bin/env python3
"""Bridge TDS session attendance evidence from several sources into one answer.

Run as:  ./meetpresence bridge [options]   (or python3 bridge.py)

Sources (use any combination):
  --meetpresence DIR   MeetPresence output (default ~/Downloads): per-video CSVs named
                       "NN YYYY-MM-DD Title [videoId].csv", plus an optional
                       *summary*.csv (session_numbers_seen etc.)
  --talks DIR          a clone of github.com/sanand0/talks: speaker labels and
                       Meet chat in <date>-tds-*/transcript.md and chat.md
  --extra CSV          any other evidence (TA repos, Discourse, manual notes),
                       columns: session_date,name,email,roll,minutes,gap_minutes,source
  --aliases CSV        alias,canonical,email  (force name merges / give emails)

Each sighting becomes evidence for (person, session) with a level:
  P = proven  : stayed >= --min-minutes (measured time, or chat/speech span)
  L = likely  : first and last sighting >= --min-minutes apart
  S = seen    : present, duration unknown

Names are merged across sources by exact name, roll number, email, the alias
file, first-name-only matches (when only one full name fits) and close
spellings (e.g. Sushmitha / Susmita). Every merge is written to merges.csv so
it can be checked.

Outputs in --out: evidence.csv, matrix.csv, merges.csv, answer.txt.
"""
import argparse
import csv
import difflib
import glob
import os
import re
import sys
import unicodedata
from collections import defaultdict

try:  # reuse MeetPresence's staff rules (OCR-tolerant) when run from the repo
    from review import JUDGE_IDS, is_judge
except ImportError:  # bridge.py copied on its own
    JUDGE_IDS, is_judge = frozenset(), (lambda name: False)

DOMAIN = "ds.study.iitm.ac.in"
STAFF = [
    "Anand", "Anand S", "S Anand", "Carlton", "Carlton D'Silva", "Prasanna", "Prasanna S",
    "Hritik", "Hritik Roshan Maurya", "Mayank", "Mayank Poddar", "Jaideep", "Jaydeep",
    "Jaideep Medavarapu", "Agrim", "Agrim Srivastava", "JK", "Jayakrishnan",
    "Jayakrishnan Warriem", "Jivraj Shekhawat",
]
UNKNOWN = re.compile(r"^(unsure|unknown|speaker|participant)\b", re.I)
ROLL_RE = re.compile(r"\b(\d{2}(?:f|ds)\d{7})\b", re.I)
VIDEO_RE = re.compile(r"^(\d+)\s+(\d{4}-\d{2}-\d{2})\s+(.*?)\s*\[([^\]]+)\]\.csv$")
TALK_DIR_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})-tds-")
LEVEL_RANK = {"P": 3, "L": 2, "S": 1, "": 0}


# ---------- helpers ----------

def norm(name):
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    s = ROLL_RE.sub(" ", s)
    s = re.sub(r"\(.*?\)", " ", s)
    s = re.sub(r"[^a-z ]", " ", s.lower())
    return " ".join(s.split())


def roll_of(*texts):
    for t in texts:
        m = ROLL_RE.search(t or "")
        if m:
            return m.group(1).lower()
    return ""


def email_of(email, roll):
    email = (email or "").strip().lower()
    if email:
        return email
    return f"{roll}@{DOMAIN}" if roll else ""


def fnum(v):
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return None


def hms(v):
    """'1:02:03', '02:03' or seconds -> seconds."""
    v = (v or "").strip()
    if not v:
        return None
    parts = v.split(":")
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        return None
    sec = 0.0
    for n in nums:
        sec = sec * 60 + n
    return sec


def read_csv(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def similar(a, b, cut=0.85):
    return a == b or (a[:1] == b[:1] and difflib.SequenceMatcher(None, a, b).ratio() >= cut)


class Evidence:
    __slots__ = ("session", "name", "roll", "email", "minutes", "gap", "source", "note")

    def __init__(self, session, name, roll="", email="", minutes=None, gap=None, source="", note=""):
        self.session, self.name, self.source, self.note = session, name.strip(), source, note
        self.roll = (roll or roll_of(name)).lower()
        self.email = email_of(email, self.roll)
        self.minutes, self.gap = minutes, gap

    def level(self, need):
        if self.minutes is not None and self.minutes >= need:
            return "P"
        if self.gap is not None and self.gap >= need:
            return "L"
        return "S"


# ---------- loaders ----------

def load_meetpresence(folder, need, sessions):
    ev, num2date = [], {}
    for path in sorted(glob.glob(os.path.join(folder, "**", "*.csv"), recursive=True)):
        m = VIDEO_RE.match(os.path.basename(path))
        if not m:
            continue
        num, day, title, vid = int(m.group(1)), m.group(2), m.group(3), m.group(4)
        num2date[num] = day
        sessions.setdefault(day, title)
        for r in read_csv(path):
            name = (r.get("participant_name") or "").strip()
            if not name:
                continue
            first, last = hms(r.get("first_seen")), hms(r.get("last_seen"))
            gap = (last - first) / 60 if first is not None and last is not None else None
            ev.append(Evidence(day, name, r.get("roll_number_shown_in_this_video"), r.get("email"),
                               fnum(r.get("estimated_main_tile_minutes")), gap, "meetpresence", vid))
    for path in glob.glob(os.path.join(folder, "**", "MeetPresence-summary*.csv"), recursive=True):
        for r in read_csv(path):
            name = (r.get("participant_name") or "").strip()
            if not name:
                continue
            roll, email = r.get("roll_number_as_shown"), r.get("email")
            groups = [
                ("session_numbers_seen", None, None),
                ("other_session_numbers_with_sightings_at_least_5m_apart", None, need),
                ("session_numbers_with_at_least_5m_estimated_main_tile", need, None),
            ]
            for col, minutes, gap in groups:
                for n in re.findall(r"\d+", r.get(col) or ""):
                    day = num2date.get(int(n))
                    if day:
                        ev.append(Evidence(day, name, roll, email, minutes, gap,
                                           "meetpresence-summary", col))
                    else:
                        print(f"warn: summary session {n} for {name} has no per-video CSV", file=sys.stderr)
    return ev


def parse_talk_file(path, chat_file):
    """Yield (name, seconds, kind) from a talks transcript.md or chat.md."""
    last_t = None
    with open(path, encoding="utf-8") as f:
        for raw in f:
            quoted = raw.startswith(">")
            s = raw.lstrip("> ").rstrip()
            m = re.match(r"^(\d{1,2}):(\d{2}):(\d{2})\.\d+,", s)
            if m:
                h, mi, se = map(int, m.groups())
                last_t = h * 3600 + mi * 60 + se
                continue
            m = re.match(r"^\*\*([^*]{2,60})\*\*:\s*\[(\d{1,2}):(\d{2})(?::(\d{2}))?\]", s)
            if m:
                a, b, c = m.group(2), m.group(3), m.group(4)
                t = int(a) * 3600 + int(b) * 60 + int(c) if c else int(a) * 60 + int(b)
                yield m.group(1).strip(), t, "speaker"
                continue
            if last_t is not None and (quoted or chat_file):
                m = re.match(r"^((?:\d{2}(?:f|ds)\d{7}\s+)?[A-Za-z][A-Za-z .'\-]{1,60}?):\s", s, re.I)
                if m:
                    yield m.group(1).strip(), last_t, "chat"
                last_t = None


def load_talks(folder, sessions):
    ev = []
    for d in sorted(glob.glob(os.path.join(folder, "*"))):
        m = TALK_DIR_RE.match(os.path.basename(d))
        if not m or not os.path.isdir(d):
            continue
        day = m.group(1)
        sessions.setdefault(day, os.path.basename(d)[11:])
        times = defaultdict(list)
        for fname, chat_file in (("transcript.md", False), ("chat.md", True)):
            p = os.path.join(d, fname)
            if os.path.exists(p):
                for name, t, kind in parse_talk_file(p, chat_file):
                    times[(name, kind)].append(t)
        for (name, kind), ts in times.items():
            span = (max(ts) - min(ts)) / 60
            ev.append(Evidence(day, name, minutes=span, source=f"talks-{kind}",
                               note=f"{len(ts)} lines, {span:.1f} min span"))
    return ev


def load_extra(path, sessions):
    ev = []
    for r in read_csv(path):
        day, name = (r.get("session_date") or "").strip(), (r.get("name") or "").strip()
        if not day or not (name or r.get("email")):
            continue
        sessions.setdefault(day, r.get("session_title") or "")
        ev.append(Evidence(day, name or r["email"], r.get("roll"), r.get("email"),
                           fnum(r.get("minutes")), fnum(r.get("gap_minutes")),
                           r.get("source") or os.path.basename(path)))
    return ev


# ---------- identity merging ----------

class Groups:
    def __init__(self):
        self.parent, self.why = {}, []

    def find(self, x):
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a, b, rule):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra
            self.why.append((a, b, rule))


def merge_identities(evidence, aliases, staff=frozenset()):
    g = Groups()
    for e in evidence:
        key = "n:" + norm(e.name)
        g.find(key)
        if e.roll:
            g.union(key, "r:" + e.roll, "roll number")
        if e.email:
            g.union(key, "e:" + e.email, "email")
    for a in aliases:
        alias, canon = norm(a.get("alias")), norm(a.get("canonical"))
        if alias and canon:
            g.union("n:" + canon, "n:" + alias, "aliases.csv")
        email = (a.get("email") or "").strip().lower()
        if email:
            g.union("n:" + (canon or alias), "e:" + email, "aliases.csv email")

    names = sorted({k[2:] for k in g.parent if k.startswith("n:") and k[2:]})
    full = [n for n in names if len(n.split()) > 1]
    ambiguous = []
    for n in names:
        if len(n.split()) == 1 and n not in staff:
            cands = [f for f in full if any(len(t) >= 3 and similar(n, t) for t in f.split())]
            roots = {g.find("n:" + f) for f in cands}
            if len(roots) == 1:
                g.union("n:" + cands[0], "n:" + n, "first name / single name")
            elif len(roots) > 1:
                ambiguous.append((n, cands))
    singles = [n for n in names if len(n.split()) == 1]
    for i, a in enumerate(singles):
        for b in singles[i + 1:]:
            if similar(a, b) and not any(a == x for x, _ in ambiguous):
                g.union("n:" + a, "n:" + b, "close spelling")
    for i, a in enumerate(full):
        for b in full[i + 1:]:
            if similar(a, b, 0.92):
                g.union("n:" + a, "n:" + b, "close spelling (full name)")
    return g, ambiguous


# ---------- main ----------

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--meetpresence", action="append", default=[], help="MeetPresence output folder")
    ap.add_argument("--talks", action="append", default=[], help="clone of sanand0/talks")
    ap.add_argument("--extra", action="append", default=[], help="extra evidence CSV")
    ap.add_argument("--aliases", help="alias,canonical,email CSV")
    ap.add_argument("--since", default="2026-10-01")
    ap.add_argument("--until", default="2026-12-01")
    ap.add_argument("--min-sessions", type=int, default=15)
    ap.add_argument("--min-minutes", type=float, default=5)
    ap.add_argument("--expect", type=int, default=20, help="warn if the session count differs")
    ap.add_argument("--count", choices=["P", "L", "S"], default="L",
                    help="weakest level that counts a session (P strict, L likely, S any sighting)")
    ap.add_argument("--near", type=int, default=3, help="also report people this many sessions short")
    ap.add_argument("--keep-staff", action="store_true")
    ap.add_argument("--out", default="bridge-out")
    a = ap.parse_args()

    if not (a.meetpresence or a.talks or a.extra):
        a.meetpresence = [os.path.expanduser("~/Downloads")]
    sessions, ev = {}, []
    for d in a.meetpresence:
        ev += load_meetpresence(d, a.min_minutes, sessions)
    for d in a.talks:
        ev += load_talks(d, sessions)
    for p in a.extra:
        ev += load_extra(p, sessions)
    aliases = read_csv(a.aliases) if a.aliases else []

    days = sorted(d for d in sessions if a.since <= d <= a.until)
    ev = [e for e in ev if a.since <= e.session <= a.until and not UNKNOWN.match(e.name)]
    if len(days) != a.expect:
        print(f"warn: {len(days)} sessions in {a.since}..{a.until}, expected {a.expect}", file=sys.stderr)

    staff = {norm(s) for s in STAFF}
    g, ambiguous = merge_identities(ev, aliases, staff)
    people = defaultdict(lambda: {"names": set(), "emails": set(), "cells": defaultdict(list)})
    for e in ev:
        p = people[g.find("n:" + norm(e.name))]
        p["names"].add(e.name)
        if e.email:
            p["emails"].add(e.email)
        p["cells"][e.session].append(e)
    for a_row in aliases:
        email = (a_row.get("email") or "").strip().lower()
        key = "n:" + norm(a_row.get("canonical") or a_row.get("alias"))
        if email and g.find(key) in people:
            people[g.find(key)]["emails"].add(email)

    rows = []
    for root, p in people.items():
        is_staff = (any(norm(n) in staff or is_judge(n) for n in p["names"])
                    or any(e.roll in JUDGE_IDS for es in p["cells"].values() for e in es))
        if is_staff and not a.keep_staff:
            continue
        best = {d: max((e.level(a.min_minutes) for e in p["cells"].get(d, [])), key=LEVEL_RANK.get, default="")
                for d in days}
        need = LEVEL_RANK[a.count]
        display = max(p["names"], key=lambda n: (len(norm(n).split()), len(n)))
        rows.append({
            "person": display.title() if display.isupper() else display,
            "email": ";".join(sorted(p["emails"])),
            "counted": sum(LEVEL_RANK[v] >= need for v in best.values()),
            "proven_P": sum(v == "P" for v in best.values()),
            "likely_PL": sum(LEVEL_RANK[v] >= 2 for v in best.values()),
            "seen_any": sum(v != "" for v in best.values()),
            "staff": "yes" if is_staff else "",
            "names_merged": " | ".join(sorted(p["names"])),
            **{d: best[d] for d in days},
            "_p": p,
        })
    rows.sort(key=lambda r: (-r["counted"], -r["seen_any"], r["person"]))

    os.makedirs(a.out, exist_ok=True)
    head = ["person", "email", "counted", "proven_P", "likely_PL", "seen_any", "staff", "names_merged"] + days
    with open(os.path.join(a.out, "matrix.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(head)
        w.writerow(["(session)", "", "", "", "", "", "", ""] + [sessions[d] for d in days])
        for r in rows:
            w.writerow([r[h] for h in head])
    with open(os.path.join(a.out, "evidence.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["person", "email", "session_date", "session", "level", "minutes", "gap_minutes",
                    "source", "name_as_written", "note"])
        for r in rows:
            for d in days:
                for e in r["_p"]["cells"].get(d, []):
                    w.writerow([r["person"], r["email"], d, sessions[d], e.level(a.min_minutes),
                                "" if e.minutes is None else round(e.minutes, 2),
                                "" if e.gap is None else round(e.gap, 2), e.source, e.name, e.note])
    with open(os.path.join(a.out, "merges.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["key_a", "key_b", "rule"])
        w.writerows(g.why)
        for n, cands in ambiguous:
            w.writerow(["n:" + n, " / ".join(cands), "AMBIGUOUS - not merged, add to aliases.csv"])

    winners = [r for r in rows if r["counted"] >= a.min_sessions and not r["staff"]]
    emails = [r["email"].split(";")[0] for r in winners if r["email"]]
    with open(os.path.join(a.out, "answer.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(emails) + ("\n" if emails else ""))

    print(f"{len(days)} sessions, {len(ev)} sightings, {len(rows)} people "
          f"(counting level {a.count}+, need {a.min_sessions} sessions of {a.min_minutes:g}+ min)\n")
    print("Qualify:")
    for r in winners:
        print(f"  {r['counted']:>2}  {r['person']:<30} {r['email'] or 'NO EMAIL - add to aliases.csv'}")
    print("\nNear the cut-off:")
    for r in rows:
        if a.min_sessions - a.near <= r["counted"] < a.min_sessions:
            print(f"  {r['counted']:>2}  {r['person']:<30} (P={r['proven_P']} PL={r['likely_PL']} any={r['seen_any']})")
    if ambiguous:
        print("\nAmbiguous first names (not merged):")
        for n, cands in ambiguous:
            print(f"  {n}: {', '.join(cands)}")
    print(f"\nWrote {a.out}/answer.txt ({len(emails)} emails), matrix.csv, evidence.csv, merges.csv")


if __name__ == "__main__":
    main()
