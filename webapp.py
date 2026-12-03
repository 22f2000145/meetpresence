#!/usr/bin/env python3
"""MeetPresence web interface: paste a recording link, get the presence table.

Run:
    .venv/bin/python webapp.py --port 8765
"""

import argparse
import base64
import hmac
import io
import os
import json
import queue
import re
import threading
import time
import uuid
import zipfile
from contextlib import redirect_stdout
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from review import THRESHOLD_MINUTES, parse_source
from scan_link import (
    DETAILS_DEFAULT, PER_VIDEO_DEFAULT, SEED_DEFAULT, SUMMARY_DEFAULT, WORK_DEFAULT,
    build_record, clean_title, collection_urls, ensure_scan, list_collection, load_records, metadata,
    save_record, split_links, sweep_stale_media,
)
from session_report import MAIN_STATUS, QUALIFIED_COUNT, RESULT_FIELD, TIMES_SEEN, write_reports

MAX_QUEUE = 300
# When set, every page except /healthz asks for this password (HTTP Basic auth,
# any user name). start-web.sh sets it whenever a public tunnel is opened.
PASSWORD = os.environ.get("MEETPRESENCE_PASSWORD", "")
MAX_LINKS = 500
MAX_BODY = 512 * 1024
ALLOWED_YOUTUBE = {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be", "www.youtu.be"}
OVERVIEW_NAME = re.compile(r"^[A-Za-z0-9_-]{11}\.overview-\d+\.jpg$")
JOBS = {}
JOBS_LOCK = threading.Lock()
REPORT_LOCK = threading.Lock()
MAX_JOBS_KEPT = 200
WORK = queue.Queue()


class Job:
    def __init__(self, url):
        self.id = uuid.uuid4().hex[:10]
        self.url = url
        self.key = ""
        self.title = ""
        self.status = "queued"
        self.error = ""
        self.lines = []
        self.rows = []
        self.over = 0
        self.below = 0
        self.duration = 0
        self.created = time.time()
        self.started = None
        self.finished = None
        self.recordings = 0
        self.detail_rows = 0
        self.people = 0
        self.top = []

    def log(self, text):
        for line in str(text).splitlines():
            line = line.rstrip()
            if line:
                self.lines.append(line)
        self.lines = self.lines[-300:]

    def snapshot(self):
        elapsed = (self.finished or time.time()) - (self.started or self.created)
        return {
            "id": self.id, "url": self.url, "key": self.key, "title": self.title,
            "status": self.status, "error": self.error, "lines": self.lines,
            "rows": self.rows, "over": self.over, "below": self.below, "duration": self.duration,
            "threshold": THRESHOLD_MINUTES,
            "elapsed": round(elapsed, 1),
            "recordings": self.recordings, "detail_rows": self.detail_rows,
            "people": self.people, "top": self.top,
        }


class JobLog(io.TextIOBase):
    def __init__(self, job):
        self.job = job
        self.buffer = ""

    def write(self, text):
        self.buffer += text
        while "\n" in self.buffer:
            line, self.buffer = self.buffer.split("\n", 1)
            self.job.log(line)
        return len(text)

    def flush(self):
        if self.buffer:
            self.job.log(self.buffer)
            self.buffer = ""


def report_all():
    """Rebuild both CSVs. Returns (records, all detail rows, qualifying summary)."""
    with REPORT_LOCK:
        records = list(load_records(WORK_DEFAULT, SEED_DEFAULT, True).values())
        all_details, _, summary = write_reports(records, DETAILS_DEFAULT, SUMMARY_DEFAULT, per_video_dir=PER_VIDEO_DEFAULT)
    return records, all_details, summary


def row_view(row):
    return {
        "name": row.get("participant_name") or "(roll only)",
        "roll": row.get("roll_number_shown_in_this_video") or "",
        "minutes": row.get("estimated_main_tile_minutes") or "",
        "status": row.get("evidence_status") or "",
        "first": row.get("first_seen") or "",
        "last": row.get("last_seen") or "",
        "first_url": row.get("first_seen_url") or "",
        "last_url": row.get("last_seen_url") or "",
    }


def top_view(summary, limit=200):
    return [{
        "name": row["participant_name"],
        "minutes": row["total_estimated_main_tile_minutes_across_recordings"],
        "recordings": row["recordings_seen"],
        "result": row[RESULT_FIELD],
        "qualified": row[QUALIFIED_COUNT],
        "seen": row[TIMES_SEEN],
        "longest": row["longest_estimated_main_tile_minutes"],
    } for row in summary[:limit]]


def execute(job):
    job.status = "running"
    job.started = time.time()
    log = JobLog(job)
    try:
        source = parse_source(job.url, Path.cwd())
        job.key = source.key
        with redirect_stdout(log):
            print("Checking the recording details ...", flush=True)
            title, duration, upload_date = metadata(source)
            job.title = clean_title(title)
            print(f"Recording: {job.title}", flush=True)
            print("Downloading a temporary copy (deleted right after the scan) ...", flush=True)
            scan, duration = ensure_scan(source, WORK_DEFAULT, False, False, duration)
            job.duration = round(duration or 0)
            record = build_record(source, scan, job.title, duration or 0, [], upload_date)
            save_record(WORK_DEFAULT / "records", source, record)
            print("Building the cumulative tables ...", flush=True)
            records, details, summary = report_all()
        rows = [row for row in details if row["video_url"] == source.value]
        qualifying = [row for row in rows if row.get("evidence_status") == MAIN_STATUS]
        job.rows = [row_view(row) for row in qualifying]
        job.over = len(qualifying)
        job.below = sum(1 for row in rows if row.get("participant_name") or row.get("roll_number_shown_in_this_video")) - job.over
        job.recordings = len(records)
        job.detail_rows = len(details)
        job.people = len(summary)
        job.top = top_view(summary)
        job.status = "done"
        job.log(
            f"Scanned {job.duration // 60} min of recording; {job.over} person(s) at or over "
            f"{THRESHOLD_MINUTES} minutes (only they go into the CSVs)."
        )
    except Exception as exc:
        job.status = "error"
        job.error = str(exc)
        job.log(f"Error: {exc}")
    finally:
        job.finished = time.time()
        log.flush()


def worker():
    while True:
        job = WORK.get()
        try:
            execute(job)
        except Exception as exc:  # never let the worker die
            job.status = "error"
            job.error = str(exc)
            job.finished = time.time()
        finally:
            WORK.task_done()


def add_job(url):
    """Queue a link, or return the job already queued/running for it."""
    with JOBS_LOCK:
        for job in JOBS.values():
            if job.url == url and job.status in {"queued", "running"}:
                return job, False
        if WORK.qsize() >= MAX_QUEUE:
            return None, False
        if len(JOBS) >= MAX_JOBS_KEPT:
            finished = sorted(
                (job for job in JOBS.values() if job.status in {"done", "error"}), key=lambda job: job.created,
            )
            for job in finished[:len(JOBS) - MAX_JOBS_KEPT + 1]:
                del JOBS[job.id]
        job = Job(url)
        JOBS[job.id] = job
        WORK.put(job)
        return job, True


def youtube_link(value):
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or (parsed.hostname or "").lower() not in ALLOWED_YOUTUBE:
        raise ValueError("not a YouTube link")
    return parse_source(value, Path.cwd())


def saved_record(key):
    try:
        return json.loads((WORK_DEFAULT / "records" / f"{key}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def find_videos(text):
    """Expand pasted links and channel/playlist links into a list of videos."""
    from session_report import session_date

    videos, errors, collection = {}, [], False
    links = split_links(text)
    if len(links) > MAX_LINKS:
        errors.append(f"only the first {MAX_LINKS} links were read")
        links = links[:MAX_LINKS]
    for value in links:
        try:
            if collection_urls(value) is not None:
                collection = True
                for item in list_collection(value):
                    videos.setdefault(item["id"], item)
                continue
            source = youtube_link(value)
            videos.setdefault(source.key, {"id": source.key, "url": source.value, "title": "", "date": ""})
        except (ValueError, RuntimeError) as exc:
            errors.append(f"{value}: {exc}")
    for video in videos.values():
        record = saved_record(video["id"])
        video["scanned"] = record is not None
        if record and not video["title"]:
            video["title"] = record.get("video_title") or ""
            video["date"] = session_date(record)
    return list(videos.values()), errors, collection


def batch_view(job):
    data = job.snapshot()
    if job.status != "running":
        data["lines"] = []
    else:
        data["lines"] = data["lines"][-12:]
    return data


def per_video_zip():
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        with REPORT_LOCK:
            for path in sorted(PER_VIDEO_DEFAULT.glob("*.csv")):
                archive.write(path, f"MeetPresence-per-video/{path.name}")
            for path in (SUMMARY_DEFAULT, DETAILS_DEFAULT):
                if path.is_file():
                    archive.write(path, path.name)
    return buffer.getvalue()


def latest_jobs(limit=8):
    with JOBS_LOCK:
        jobs = sorted(JOBS.values(), key=lambda item: item.created, reverse=True)[:limit]
        return [{
            "id": job.id, "url": job.url, "title": job.title, "status": job.status,
            "key": job.key, "over": job.over, "created": int(job.created),
        } for job in jobs]


PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>MeetPresence</title>
<style>
  :root {
    --bg: #0e1116; --panel: #161b22; --line: #262d38; --text: #e6edf3;
    --muted: #8b949e; --accent: #3fb950; --accent-soft: #16351f;
    --warn: #d29922; --warn-soft: #33260a; --bad: #f85149; --blue: #58a6ff;
  }
  * { box-sizing: border-box; }
  body { margin: 0; background: var(--bg); color: var(--text);
         font: 15px/1.55 ui-sans-serif, system-ui, -apple-system, "Segoe UI", sans-serif; }
  a { color: var(--blue); text-decoration: none; }
  .wrap { max-width: 1060px; margin: 0 auto; padding: 28px 20px 60px; }
  header { display: flex; align-items: center; gap: 12px; margin-bottom: 6px; }
  .logo { width: 38px; height: 38px; border-radius: 11px; background: var(--accent);
          color: #08130b; display: grid; place-items: center; font-weight: 800; font-size: 19px; }
  h1 { font-size: 25px; margin: 0; letter-spacing: -0.4px; }
  .sub { color: var(--muted); margin: 0 0 22px; }
  .card { background: var(--panel); border: 1px solid var(--line); border-radius: 14px;
          padding: 18px; margin-bottom: 16px; }
  form { display: flex; gap: 10px; flex-wrap: wrap; }
  input[type=url] { flex: 1 1 420px; min-width: 240px; background: #0b0f14; color: var(--text);
        border: 1px solid #30363d; border-radius: 10px; padding: 12px 14px; font-size: 15px; }
  input[type=url]:focus { outline: 2px solid #2f6f3a; border-color: var(--accent); }
  button { background: var(--accent); color: #06130a; border: 0; border-radius: 10px;
           padding: 12px 20px; font-size: 15px; font-weight: 700; cursor: pointer; }
  button:disabled { opacity: .55; cursor: not-allowed; }
  .hint { color: var(--muted); font-size: 13px; margin: 10px 2px 0; }
  .status { display: flex; gap: 10px; align-items: center; color: var(--muted); font-size: 14px; }
  .spin { width: 15px; height: 15px; border: 2px solid #2d333b; border-top-color: var(--accent);
          border-radius: 50%; animation: spin .8s linear infinite; }
  @keyframes spin { to { transform: rotate(360deg); } }
  .bar { height: 5px; background: #21262d; border-radius: 5px; overflow: hidden; margin: 12px 0 4px; }
  .bar > i { display: block; height: 100%; width: 35%; background: var(--accent);
             border-radius: 5px; animation: slide 1.4s ease-in-out infinite; }
  @keyframes slide { 0% { margin-left: -35%; } 100% { margin-left: 100%; } }
  .log { background: #0b0f14; border: 1px solid var(--line); border-radius: 9px; margin-top: 12px;
         padding: 10px 12px; max-height: 170px; overflow: auto; color: #9da7b3;
         font: 12.5px/1.6 ui-monospace, SFMono-Regular, Menlo, monospace; white-space: pre-wrap; }
  table { width: 100%; border-collapse: collapse; font-size: 14px; }
  th { text-align: left; color: var(--muted); font-weight: 600; font-size: 12px;
       text-transform: uppercase; letter-spacing: .05em; padding: 8px 10px; border-bottom: 1px solid var(--line); }
  td { padding: 9px 10px; border-bottom: 1px solid #1d232c; vertical-align: top; }
  tr:last-child td { border-bottom: 0; }
  .num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
  .badge { display: inline-block; padding: 2px 8px; border-radius: 99px; font-size: 12px; font-weight: 600; }
  .yes { background: var(--accent-soft); color: var(--accent); }
  .partial { background: var(--warn-soft); color: var(--warn); }
  .no { background: #21262d; color: var(--muted); }
  .rowline { display: flex; gap: 14px; flex-wrap: wrap; align-items: baseline; }
  .big { font-size: 20px; font-weight: 700; }
  h2 { font-size: 16px; margin: 0 0 12px; }
  .split { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
  @media (max-width: 800px) { .split { grid-template-columns: 1fr; } }
  .dl { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 10px; }
  .dl a { border: 1px solid #30363d; border-radius: 9px; padding: 8px 12px; font-size: 13.5px; color: var(--text); }
  .dl a:hover { border-color: var(--accent); }
  .muted { color: var(--muted); }
  .thumbs { display: flex; gap: 8px; overflow-x: auto; padding: 4px 0 6px; }
  .thumbs img { width: 240px; border: 1px solid var(--line); border-radius: 8px; }
  .empty { color: var(--muted); padding: 14px 2px; }
  .pill { font-size: 12px; color: var(--muted); border: 1px solid var(--line); border-radius: 99px; padding: 3px 9px; }
  .err { color: var(--bad); }
  textarea { flex: 1 1 100%; min-height: 96px; background: #0b0f14; color: var(--text); resize: vertical;
        border: 1px solid #30363d; border-radius: 10px; padding: 12px 14px; font: 14px/1.5 ui-monospace, Menlo, monospace; }
  textarea:focus { outline: 2px solid #2f6f3a; border-color: var(--accent); }
  .filters { display: flex; gap: 12px; flex-wrap: wrap; align-items: center; margin-bottom: 10px; color: var(--muted); font-size: 13.5px; }
  .filters input { background: #0b0f14; color: var(--text); border: 1px solid #30363d; border-radius: 8px; padding: 6px 8px; margin-left: 4px; }
  button.ghost { background: transparent; color: var(--text); border: 1px solid #30363d; padding: 7px 12px; font-size: 13.5px; font-weight: 600; }
  .scroll { max-height: 420px; overflow: auto; }
  input[type=checkbox] { width: 16px; height: 16px; accent-color: var(--accent); }
  footer { color: var(--muted); font-size: 12.5px; margin-top: 26px; border-top: 1px solid var(--line); padding-top: 14px; }
</style>
</head>
<body>
<div class="wrap">
  <header><div class="logo">M</div><div><h1>MeetPresence</h1></div></header>
  <p class="sub">Paste recording links or a whole channel. See who was on the main speaker tile for __T__+ minutes.</p>

  <div class="card">
    <form id="find-form">
      <textarea id="links" rows="4" required spellcheck="false"
        placeholder="Paste one or many YouTube links (one per line, or separated by spaces) &#10;or a channel / playlist link, e.g. https://www.youtube.com/@channel"></textarea>
      <button id="find" type="submit">Find videos</button>
    </form>
    <p class="hint">Videos are downloaded one at a time, temporarily, and deleted right after each scan. Only the results stay.
      Videos already scanned are reused without downloading.</p>
    <p class="err" id="find-error"></p>
  </div>

  <div class="card" id="picker" style="display:none">
    <div class="rowline" style="justify-content:space-between">
      <h2 id="picker-title">Videos found</h2>
      <span class="pill" id="picker-count"></span>
    </div>
    <div class="filters">
      <label>On or after <input type="date" id="since"></label>
      <label>Title contains <input type="text" id="match" placeholder="e.g. TDS" spellcheck="false"></label>
      <button type="button" class="ghost" id="all">Select all shown</button>
      <button type="button" class="ghost" id="none">Clear</button>
    </div>
    <div class="scroll"><table><thead><tr><th></th><th>Date</th><th>Title</th><th></th></tr></thead>
      <tbody id="picker-body"></tbody></table></div>
    <div class="rowline" style="margin-top:12px"><button id="scan" type="button">Scan selected</button>
      <span class="muted" id="picker-hint"></span></div>
  </div>

  <div class="card" id="batch" style="display:none">
    <div class="rowline" style="justify-content:space-between">
      <h2 id="batch-title">Scanning</h2>
      <span class="pill" id="batch-meta"></span>
    </div>
    <div class="bar" id="batch-bar"><i></i></div>
    <div class="scroll"><table><thead><tr><th>#</th><th>Video</th><th>Status</th><th>People &ge; __T__ min</th></tr></thead>
      <tbody id="batch-body"></tbody></table></div>
    <div class="log" id="log"></div>
    <div class="dl">
      <a href="/files/summary" download>Summary CSV</a>
      <a href="/files/details" download>Details CSV</a>
      <a href="/files/per-video.zip" download>Per-video CSVs (zip)</a>
    </div>
  </div>

  <div class="split">
    <div class="card">
      <h2>People present __T__+ min (all videos)</h2>
      <table><thead><tr><th>Person</th><th class="num">Videos seen<br>(any time)</th><th class="num">Videos<br>__T__+ min</th><th class="num">Total<br>minutes</th></tr></thead>
        <tbody id="top-body"><tr><td colspan="4" class="empty">Loading ...</td></tr></tbody></table>
      <div class="dl">
        <a href="/files/details" download>Details CSV</a>
        <a href="/files/summary" download>Summary CSV</a>
      </div>
    </div>
    <div class="card">
      <h2>Recent scans</h2>
      <table><thead><tr><th>Recording</th><th>Status</th></tr></thead>
        <tbody id="recent-body"><tr><td colspan="2" class="empty">None yet in this session.</td></tr></tbody></table>
    </div>
  </div>

  <footer>
    Estimates come from reading the name tile on sampled frames, not from attendance logs.
    Two sightings far apart do not prove continuous presence. Check the overview images when a name matters.
  </footer>
</div>

<script>
const $ = (id) => document.getElementById(id);
const T = __T__;
let found = [];
let poll = null;

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}
function minutes(value) { return value === "" || value == null ? "–" : Number(value).toFixed(2); }
function niceDate(d) { return d && d.length === 8 ? d.slice(0, 4) + "-" + d.slice(4, 6) + "-" + d.slice(6) : ""; }
async function postJSON(url, body) {
  const response = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  let data = {};
  try { data = await response.json(); } catch (e) { /* not JSON */ }
  if (!response.ok) throw new Error(data.error || ("Request failed (" + response.status + ")"));
  return data;
}

async function loadTop() {
  try {
    const data = await (await fetch("/api/overview")).json();
    $("top-body").innerHTML = data.top.length ? data.top.map((row) => `
      <tr><td>${esc(row.name)}</td><td class="num">${esc(row.seen)}</td>
      <td class="num">${esc(row.qualified)}</td><td class="num">${minutes(row.minutes)}</td></tr>`).join("") :
      '<tr><td colspan="4" class="empty">Nobody at or over ' + T + ' minutes yet.</td></tr>';
    const recent = await (await fetch("/api/jobs")).json();
    $("recent-body").innerHTML = recent.jobs.length ? recent.jobs.map((job) => `
      <tr><td><a href="${esc(job.url)}" target="_blank" rel="noopener">${esc(job.title || job.key || "Recording")}</a></td>
      <td>${statusBadge(job.status)}</td></tr>`).join("") :
      '<tr><td colspan="2" class="empty">None yet in this session.</td></tr>';
  } catch (e) { /* keep previous view */ }
}

function statusBadge(status) {
  if (status === "done") return '<span class="badge yes">done</span>';
  if (status === "error") return '<span class="badge no err">failed</span>';
  if (status === "running") return '<span class="badge partial">scanning</span>';
  return '<span class="badge no">queued</span>';
}

function visible() {
  const since = ($("since").value || "").replaceAll("-", "");
  const match = $("match").value.trim().toLowerCase();
  return found.filter((v) => (!match || v.title.toLowerCase().includes(match)) && (!since || !v.date || v.date >= since));
}

function renderPicker() {
  const shown = visible();
  $("picker-body").innerHTML = shown.length ? shown.map((v) => `
    <tr><td><input type="checkbox" data-id="${esc(v.id)}" ${v.checked ? "checked" : ""}></td>
    <td style="white-space:nowrap">${esc(niceDate(v.date)) || '<span class="muted">–</span>'}</td>
    <td><a href="${esc(v.url)}" target="_blank" rel="noopener">${esc(v.title || v.id)}</a></td>
    <td>${v.scanned ? '<span class="pill">already scanned</span>' : ""}</td></tr>`).join("") :
    '<tr><td colspan="4" class="empty">No video matches these filters.</td></tr>';
  updateCounts();
}

function updateCounts() {
  const shown = visible();
  const shownIds = new Set(shown.map((v) => v.id));
  const chosen = found.filter((v) => v.checked && shownIds.has(v.id)).length;
  $("picker-count").textContent = found.length + " found · " + shown.length + " shown · " + chosen + " selected";
  $("scan").textContent = "Scan " + chosen + " selected";
  $("scan").disabled = chosen === 0;
  $("picker-hint").textContent = chosen > 1 ? "They run one after another; you can leave this page open." : "";
}

$("picker-body").addEventListener("change", (event) => {
  const box = event.target.closest("input[type=checkbox]");
  if (!box) return;
  const video = found.find((v) => v.id === box.dataset.id);
  if (video) video.checked = box.checked;
  updateCounts();   // don't redraw the list: keeps the scroll position
});
$("since").addEventListener("input", renderPicker);
$("match").addEventListener("input", renderPicker);
$("all").addEventListener("click", () => { visible().forEach((v) => v.checked = true); renderPicker(); });
$("none").addEventListener("click", () => { found.forEach((v) => v.checked = false); renderPicker(); });

$("find-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("find-error").textContent = "";
  $("find").disabled = true;
  $("find").textContent = "Finding ...";
  try {
    const data = await postJSON("/api/find", { text: $("links").value });
    found = data.videos.map((v) => ({ ...v, checked: true }));
    if (data.errors.length) $("find-error").textContent = "Skipped: " + data.errors.join(" · ");
    if (!found.length) throw new Error(data.errors.length ? "No usable video found." : "Paste at least one YouTube link.");
    if (!data.collection) {
      await startScan(found.map((v) => v.url));   // plain links: no need to pick
    } else {
      $("picker-title").textContent = "Videos found (" + found.length + ")";
      $("picker").style.display = "block";
      renderPicker();
      $("picker").scrollIntoView({ behavior: "smooth" });
    }
  } catch (error) {
    $("find-error").textContent = error.message;
  } finally {
    $("find").disabled = false;
    $("find").textContent = "Find videos";
  }
});

$("scan").addEventListener("click", async () => {
  const shownIds = new Set(visible().map((v) => v.id));
  const urls = found.filter((v) => v.checked && shownIds.has(v.id)).map((v) => v.url);
  $("scan").disabled = true;
  try {
    await startScan(urls);
    $("picker").style.display = "none";
  } catch (error) {
    $("find-error").textContent = error.message;
    $("scan").disabled = false;
  }
});

async function startScan(urls) {
  const data = await postJSON("/api/scan", { urls });
  if (data.errors && data.errors.length) $("find-error").textContent = "Skipped: " + data.errors.join(" · ");
  const ids = data.jobs.map((job) => job.id);
  if (!ids.length) throw new Error("Nothing was queued.");
  $("batch").style.display = "block";
  $("batch").scrollIntoView({ behavior: "smooth" });
  clearInterval(poll);
  const tick = async () => {
    try {
      const jobs = (await (await fetch("/api/batch?ids=" + ids.join(","))).json()).jobs;
      renderBatch(jobs);
      if (jobs.every((job) => job.status === "done" || job.status === "error")) {
        clearInterval(poll); poll = null; loadTop();
      }
    } catch (e) { /* retry on the next tick */ }
  };
  poll = setInterval(tick, 2000);
  tick();
}

function renderBatch(jobs) {
  const finished = jobs.filter((job) => job.status === "done" || job.status === "error").length;
  const failed = jobs.filter((job) => job.status === "error").length;
  const all = finished === jobs.length;
  $("batch-title").textContent = all ? "Finished" : "Scanning " + (finished + 1 > jobs.length ? jobs.length : finished + 1) + " of " + jobs.length;
  $("batch-meta").textContent = finished + "/" + jobs.length + " done" + (failed ? " · " + failed + " failed" : "");
  $("batch-bar").style.display = all ? "none" : "block";
  $("batch-body").innerHTML = jobs.map((job, i) => `
    <tr><td class="num">${i + 1}</td>
    <td><a href="${esc(job.url)}" target="_blank" rel="noopener">${esc(job.title || job.key || job.url)}</a></td>
    <td>${statusBadge(job.status)}${job.status === "error" ? '<div class="err" style="font-size:12.5px">' + esc(job.error) + "</div>" : ""}</td>
    <td>${job.status === "done" ? (job.rows.length ? job.rows.map((row) => esc(row.name) + ' <span class="muted">' + minutes(row.minutes) + "</span>").join("<br>") : '<span class="muted">nobody</span>') : ""}</td></tr>`).join("");
  const running = jobs.find((job) => job.status === "running");
  $("log").style.display = running ? "block" : "none";
  if (running) { $("log").textContent = running.lines.join("\\n"); $("log").scrollTop = $("log").scrollHeight; }
}

loadTop();
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    server_version = "MeetPresence/1.0"

    def log_message(self, fmt, *args):
        pass

    def authorized(self):
        if not PASSWORD or urlparse(self.path).path == "/healthz":
            return True
        header = self.headers.get("Authorization") or ""
        if header.startswith("Basic "):
            try:
                _, _, given = base64.b64decode(header[6:]).decode("utf-8").partition(":")
            except (ValueError, UnicodeDecodeError):
                given = ""
            if hmac.compare_digest(given.encode(), PASSWORD.encode()):
                return True
        body = b"Password required"
        self.send_response(HTTPStatus.UNAUTHORIZED)
        self.send_header("WWW-Authenticate", 'Basic realm="MeetPresence", charset="UTF-8"')
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        return False

    def send_json(self, payload, status=HTTPStatus.OK):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_file(self, path, content_type):
        try:
            data = path.read_bytes()
        except OSError:
            self.send_json({"error": "File not found"}, HTTPStatus.NOT_FOUND)
            return
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        if content_type.startswith("text/csv"):
            self.send_header("Content-Disposition", f'attachment; filename="{path.name}"')
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self.authorized():
            return
        path = urlparse(self.path).path
        if path == "/":
            body = PAGE.replace("__T__", str(THRESHOLD_MINUTES)).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/healthz":
            self.send_json({"ok": True})
            return
        if path == "/api/overview":
            try:
                records, details, summary = report_all()
            except Exception as exc:
                self.send_json({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)
                return
            self.send_json({
                "recordings": len(records), "detail_rows": len(details),
                "people": len(summary), "top": top_view(summary),
            })
            return
        if path == "/api/jobs":
            self.send_json({"jobs": latest_jobs()})
            return
        if path.startswith("/api/jobs/"):
            job_id = path.rsplit("/", 1)[-1]
            with JOBS_LOCK:
                job = JOBS.get(job_id)
            if not job:
                self.send_json({"error": "Unknown scan"}, HTTPStatus.NOT_FOUND)
                return
            payload = job.snapshot()
            payload["overviews"] = [
                f"/overview/{p.name}"
                for p in sorted((WORK_DEFAULT / "scans").glob(f"{job.key}.overview-*.jpg"))
            ] if job.key else []
            self.send_json(payload)
            return
        if path == "/files/details":
            self.send_file(DETAILS_DEFAULT, "text/csv; charset=utf-8")
            return
        if path == "/files/summary":
            self.send_file(SUMMARY_DEFAULT, "text/csv; charset=utf-8")
            return
        if path == "/files/per-video.zip":
            data = per_video_zip()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Disposition", 'attachment; filename="MeetPresence-per-video.zip"')
            self.end_headers()
            self.wfile.write(data)
            return
        if path == "/api/batch":
            ids = parse_qs(urlparse(self.path).query).get("ids", [""])[0].split(",")[:MAX_QUEUE]
            with JOBS_LOCK:
                jobs = [JOBS[job_id] for job_id in ids if job_id in JOBS]
            self.send_json({"jobs": [batch_view(job) for job in jobs]})
            return
        if path.startswith("/overview/"):
            name = path.rsplit("/", 1)[-1]
            if not OVERVIEW_NAME.fullmatch(name):
                self.send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
                return
            self.send_file(WORK_DEFAULT / "scans" / name, "image/jpeg")
            return
        self.send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

    def read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_BODY:
            raise ValueError("empty or oversized request")
        payload = json.loads(self.rfile.read(length))
        if not isinstance(payload, dict):
            raise ValueError("send a JSON object")
        return payload

    def do_POST(self):
        if not self.authorized():
            return
        path = urlparse(self.path).path
        if path not in {"/api/scan", "/api/find"}:
            self.send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
            return
        try:
            payload = self.read_json()
        except (ValueError, UnicodeDecodeError) as exc:
            self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return

        if path == "/api/find":
            try:
                videos, errors, collection = find_videos(str(payload.get("text", "")))
            except Exception as exc:  # a listing problem must not kill the request
                self.send_json({"error": str(exc)}, HTTPStatus.BAD_GATEWAY)
                return
            self.send_json({"videos": videos, "errors": errors, "collection": collection})
            return

        # /api/scan accepts {"url": "..."}, {"urls": [...]} or {"text": "..."}
        values = payload.get("urls")
        if not isinstance(values, list):
            values = split_links(str(payload.get("text") or payload.get("url") or ""))
        values = [str(value).strip() for value in values if str(value).strip()][:MAX_LINKS]
        jobs, errors = [], []
        for value in values:
            try:
                source = youtube_link(value)
            except ValueError as exc:
                errors.append(f"{value}: {exc}")
                continue
            job, _ = add_job(source.value)
            if job is None:
                errors.append(f"{value}: the scanner queue is full")
                continue
            if all(existing.id != job.id for existing in jobs):
                jobs.append(job)
        if not jobs:
            self.send_json({"error": "; ".join(errors) or "paste a YouTube video link"}, HTTPStatus.BAD_REQUEST)
            return
        self.send_json({
            "id": jobs[0].id, "url": jobs[0].url,
            "jobs": [{"id": job.id, "url": job.url} for job in jobs], "errors": errors,
        }, HTTPStatus.ACCEPTED)


def main():
    parser = argparse.ArgumentParser(description="MeetPresence web interface")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    WORK_DEFAULT.mkdir(parents=True, exist_ok=True)
    (WORK_DEFAULT / "records").mkdir(parents=True, exist_ok=True)
    # Nothing is scanning yet, so any temporary video here is a leftover from a crash.
    if sweep_stale_media(WORK_DEFAULT, older_than=0):
        print("Removed temporary videos left by an earlier interrupted run")
    try:
        records, details, summary = report_all()
        print(f"Meeting records: {len(records)} recordings; {len(summary)} people at or over {THRESHOLD_MINUTES} minutes")
    except Exception as exc:
        print(f"warning: could not rebuild the tables at startup: {exc}")

    threading.Thread(target=worker, daemon=True).start()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"MeetPresence running at http://{args.host}:{args.port}"
          + (" (password protected)" if PASSWORD else ""))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
