#!/usr/bin/env python3
"""MeetPresence web interface: paste a recording link, get the presence table.

Run:
    .venv/bin/python webapp.py --port 8765
"""

import argparse
import io
import json
import queue
import re
import threading
import time
import uuid
from contextlib import redirect_stdout
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from review import parse_source, timestamp, write_csv
from scan_link import (
    DETAILS_DEFAULT, SEED_DEFAULT, SUMMARY_DEFAULT, WORK_DEFAULT,
    build_record, clean_title, ensure_scan, load_records, metadata,
)
from session_report import DETAIL_FIELDS, SUMMARY_FIELDS, build_report

MAX_QUEUE = 12
ALLOWED_YOUTUBE = {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be", "www.youtu.be"}
OVERVIEW_NAME = re.compile(r"^[A-Za-z0-9_-]{11}\.overview-\d+\.jpg$")
JOBS = {}
JOBS_LOCK = threading.Lock()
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
            "rows": self.rows, "over": self.over, "duration": self.duration,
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
    records = load_records(WORK_DEFAULT, SEED_DEFAULT, True)
    if not records:
        return [], [], []
    details, summary = build_report(list(records.values()))
    DETAILS_DEFAULT.parent.mkdir(parents=True, exist_ok=True)
    write_csv(DETAILS_DEFAULT, DETAIL_FIELDS, details)
    write_csv(SUMMARY_DEFAULT, SUMMARY_FIELDS, summary)
    return list(records.values()), details, summary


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


def top_view(summary, limit=12):
    return [{
        "name": row["participant_name"],
        "minutes": row["total_estimated_main_tile_minutes_across_recordings"],
        "recordings": row["recordings_seen"],
        "result": row["fifteen_minute_result"],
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
            title, duration = metadata(source)
            job.title = clean_title(title)
            print(f"Recording: {job.title}", flush=True)
            print("Downloading a temporary copy (deleted right after the scan) ...", flush=True)
            scan, duration = ensure_scan(source, WORK_DEFAULT, False, False, duration)
        job.duration = round(duration or 0)
        record = build_record(source, scan, job.title, duration or 0, [])
        folder = WORK_DEFAULT / "records"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{source.key}.json").write_text(
            json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
        )
        job.log("Building the cumulative tables ...")
        records, details, summary = report_all()
        rows = [row for row in details if row["video_url"] == source.value]
        job.rows = [row_view(row) for row in rows]
        job.over = sum(1 for row in rows if row.get("evidence_status") == "estimated_main_tile_at_least_15m")
        job.recordings = len(records)
        job.detail_rows = len(details)
        job.people = len(summary)
        job.top = top_view(summary)
        job.status = "done"
        job.log(f"Scanned {job.duration // 60} min of recording; {job.over} person(s) at or over 15 minutes.")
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
  footer { color: var(--muted); font-size: 12.5px; margin-top: 26px; border-top: 1px solid var(--line); padding-top: 14px; }
</style>
</head>
<body>
<div class="wrap">
  <header><div class="logo">M</div><div><h1>MeetPresence</h1></div></header>
  <p class="sub">Paste a recording link. See who was visibly on the main speaker tile and for how long.</p>

  <div class="card">
    <form id="scan-form">
      <input id="url" type="url" required placeholder="https://youtu.be/VIDEOID"
             autocomplete="off" spellcheck="false">
      <button id="go" type="submit">Scan recording</button>
    </form>
    <p class="hint">The video is downloaded temporarily and deleted right after the scan. Only the results stay.</p>
    <div id="progress" style="display:none;margin-top:14px">
      <div class="bar"><i></i></div>
      <div class="status"><span class="spin"></span><span id="status-text">Starting ...</span></div>
      <div class="log" id="log"></div>
    </div>
  </div>

  <div class="card" id="result-card" style="display:none">
    <div class="rowline" style="justify-content:space-between">
      <h2 id="result-title">Result</h2>
      <span class="pill" id="result-meta"></span>
    </div>
    <div id="result-body"></div>
    <div class="thumbs" id="thumbs"></div>
    <div class="dl">
      <a href="/files/details" download>Download details CSV</a>
      <a href="/files/summary" download>Download summary CSV</a>
    </div>
  </div>

  <div class="split">
    <div class="card">
      <h2>Top presence so far</h2>
      <table><thead><tr><th>Person</th><th class="num">Minutes</th><th>15-min result</th></tr></thead>
        <tbody id="top-body"><tr><td colspan="3" class="empty">Loading ...</td></tr></tbody></table>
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
let poll = null;

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}
function minutes(value) { return value === "" || value == null ? "–" : Number(value).toFixed(2); }
function badge(status) {
  if (status === "estimated_main_tile_at_least_15m") return '<span class="badge yes">15+ min</span>';
  if (status === "sightings_at_least_15m_apart_only") return '<span class="badge partial">far-apart sightings</span>';
  return '<span class="badge no">below 15</span>';
}
function outcome(text) {
  if (!text) return '<span class="badge no">–</span>';
  if (text.startsWith("yes_15m_in_one")) return '<span class="badge yes">yes, in one</span>';
  if (text.startsWith("yes_15m_cumulative")) return '<span class="badge partial">cumulative only</span>';
  if (text.startsWith("not_proven")) return '<span class="badge partial">not proven</span>';
  return '<span class="badge no">no</span>';
}

async function loadTop() {
  try {
    const r = await fetch("/api/overview");
    const data = await r.json();
    $("top-body").innerHTML = data.top.length ? data.top.map((row) => `
      <tr><td>${esc(row.name)}</td><td class="num">${minutes(row.minutes)}</td>
      <td>${outcome(row.result)}</td></tr>`).join("") :
      '<tr><td colspan="3" class="empty">No recordings yet.</td></tr>';
    if (data.top.length) {
      $("result-meta") && null;
    }
    const recent = await (await fetch("/api/jobs")).json();
    $("recent-body").innerHTML = recent.jobs.length ? recent.jobs.map((job) => `
      <tr><td><a href="${esc(job.url)}" target="_blank" rel="noopener">${esc(job.title || job.key || "Recording")}</a></td>
      <td>${job.status === "done" ? '<span class="badge yes">done</span>' :
            job.status === "error" ? '<span class="badge no err">failed</span>' :
            '<span class="badge partial">' + esc(job.status) + '</span>'}</td></tr>`).join("") :
      '<tr><td colspan="2" class="empty">None yet in this session.</td></tr>';
  } catch (e) { /* keep previous view */ }
}

function renderJob(job) {
  $("status-text").textContent = job.status === "running"
    ? (job.title ? "Scanning " + job.title + " (" + job.elapsed + "s)" : "Preparing ... (" + job.elapsed + "s)")
    : job.status === "queued" ? "Waiting for the scanner ..." : "Finishing ...";
  $("log").textContent = job.lines.join("\\n");
  $("log").scrollTop = $("log").scrollHeight;
}

function finishJob(job) {
  clearInterval(poll); poll = null;
  $("go").disabled = false;
  $("progress").style.display = "none";
  $("result-card").style.display = "block";
  $("result-title").textContent = job.title || job.key || "Result";
  if (job.status === "error") {
    $("result-body").innerHTML = '<p class="err">' + esc(job.error) + "</p>";
    $("thumbs").innerHTML = "";
    loadTop();
    return;
  }
  const n = job.rows.filter((row) => row.name && row.name !== "(roll only)").length;
  $("result-meta").textContent = job.over + " at/over 15 min · " + job.recordings + " recordings · " + job.people + " people/rolls";
  $("result-body").innerHTML = job.rows.length ? `
    <p class="big">${job.over} person${job.over === 1 ? "" : "s"} at or over 15 minutes in this recording</p>
    <table><thead><tr><th>Name</th><th>Roll</th><th class="num">Min</th><th>First</th><th>Last</th><th>Evidence</th></tr></thead>
    <tbody>${job.rows.map((row) => `<tr>
      <td>${esc(row.name)} ${row.first_url ? `<a href="${esc(row.last_url)}" target="_blank" rel="noopener" title="Jump to last sighting">↗</a>` : ""}</td>
      <td>${esc(row.roll) || '<span class="muted">–</span>'}</td>
      <td class="num">${minutes(row.minutes)}</td><td>${esc(row.first) || "–"}</td>
      <td>${esc(row.last) || "–"}</td><td>${badge(row.status)}</td></tr>`).join("")}</tbody></table>`
    : '<p class="empty">No readable non-judge name was found in this recording.</p>';
  $("thumbs").innerHTML = (job.overviews || []).map((src) =>
    `<a href="${esc(src)}" target="_blank" rel="noopener"><img src="${esc(src)}" alt="Overview contact sheet"></a>`).join("");
  loadTop();
}

$("scan-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const url = $("url").value.trim();
  if (!url) return;
  $("go").disabled = true;
  $("result-card").style.display = "none";
  $("progress").style.display = "block";
  $("status-text").textContent = "Submitting ...";
  $("log").textContent = "";
  let job;
  try {
    const response = await fetch("/api/scan", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url })
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Could not start the scan");
    job = data;
  } catch (error) {
    $("go").disabled = false;
    $("progress").style.display = "none";
    $("result-card").style.display = "block";
    $("result-title").textContent = "Could not start";
    $("result-body").innerHTML = '<p class="err">' + esc(error.message) + "</p>";
    return;
  }
  const id = job.id;
  poll = setInterval(async () => {
    try {
      const response = await fetch("/api/jobs/" + id);
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || "Lost the job");
      renderJob(data);
      if (data.status === "done" || data.status === "error") finishJob(data);
    } catch (error) {
      clearInterval(poll); poll = null;
      $("go").disabled = false;
      $("progress").style.display = "none";
      $("result-title").textContent = "Scan failed";
      $("result-body").innerHTML = '<p class="err">' + esc(error.message) + "</p>";
    }
  }, 1200);
});

