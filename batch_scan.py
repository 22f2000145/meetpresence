"""Scan downloaded recordings and make timestamped overviews for visual checks."""

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from keyframes import scan_keyframes
from review import ROOT, LabelReader, timestamp


def scan_one(vid, entry, output):
    from PIL import Image, ImageDraw
    from tesserocr import PSM, PyTessBaseAPI

    with TemporaryDirectory(dir=output, prefix=f"{vid}-") as work, PyTessBaseAPI(
        path=str(ROOT / "tessdata"), lang="eng", psm=PSM.SINGLE_LINE,
    ) as engine:
        frames = Path(work) / "frames"
        data = scan_keyframes(Path(entry["path"]), LabelReader(engine, 58), overview_dir=frames)
        paths = sorted(frames.glob("*.jpg"))
        # Contact sheets are only a visual aid; a missing timestamp never fails the scan.
        times = (list(data["overview_times"]) + [None] * len(paths))[:len(paths)]
        w, h, cols, chunk = 192, 108, 6, 48
        for page, start in enumerate(range(0, len(paths), chunk)):
            group = list(zip(paths[start:start + chunk], times[start:start + chunk]))
            board = Image.new("RGB", (w * cols, (h + 17) * ((len(group) + cols - 1) // cols)), (20, 20, 20))
            draw = ImageDraw.Draw(board)
            for i, (file, t) in enumerate(group):
                x, y = i % cols * w, i // cols * (h + 17)
                with Image.open(file) as frame:
                    board.paste(frame, (x, y))
                if t is not None:
                    draw.text((x + 3, y + h + 1), timestamp(round(t)), fill="white")
            board.save(output / f"{vid}.overview-{page}.jpg", quality=87)
    if not data["track"]:
        raise RuntimeError("no video frames could be read")
    # Only keyframes are decoded, so the last one may sit a little before the end.
    slack = max(30, 3 * (data.get("max_gap") or 0))
    if data["track"][-1][0] < (entry["duration_seconds"] or 0) - slack:
        raise RuntimeError(f"scan stopped more than {slack:.0f} seconds before the end (incomplete download?)")
    pending = output / f"{vid}.scan.tmp"
    pending.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    pending.replace(output / f"{vid}.scan.json")
    return f"{len(data['track'])} frames, {len(data['names'])} label variants, {len(paths)} overview samples"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    output = args.manifest.resolve().parent
    failed = False
    with ProcessPoolExecutor(max_workers=args.jobs) as pool:
        futures = {}
        for vid, entry in manifest.items():
            if "error" in entry:
                print(f"{vid}: no media ({entry['error']})", flush=True)
                failed = True
            elif (output / f"{vid}.scan.json").is_file():
                print(f"{vid}: cached", flush=True)
            else:
                futures[pool.submit(scan_one, vid, entry, output)] = vid
        for future in as_completed(futures):
            vid = futures[future]
            try:
                print(f"{vid}: {future.result()}", flush=True)
            except Exception as exc:
                print(f"{vid}: {exc}", flush=True)
                failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
