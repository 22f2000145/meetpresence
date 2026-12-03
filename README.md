# MeetPresence

**Estimate who was visibly present in a Google Meet recording — and for how long — without an attendance export.**

Paste a YouTube link, get a per-person table of visible speaker-tile time, first/last sighting links, and cumulative CSVs across recordings. **The CSVs list only participants visible for at least 5 minutes in a recording** (anywhere in the video; they need not be there from the start).

> This tool reads **name labels on sampled frames with OCR**. It is an estimate of on-screen visibility, not an attendance record. It cannot prove that someone joined, stayed, or left at a particular time.

---

## Features

- **Bulk links** — paste many links at once (one per line or space-separated), or a whole **channel or playlist** link; filter by date and title, tick the videos you want, and scan them all in one go.
- **Web interface** — watch batch progress, view results, download the summary, details and a zip of per-video CSVs.
- **One-command CLI** — `meetpresence "https://youtu.be/VIDEOID"`.
- **No media retained** — each video is downloaded into its own temporary folder, which is deleted as soon as the scan finishes *or fails*. Leftovers from a killed run are swept on the next start.
- **Cached scans** — re-running a link reuses the saved scan and downloads nothing.
- **Judge exclusion** — configured staff/judge display names and roll prefixes are filtered out.
- **Cumulative reporting** — every run merges all scanned records into one details table and one summary table.
- **Overview contact sheets** — sampled frames are saved as JPEG pages so a human can verify a questionable OCR read.
- **Local OCR** — no third-party AI service; only the video download talks to YouTube.

---

## Quick start

Requirements: **Python 3.11+**, `curl`, and network access for the optional download helpers.

```bash
git clone https://github.com/22f2000145/meetpresence.git
cd meetpresence

python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

./download-tessdata.sh        # English OCR model (~4 MB)
./download-cloudflared.sh     # optional: public tunnel client
./start-web.sh
```

`start-web.sh` starts the server, prints a local URL, and — if `bin/cloudflared` exists — a public `https://…trycloudflare.com` URL. The public URL is temporary and changes when the tunnel restarts.

Stop everything with:

```bash
./stop-web.sh
```

Prefer local only?

```bash
./meetpresence-web            # http://127.0.0.1:8765
./meetpresence-web --port 9000
```

---

## CLI usage

```bash
meetpresence "https://youtu.be/VIDEOID"
meetpresence "LINK1" "LINK2"
meetpresence --list new-links.txt
meetpresence --local recording.mp4

# A whole channel (its Videos and Live tabs) or a playlist, with filters:
meetpresence "https://www.youtube.com/@channel" --since 2026-10-01 --match TDS --dry-run   # just list
meetpresence "https://www.youtube.com/@channel" --since 2026-10-01 --match TDS             # scan them
meetpresence --report-only                                                                # rebuild CSVs offline
```

Channel videos are dated from the date in the title (e.g. "8th October 2026"), falling back to YouTube's approximate upload date. Upcoming and currently-live streams are skipped. Already-scanned videos are reused without downloading.

`new-links.txt` holds links one per line or separated by spaces; channel and playlist links are expanded. Local files are never deleted.

Every run rebuilds:

| File | Contents |
| --- | --- |
| `~/Downloads/MeetPresence-details.csv` | One row per person per recording **where that person reached 5 minutes**: name, visible roll, estimated minutes, first/last sighting and timestamp links. |
| `~/Downloads/MeetPresence-summary.csv` | One row per person/roll **who reached 5 minutes in at least one recording**: `videos_seen_any_duration`, `videos_present_5min_plus` (separate counts), the list of those videos with minutes, total minutes, strongest evidence. |
| `~/Downloads/MeetPresence-per-video/NN YYYY-MM-DD Title [id].csv` | One file per recording (numbered by the session date in the title) with the people at or over 5 minutes in it and both counts. A recording with nobody qualifying gets a header-only file. |

People seen for less than 5 minutes are shown on screen but never written to the CSVs.