loadTop();
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    server_version = "MeetPresence/1.0"

    def log_message(self, fmt, *args):
        pass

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
        path = urlparse(self.path).path
        if path == "/":
            body = PAGE.encode("utf-8")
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
        if path.startswith("/overview/"):
            name = path.rsplit("/", 1)[-1]
            if not OVERVIEW_NAME.fullmatch(name):
                self.send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
                return
            self.send_file(WORK_DEFAULT / "scans" / name, "image/jpeg")
            return
        self.send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

    def do_POST(self):
        if urlparse(self.path).path != "/api/scan":
            self.send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > 8192:
                raise ValueError("empty or oversized request")
            payload = json.loads(self.rfile.read(length))
            value = str(payload.get("url", "")).strip()
            source = parse_source(value, Path.cwd())
            if source.local_path is not None or urlparse(value).hostname not in ALLOWED_YOUTUBE:
                raise ValueError("paste a YouTube video link")
        except (ValueError, json.JSONDecodeError) as exc:
            self.send_json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
            return
        if WORK.qsize() >= MAX_QUEUE:
            self.send_json({"error": "The scanner queue is full; try again shortly."}, HTTPStatus.TOO_MANY_REQUESTS)
            return
        job = Job(source.value)
        with JOBS_LOCK:
            JOBS[job.id] = job
        WORK.put(job)
        self.send_json({"id": job.id, "url": job.url}, HTTPStatus.ACCEPTED)


def main():
    parser = argparse.ArgumentParser(description="MeetPresence web interface")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    WORK_DEFAULT.mkdir(parents=True, exist_ok=True)
    (WORK_DEFAULT / "records").mkdir(parents=True, exist_ok=True)
    try:
        records, details, summary = report_all()
        print(f"Meeting records: {len(records)} recordings, {len(details)} rows, {len(summary)} people/rolls")
    except Exception as exc:
        print(f"warning: could not rebuild the tables at startup: {exc}")

    threading.Thread(target=worker, daemon=True).start()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"MeetPresence running at http://{args.host}:{args.port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
