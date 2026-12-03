"""Export named-tile estimates and independently checked video sightings."""

from collections import defaultdict

from review import THRESHOLD_SECONDS, evidence, evidence_rank, is_judge, name_key, timestamp, write_csv


FIELDS = (
    "video_title", "video_url", "participant_name", "email", "estimated_main_tile_minutes",
    "evidence_status", "first_seen", "last_seen", "first_seen_url", "last_seen_url",
    "evidence_source", "visually_checked_sightings",
)


def video_rows(source, title, auto, method, sightings=()):
    """Sightings are (name, seconds, source) tuples. They add no on-screen time."""
    checked = defaultdict(list)
    for name, seconds, where in sightings:
        if not is_judge(name):
            checked[name_key(name)].append((name, seconds, where))
    scanned = {
        name_key(row["name"]): row for row in auto
        if not is_judge(row["name"]) and (row.get("samples", 0) >= 2 or name_key(row["name"]) in checked)
    }
    observations = []
    for key in checked.keys() | scanned.keys():
        item = scanned.get(key)
        sightings_for_name = checked.get(key, ())
        times = [second for _, second, _ in sightings_for_name]
        methods = {where for _, _, where in sightings_for_name}
        if item:
            times.extend((item["first"], item["last"]))
            methods.add(method)
        observations.append({
            "name": sightings_for_name[0][0] if sightings_for_name else item["name"],
            "first": min(times), "last": max(times),
            "visible_seconds": float(item.get("visible_seconds") or 0) if item else 0,
            "measured": item is not None, "methods": sorted(methods),
            "checked": sorted({(second, where) for _, second, where in sightings_for_name}),
        })

    if not observations:
        return [{
            "video_title": title, "video_url": source.value, "participant_name": "", "email": "",
            "evidence_status": "no_readable_nonjudge_name_verified", "evidence_source": method,
        }]

    return [{
        "video_title": title, "video_url": source.value, "participant_name": obs["name"], "email": "",
        "estimated_main_tile_minutes": f"{obs['visible_seconds'] / 60:.2f}" if obs["measured"] else "",
        "evidence_status": evidence(obs),
        "first_seen": timestamp(obs["first"]), "last_seen": timestamp(obs["last"]),
        "first_seen_url": source.link(obs["first"]), "last_seen_url": source.link(obs["last"]),
        "evidence_source": "; ".join(obs["methods"]),
        "visually_checked_sightings": "; ".join(
            f"{timestamp(second)} ({where})" for second, where in obs["checked"]
        ),
    } for obs in sorted(observations, key=evidence_rank)]


def export(path, rows):
    write_csv(path, FIELDS, rows)


def passes_visible_cutoff(seconds):
    return seconds >= THRESHOLD_SECONDS