Both paths can be overridden with `--details` and `--summary`.

### Options

| Option | Meaning |
| --- | --- |
| `--list FILE` | Read links from a file. |
| `--since YYYY-MM-DD` | Channel/playlist: only sessions on or after this date. |
| `--match TEXT` | Channel/playlist: only titles containing this text. |
| `--dry-run` | List the videos that would be scanned, then stop. |
| `--local FILE` | Scan a local video (repeatable). |
| `--work DIR` | Scan/record cache directory (default `output/auto`). |
| `--details FILE` | Details CSV path. |
| `--summary FILE` | Summary CSV path. |
| `--seed FILE` | Earlier reviewed records to merge (default `output/reviewed_batch_12.json`). |
| `--no-seed` | Report only recordings scanned by this tool. |
| `--refresh` | Rescan even when a cached scan exists. |
| `--keep-media` | Keep the temporary downloaded video (off by default; for debugging only). |
| `--exclude NAME` | Drop a bad OCR name (repeatable). |
| `--per-video DIR` | Folder for the per-video CSVs. |
| `--report-only` | Rebuild all CSVs from saved records, with no download or YouTube access. |

---

## How it works

```text
YouTube link
   │
   ├─ yt-dlp: video-only, ≤720p, temporary download
   │
   ├─ keyframe sampler → OCR on the main speaker tile
   │     • normalizes frames to 1280×720
   │     • reads the two main-tile label positions
   │     • de-duplicates OCR spellings and timestamps
   │
   ├─ aggregate visible seconds per person
   │     • no credit for the gap between two sightings
   │     • rolls kept only when the exact 7-digit roll is legible beside the name
   │
   ├─ evidence labels + cumulative CSV rebuild
   │
   └─ delete the downloaded video
```

Cached artifacts are kept in `output/auto/`:

- `scans/<id>.scan.json` — OCR observations and frame timing.
- `scans/<id>.overview-*.jpg` — contact sheets for visual checks.
- `records/<id>.json` — one normalized record per recording.

The web app allows one scan at a time (queue), so adding many links is safe. Results appear as each recording finishes.

---

## Reading the results

### Per-recording evidence

| Status | Meaning |
| --- | --- |
| `estimated_main_tile_at_least_5m` | Estimated visible main-tile time in this recording is at least 5 minutes. Only these rows are exported. |

### Cross-recording result

| Result | Meaning |
| --- | --- |
| `yes_5m_in_one_recording` | At least one recording reached 5 estimated minutes (every exported summary row). |

The threshold is inclusive (5.00 minutes qualifies). A name is only published when it is readable in at least two samples (or has an independent visual sighting).

### Rolls and emails

- A roll number is exported only when the exact 7-digit roll is legible next to the matching name.
- Emails are left **blank** unless verified against a supplied roster.
- Enrollment numbers shown on a tile are not treated as email addresses.

---

## Privacy and responsible use

- **Media is transient.** Downloads go to a per-scan folder under `output/auto/tmp` and are deleted after each scan, including on failure; the log prints `temporary video deleted`.
- **Scans are local.** OCR runs on your machine. The only external request is the video download from YouTube.
- **Participant CSVs are personal data.** They are written to `~/Downloads` and are **gitignored** here. Do not commit them.
- **This is not attendance.** Do not use the output as proof of attendance, grading evidence, or disciplinary evidence without human verification.
- Get consent and follow your institution's data rules before processing recordings of other people.
- The web UI has **no authentication**. A public tunnel URL is visible to anyone who has it; put it behind auth if you expose it for long.

The public repository deliberately ships **no participant data** and no seed file. Use `output/reviewed_batch_12.example.json` as a schema starting point if you maintain your own seed locally.

---

## Deployment

### Temporary public link

```bash
./download-cloudflared.sh
./start-web.sh
```

Cloudflare quick tunnels need no account. The URL lives while the process runs and changes after a restart.

### Local machine

```bash
./meetpresence-web --host 127.0.0.1 --port 8765
```

### Permanent hosting

