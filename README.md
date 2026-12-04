# MeetPresence

**Find out who was present in recorded Google Meet sessions on YouTube — and for how long — without an attendance export.**

Paste one link, many links, or a whole YouTube channel. MeetPresence downloads each recording temporarily, reads the name label on the main speaker tile with OCR, deletes the video, and gives you CSVs of everyone who was on screen for **at least 5 minutes** in a recording.

> **This is an estimate, not an attendance register.** It reads name labels on sampled video frames. Someone who joined with the camera off and never appeared on the main tile is not counted, and OCR can misread a name. Check the overview images before relying on a result.

---

## Contents

1. [What you get](#what-you-get)
2. [Requirements](#requirements)
3. [Install (one time)](#install-one-time)
4. [Run the web app](#run-the-web-app)
5. [Share it with a Cloudflare tunnel](#share-it-with-a-cloudflare-tunnel)
6. [Use the web app](#use-the-web-app)
7. [Use the command line](#use-the-command-line)
8. [Combine with other sources (bridge)](#combine-with-other-sources-bridge)
9. [Output files](#output-files)
10. [How presence is measured](#how-presence-is-measured)
11. [Excluding staff](#excluding-staff)
12. [Privacy and safety](#privacy-and-safety)
13. [Troubleshooting](#troubleshooting)
14. [Configuration reference](#configuration-reference)
15. [Project layout](#project-layout)
16. [Tests](#tests)

---

## What you get

- **5-minute rule** — a person counts as present in a video if their name was on the main tile for at least 5 minutes in total, anywhere in the video (they do not need to be there from the start).
- **Bulk input** — paste many links at once, or a channel / playlist link and pick videos by date and title.
- **Three kinds of CSV** — a summary (one row per person), details (one row per person per video), and one CSV per video.
- **Two counts per person** — *videos seen (any time)* and *videos present 5+ min*, in separate columns.
- **No videos kept** — each download is deleted right after its scan, also when the scan fails. Leftovers from a crash are removed on the next start.
- **Reuses earlier work** — a video scanned once is never downloaded again; re-running a batch is fast.
- **Staff excluded** — configured faculty, instructor and TA names (and OCR misreadings of them) and TA roll numbers never appear in the results.
- **Local OCR** — scanning happens on your computer. The only outside service is YouTube (plus Cloudflare if you open a public link).
- **Password-protected public link** — share the web app with a temporary Cloudflare `https://` link.

---

## Requirements

| Need | Notes |
| --- | --- |
| Linux, macOS, or Windows with **WSL** | The scripts are bash. On Windows, run everything inside WSL (Ubuntu). |
| **Python 3.11+** with `venv` | Ubuntu/WSL: `sudo apt install python3 python3-venv` |
| **curl** and **git** | `sudo apt install curl git` |
| **Node.js** (recommended) | YouTube downloads are more reliable with it: `sudo apt install nodejs` |
| ~1 GB free disk | For the Python packages and one temporary video at a time. |
| Internet access | To download recordings from YouTube. |

`ffmpeg` is installed automatically as a Python package; you do not need a system ffmpeg. The OCR library `tesserocr` ships as a wheel for common platforms; if pip has to build it, see [Troubleshooting](#troubleshooting).

---

## Install (one time)

```bash
git clone https://github.com/22f2000145/meetpresence.git
cd meetpresence
./setup.sh
```

`setup.sh` does everything, and is safe to run again later (it only fetches what is missing):

1. creates a Python virtual environment in `.venv/`
2. installs the packages from `requirements.txt` and updates `yt-dlp`
3. downloads the English OCR model to `tessdata/eng.traineddata` (~4 MB)
4. downloads the Cloudflare tunnel client to `bin/cloudflared` (skip with `SKIP_TUNNEL=1 ./setup.sh`)
5. checks the install and runs the test suite

When it ends with **Setup complete**, you are ready.

---

## Run the web app

**On this computer only:**

```bash
./start-web.sh --local
```

Open **http://127.0.0.1:8765** in your browser. No password is needed locally.

**Stop it:**

```bash
./stop-web.sh
```

Use a different port with `PORT=9000 ./start-web.sh --local`.

---

## Share it with a Cloudflare tunnel

```bash
./start-web.sh
```

prints something like:

```text
Local:    http://127.0.0.1:8765
Public:   https://example-words-here.trycloudflare.com
Password: 6sRJri3Ua0Ak   (any user name)
```

- Open the **Public** link from any device. The browser asks for a user name and password: type **anything** as the user name and the printed **Password**.
- The password is generated once and saved in `.web-password` (never committed). To choose your own: `MEETPRESENCE_PASSWORD='my secret' ./start-web.sh`.
- This uses a free Cloudflare *quick tunnel*: no Cloudflare account needed. The link works **only while your computer is on and the script's processes are running**, and it **changes** every time the tunnel restarts.
- Scanning still happens on your computer; the tunnel only carries the web page.
- `./stop-web.sh` closes both the app and the tunnel.

> A public link with the password removed would expose student names to anyone who has the URL. `start-web.sh` therefore always sets a password when it opens a tunnel.

---

## Use the web app

1. **Paste links** into the box. Any of these work, mixed freely:
   - single videos: `https://youtu.be/ID`, `https://www.youtube.com/watch?v=ID`, `https://www.youtube.com/live/ID` (tracking parts like `?si=…` are fine)
   - many videos: one per line, or separated by spaces or commas
   - a **channel**: `https://www.youtube.com/@name` or `https://www.youtube.com/channel/UC…` (lists both its *Videos* and *Live* tabs)
   - a **playlist**: `https://www.youtube.com/playlist?list=…`
2. Click **Find videos**.
   - Plain video links start scanning straight away.
   - For a channel or playlist you get a list with dates. Narrow it with **On or after** (date) and **Title contains**, tick/untick videos, then click **Scan N selected**. Videos marked *already scanned* are reused without downloading.
3. Watch the **progress table**: one row per video with its status and the people at 5+ minutes. Videos are processed one after another; you can leave the page open. A failed video shows its error and the rest continue.
4. Download **Summary CSV**, **Details CSV**, or **Per-video CSVs (zip)**.
5. The **People present 5+ min (all videos)** table shows everyone who qualified, with *videos seen (any time)*, *videos 5+ min* and total minutes.

---

## Use the command line

```bash
./meetpresence "https://youtu.be/VIDEOID"                 # one video
./meetpresence "LINK1" "LINK2" "LINK3"                    # several
./meetpresence --list links.txt                           # links in a file (any layout)
./meetpresence --local recording.mp4                      # a video file on disk (never deleted)

# A whole channel or playlist, filtered:
./meetpresence "https://www.youtube.com/@channel" --since 2026-10-01 --dry-run   # only list what would be scanned
./meetpresence "https://www.youtube.com/@channel" --since 2026-10-01             # scan them
./meetpresence "https://www.youtube.com/@channel" --match "Workshop"             # titles containing "Workshop"

./meetpresence --report-only                              # rebuild all CSVs from saved scans, no internet
```

Each run prints, per video, the names found with their minutes, and at the end the cumulative totals and where the CSVs were written. The exit code is `0` when every video succeeded and `1` if any was skipped or failed.

**Recommended:** add `--no-seed` unless you maintain your own seed file (see the options table).

---

## Combine with other sources (bridge)

The OCR only reads names on screen, so quiet students with the camera off can be missed. `./meetpresence bridge`
(`bridge.py`, standard library only) merges MeetPresence results with other evidence and writes one answer for
the P2 **Attendance** question (at least 15 of the 20 sessions, 1 Oct – 1 Dec 2026, 5+ minutes each).

| Source | What it gives | Flag |
| --- | --- | --- |
| MeetPresence CSVs | Per-video CSVs and `MeetPresence-summary.csv` | `--meetpresence DIR` (default `~/Downloads`) |
| [sanand0/talks](https://github.com/sanand0/talks) | Who spoke and who typed in the Meet chat, with timestamps (Ideation sessions) | `--talks DIR` |
| Any other CSV (TA repos, Discourse, notes) | `session_date,session_title,name,email,roll,minutes,gap_minutes,source` | `--extra CSV` |
| Your corrections | `alias,canonical,email`: force a merge or give an email | `--aliases CSV` |

Templates: `examples/bridge-extra.example.csv`, `examples/bridge-aliases.example.csv`.

```bash
git clone --depth 1 https://github.com/sanand0/talks ../talks
./meetpresence bridge \
  --meetpresence "/mnt/c/Users/<you>/OneDrive/Desktop/MeetPresence" \
  --talks ../talks --aliases bridge-data/aliases.csv
```

It prints who qualifies, who is close, and first names it couldn't place. Results go to `bridge-out/`
(git-ignored):

- `answer.txt`: one email per line, for `/answer attendance`
- `matrix.csv`: person × session, each cell `P`, `L`, `S` or blank
- `evidence.csv`: every sighting behind each cell
- `merges.csv`: every name merge and the rule behind it

| Level | Meaning |
| --- | --- |
| `P` proven | At least `--min-minutes` measured (OCR main-tile time, or a chat/speech span that long) |
| `L` likely | First and last sighting at least `--min-minutes` apart |
| `S` seen | Present, duration unknown |

`--count P|L|S` sets the weakest level that counts a session (default `L`). Other options: `--since`, `--until`,
`--min-sessions` (15), `--min-minutes` (5), `--expect` (20, warns if the session count differs), `--near`,
`--keep-staff`, `--out`.

Names merge by exact name, roll number, email, the aliases file, a first name that fits only one full name
(`Preethi` → `Preethi Sivaramakrishnan`) and close spellings (`Sushmitha` / `Susmita`). A first name that
fits more than one person is not merged and is listed as ambiguous. Staff are dropped with the same rules as
the scanner (`review.py`). A qualifying student without an email shows as `NO EMAIL`: add it in the aliases
file. Keep real inputs in `bridge-data/` (git-ignored).

Before using a bot try: check that it reports **20 sessions** and read `merges.csv`.

---

## Output files

All files are rebuilt after every scan from **all** recordings scanned so far, and are written atomically (a reader never sees a half-written file).

### `~/Downloads/MeetPresence-summary.csv` — one row per person

Only people with at least one video at 5+ minutes. Sorted by *videos present 5+ min*, then total minutes.

| Column | Meaning |
| --- | --- |
| `participant_name` | Name as read on screen (spelling variants joined with ` / `). |
| `roll_number_as_shown` | Roll number, only if it was clearly readable next to the name. |
| `videos_seen_any_duration` | In how many videos the person appeared at all. |
| `videos_present_5min_plus` | In how many videos the person was on screen for 5+ minutes. |
| `videos_present_5min_plus_list` | Those videos, numbered, with minutes, e.g. `2. Bootcamp Session 1 (19.68 min); 8. Workshop (13.25 min)`. |
| `total_estimated_main_tile_minutes_across_recordings` | Minutes on screen summed over all videos. |
| `longest_estimated_main_tile_minutes` | The best single video. |
| `strongest_evidence_url` | YouTube link at the first sighting in that best video. |
| `session_numbers_seen` | Video numbers where the person appeared at all. |
| other columns | Supporting evidence (identity basis, roll timestamp link, counts of reviewed recordings). |

### `~/Downloads/MeetPresence-details.csv` — one row per person per qualifying video

Video number and date, title, link, name, roll, minutes, first/last sighting time and clickable timestamp links.

### `~/Downloads/MeetPresence-per-video/` — one CSV per video

Named `NN YYYY-MM-DD Title [videoID].csv`, numbered in session order. Each lists the people at 5+ minutes in that video with minutes, first/last sighting, links, and both counts across all videos. A video where nobody reached 5 minutes still gets a file with just the header row.

**Video numbers and dates** come from the date written in the title (e.g. "8th October 2026", "November 21st 2026", "7 Nov", "2026 02 05", "26-10-05"); if the title has no date, YouTube's upload date is used.

### Saved scans (`output/auto/`, not committed)

| Path | Contents |
| --- | --- |
| `scans/<id>.scan.json` | OCR observations per frame. |
| `scans/<id>.overview-N.jpg` | Contact sheets of sampled frames with timestamps — open these to check a doubtful name. |
| `records/<id>.json` | One normalized record per recording; the CSVs are built from these. |
| `tmp/` | Temporary downloads. Empty except while a video is being scanned. |

To forget a recording, delete its files in `records/` and `scans/`, then run `./meetpresence --report-only`.

---

## How presence is measured

```text
YouTube link
   ├─ yt-dlp: video only, ≤720p, into a private temporary folder
   ├─ ffmpeg decodes keyframes only (fast); frames are normalised to 1280×720
   ├─ OCR reads the two name-label positions of the main speaker tile
   │     • cleans OCR text, drops staff names, reads a 7-digit roll if shown next to the name
   ├─ each reading counts for half the gap to the previous and next keyframe
   │     • no credit across long gaps (> 12 s) — time between two far-apart sightings is not counted
   ├─ total seconds per name → minutes; a name needs at least 2 readings
   ├─ the temporary folder (video and any partial download) is deleted
   └─ CSVs are rebuilt from all saved records
```

- **Threshold:** at least 5.00 minutes (inclusive) in one video. It is one constant, `THRESHOLD_MINUTES` in `review.py`.
- **Not from the start:** time anywhere in the video counts and is added up, even if the person appeared in several separate stretches.
- **Main tile only:** people visible only in the gallery strip or the People panel are not timed.
- **Identity:** people are matched across videos by roll number when shown, otherwise by display name. A shared display name can merge two people; a changed name can split one person.

---

## Excluding staff

Faculty, instructors and TAs are listed in `JUDGES` in `review.py`; their roll prefixes are in `JUDGE_IDS`. Currently excluded:

| Role | Name |
| --- | --- |
| Faculty | Anand S |
| Instructors | Carlton D'Silva, Prasanna S |
| Teaching Assistants | Hritik Roshan Maurya, Mayank Poddar, Jaideep Medavarapu, Agrim Srivastava |

The TAs' roll numbers are excluded too (see `JUDGE_IDS`).

OCR misreadings close to these names (for example "Anand Se") are also excluded, while different people such as "Anand Sharma" are kept. To drop one wrong name for a single run: `./meetpresence LINK --exclude "Wrong Name"`.

---

## Privacy and safety

- **Videos are not kept.** Each download goes into its own folder under `output/auto/tmp/` and is deleted after the scan, including when the download or scan fails; the log says `temporary video deleted`. Anything left by a killed process is removed on the next start. `--keep-media` exists for debugging only.
- **Results are personal data.** CSVs go to `~/Downloads`; scans and records stay in `output/`. Both are **gitignored** — never commit them. This repository ships no participant data.
- **Public links are password protected** (see above). Anyone with the link *and* the password can see results and start scans; share both only with people who should.
- **Not proof of attendance.** Do not use the output for grading or disciplinary decisions without a human checking the overview images and the video.
- Follow your institution's rules and get consent before processing recordings of other people.

---

## Troubleshooting

| Problem | Fix |
| --- | --- |
| `Not set up yet. Run ./setup.sh first.` | Run `./setup.sh`. |
| `Python 3.11+ is required` | Install a newer Python (`sudo apt install python3 python3-venv`) or run `PYTHON=python3.12 ./setup.sh`. |
| pip fails building `tesserocr` | `sudo apt install libtesseract-dev libleptonica-dev pkg-config` then `./setup.sh` again. |
| YouTube download fails / `403` / "Sign in to confirm you're not a bot" | Update: `.venv/bin/pip install -U yt-dlp`; install Node.js. The tool already retries 3 times; re-running continues where it stopped. |
| A video shows **failed** | Its error is shown in the table/log. Other videos are unaffected. Fix the cause and submit the same link again. |
| Nobody found in a video | Open `output/auto/scans/<id>.overview-*.jpg`. A different Meet layout may need new label positions in `DEFAULT_NAMES` (`review.py`). |
| A wrong name appears | Check the overview images; exclude it with `--exclude "Name"` or add it to `JUDGES`. |
| Public link not ready / stopped working | Run `./start-web.sh` again (it prints the new link). Quick-tunnel links are temporary. See `logs/cloudflared.log`. |
| Browser keeps asking for the password | Use any user name and the password printed by `start-web.sh` (also in `.web-password`). |
| `Port 8765 is used by another program` | `./stop-web.sh`, or `PORT=9000 ./start-web.sh`. |
| The web app did not start | The script prints the end of `logs/web.log`; usually a missing setup step. |
| CSV columns look wrong in Excel | The files are UTF-8; open them via *Data → From Text/CSV* if names show odd characters. |

---

## Configuration reference

### Command-line options (`./meetpresence`)

| Option | Meaning |
| --- | --- |
| `LINK ...` | YouTube video, playlist or channel links, or local video files. |
| `--list FILE` | Read links from a file (one per line or space-separated; `#` starts a comment line). |
| `--local FILE` | Scan a local video file (repeatable). Local files are never deleted. |
| `--since YYYY-MM-DD` | Channel/playlist: only sessions on or after this date. |
| `--match TEXT` | Channel/playlist: only titles containing this text. |
| `--dry-run` | List the videos that would be scanned, then stop. |
| `--report-only` | Rebuild all CSVs from saved records; no download, no internet. |
| `--details FILE` | Details CSV path (default `~/Downloads/MeetPresence-details.csv`). |
| `--summary FILE` | Summary CSV path (default `~/Downloads/MeetPresence-summary.csv`). |
| `--per-video DIR` | Per-video CSV folder (default `~/Downloads/MeetPresence-per-video`). |
| `--work DIR` | Scan/record cache folder (default `output/auto`). |
| `--refresh` | Scan again even when a saved scan exists. |
| `--exclude NAME` | Ignore a display name (repeatable). |
| `--seed FILE` / `--no-seed` | Merge an earlier reviewed-records JSON (default `output/reviewed_batch_12.json` if present) / don't. |
| `--keep-media` | Keep the downloaded video (debugging only). |

### Environment variables

| Variable | Used by | Meaning |
| --- | --- | --- |
| `PORT` | `start-web.sh` | Web port (default `8765`). |
| `MEETPRESENCE_PASSWORD` | `start-web.sh`, `webapp.py` | Password for the web app. Set automatically for public links. |
| `PYTHON` | `setup.sh` | Python interpreter to build `.venv` with. |
| `SKIP_TUNNEL=1` | `setup.sh` | Don't download `cloudflared`. |

### In code

| Setting | File | Meaning |
| --- | --- | --- |
| `THRESHOLD_MINUTES = 5` | `review.py` | Minimum minutes in one video. |
| `JUDGES`, `JUDGE_IDS` | `review.py` | Staff names and roll numbers to exclude. |
| `DEFAULT_NAMES` | `review.py` | Name-label positions on a 1280×720 frame. |

### HTTP API (web app)

All endpoints except `/healthz` require the password when one is set (HTTP Basic auth, any user name).

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/` | Web interface |
| `GET` | `/healthz` | Health check |
| `POST` | `/api/find` | Expand links / channel / playlist: `{"text": "…"}` → videos with title and date |
| `POST` | `/api/scan` | Queue scans: `{"urls": ["https://youtu.be/…", …]}` (or `{"url": …}`) |
| `GET` | `/api/batch?ids=a,b` | Status and results of several scans |
| `GET` | `/api/jobs/<id>` | One scan: status, log lines, rows |
| `GET` | `/api/jobs` | Recent scans in this session |
| `GET` | `/api/overview` | Everyone at 5+ minutes with both counts |
| `GET` | `/files/summary`, `/files/details` | The CSVs |
| `GET` | `/files/per-video.zip` | All per-video CSVs plus summary and details |

Only YouTube links are accepted by the web app; local files are command-line only.

---

## Project layout

| Path | Purpose |
| --- | --- |
| `setup.sh` | One-time install. |
| `start-web.sh`, `stop-web.sh` | Start/stop the web app and Cloudflare tunnel. |
| `meetpresence`, `meetpresence-web` | Command-line and web launchers. |
| `webapp.py` | HTTP server, password check, job queue, web page. |
| `scan_link.py` | Link/channel expansion, temporary download and cleanup, CLI. |
| `session_report.py` | 5-minute rule, summary/details/per-video CSVs, session dates. |
| `batch_csv.py` | Per-recording rows. |
| `batch_scan.py` | Runs one scan and makes the overview contact sheets. |
| `keyframes.py` | Keyframe decoding, OCR per frame, roll numbers. |
| `review.py` | OCR cleanup, staff exclusion, threshold, CSV writing. |
| `bridge.py` | `./meetpresence bridge`: merges MeetPresence CSVs, sanand0/talks and extra CSVs into one attendance answer. |
| `examples/bridge-*.example.csv` | Templates for `--extra` and `--aliases`. |
| `download-tessdata.sh`, `download-cloudflared.sh` | Fetch the OCR model and tunnel client. |
| `test_*.py` | Tests. |
| `output/reviewed_batch_12.example.json` | Empty seed-file template. |

---

## Tests

```bash
.venv/bin/python -m unittest -q
```

The suite covers link and channel parsing, filters, staff exclusion (including OCR variants), OCR cleanup, the inclusive 5-minute threshold, both count columns, per-video files and session dates, CSV filtering and atomic writes, skipping malformed records, video deletion after successful, failed and interrupted scans, and the web password check.

---

## License

MIT — see [LICENSE](LICENSE).