The app is a single Python process and needs:

- Python 3.11+ and the packages in `requirements.txt`
- `tessdata/eng.traineddata`
- enough CPU for OCR (video scanning is the expensive step)

Run `webapp.py` behind a reverse proxy with authentication and HTTPS. Avoid exposing it unauthenticated to the open internet. A small VM or container is a better fit than a static host, because scanning needs a backend process and temporary disk space.

---

## HTTP API

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/` | Web interface |
| `GET` | `/healthz` | Health check |
| `POST` | `/api/find` | Expand pasted links / channel / playlist: `{"text": "…"}` → videos with title and date |
| `POST` | `/api/scan` | Queue scans: `{"urls": ["https://youtu.be/…", …]}` (or `{"url": …}`) |
| `GET` | `/api/batch?ids=a,b` | Status and results of several scans |
| `GET` | `/files/per-video.zip` | All per-video CSVs plus summary and details |
| `GET` | `/api/jobs/<id>` | Job status, log lines, rows, overview URLs |
| `GET` | `/api/jobs` | Recent jobs in this session |
| `GET` | `/api/overview` | Cumulative counts and top rows |
| `GET` | `/files/details` | Download details CSV |
| `GET` | `/files/summary` | Download summary CSV |

Only YouTube video links are accepted by the web API; local paths are CLI-only.

---

## Project layout

| Path | Purpose |
| --- | --- |
| `webapp.py` | HTTP server, job queue, web UI |
| `scan_link.py` | One-link scan, temporary download, cumulative CSV build |
| `review.py` | OCR label reading, judge filtering, evidence rules |
| `keyframes.py` | Keyframe scan, roll extraction, per-frame observations |
| `batch_scan.py` | Scan orchestration and overview contact sheets |
| `session_report.py` | Detail/summary schemas and aggregation |
| `batch_csv.py` | Per-recording row construction |
| `download-tessdata.sh` | Fetch the English OCR model |
| `download-cloudflared.sh` | Fetch the tunnel client |
| `start-web.sh`, `stop-web.sh` | Start/stop server and tunnel |
| `output/reviewed_batch_12.example.json` | Empty seed-file template |

---

## Tests

```bash
.venv/bin/python -m unittest -q
```

The suite covers source parsing, judge exclusion (including OCR variants), OCR cleanup, gap handling, the inclusive 5-minute threshold, CSV filtering, atomic CSV writes, skipping malformed records, and video deletion after successful, failed and interrupted scans.

---

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `ModuleNotFoundError: tesserocr` | Reinstall requirements in the venv; on Linux you may need `libtesseract-dev` / `libleptonica-dev` if no wheel is available. |
| `Missing eng.traineddata` | Run `./download-tessdata.sh`. |
| `yt-dlp` download fails / 403 | Update `yt-dlp` (`pip install -U yt-dlp`) and install Node.js; YouTube often requires a JS runtime for newer formats. |
| No names found | Open the overview JPEGs in `output/auto/scans/`. The tile layout may differ from the default 1280×720 Meet layout; adjust `DEFAULT_NAMES` in `review.py`. |
| A wrong name appears | Re-run with `--exclude "Wrong Name"`, or check the overview sheet. |
| Tunnel URL stopped working | Restart `./start-web.sh`; quick-tunnel URLs are not permanent. |
| Port already in use | `PORT=9000 ./start-web.sh` or `./meetpresence-web --port 9000`. |

---

## Limitations

- Reads **labels**, not faces; a renamed display name is a different identity.
- OCR can misread names, especially with low resolution or overlays.
- The default tile geometry targets this recording series (1280×720 Meet layout). Other layouts may need new areas.
- Sampled frames estimate visibility; they do not capture exact join/leave events.
- Cumulative totals combine recordings by display name/roll. A shared display name can merge two people; a changed name can split one person.
- The 5-minute threshold is one constant in code (`THRESHOLD_MINUTES` in `review.py`), not in the UI.

---

## License

MIT — see [LICENSE](LICENSE).
