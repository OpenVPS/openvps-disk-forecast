#!/usr/bin/env python3
"""openvps-disk-forecast: sample disk usage and forecast when a disk fills.

Two modes:
  --sample   take one reading of every real filesystem and append it to the
             history file
  (default)  read the history and forecast, per mount, the growth per day and
             how many days are left before the disk is full

Exit code 1 when a mount is already nearly full or is projected to fill within
the warning window, so it can run from cron or CI.
"""

import argparse
import json
import os
import shutil
import sys
import time
from datetime import datetime, timezone

DEFAULT_FSTYPES = ("ext2", "ext3", "ext4", "xfs", "btrfs", "zfs", "vfat", "overlay")
SKIP_PREFIXES = ("/proc", "/sys", "/dev", "/run", "/snap")


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value):
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def read_mounts(path="/proc/mounts"):
    """Return [(device, mountpoint, fstype)] for real filesystems, in order."""
    mounts = []
    seen = set()
    try:
        with open(path, "r", encoding="utf-8") as handle:
            lines = handle.readlines()
    except OSError:
        return mounts
    for line in lines:
        parts = line.split()
        if len(parts) < 3:
            continue
        device, mountpoint, fstype = parts[0], parts[1].replace("\\040", " "), parts[2]
        if mountpoint in seen:
            continue
        if mountpoint.startswith(SKIP_PREFIXES):
            continue
        seen.add(mountpoint)
        mounts.append((device, mountpoint, fstype))
    return mounts


def take_sample(mounts, fstypes):
    """Read current usage for every mount whose fstype is wanted."""
    stamp = now_iso()
    rows = []
    for device, mountpoint, fstype in mounts:
        if fstypes and fstype not in fstypes:
            continue
        try:
            usage = shutil.disk_usage(mountpoint)
        except OSError:
            continue
        if not usage.total:
            continue
        rows.append({
            "ts": stamp,
            "mount": mountpoint,
            "fstype": fstype,
            "total": usage.total,
            "used": usage.used,
            "free": usage.free,
        })
    return rows


def append_history(path, rows):
    directory = os.path.dirname(os.path.abspath(path))
    if directory and not os.path.isdir(directory):
        os.makedirs(directory, exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, sort_keys=True) + "\n")


def load_history(path):
    records = []
    try:
        with open(path, "r", encoding="utf-8") as handle:
            lines = handle.readlines()
    except OSError as exc:
        sys.stderr.write("openvps-disk-forecast: cannot read %s: %s\n"
                         % (path, exc.strerror))
        raise SystemExit(2)
    for number, line in enumerate(lines, 1):
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            sys.stderr.write("openvps-disk-forecast: skipping bad line %d in %s\n"
                             % (number, path))
            continue
        try:
            row["_ts"] = parse_iso(row["ts"])
            row["mount"] = str(row["mount"])
            row["total"] = float(row["total"])
            row["used"] = float(row["used"])
        except (KeyError, TypeError, ValueError):
            sys.stderr.write("openvps-disk-forecast: skipping incomplete line %d in %s\n"
                             % (number, path))
            continue
        records.append(row)
    return records


def slope_per_day(samples):
    """Least-squares slope of used bytes against time in days."""
    if len(samples) < 2:
        return 0.0
    base = samples[0]["_ts"]
    xs = [(row["_ts"] - base) / 86400.0 for row in samples]
    ys = [row["used"] for row in samples]
    mean_x = sum(xs) / len(xs)
    mean_y = sum(ys) / len(ys)
    numerator = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys))
    denominator = sum((x - mean_x) ** 2 for x in xs)
    if denominator == 0:
        return 0.0
    return numerator / denominator


def forecast(records, opts):
    grouped = {}
    for row in records:
        grouped.setdefault(row["mount"], []).append(row)
    results = []
    for mount in sorted(grouped):
        samples = sorted(grouped[mount], key=lambda row: row["_ts"])
        last = samples[-1]
        total = last["total"]
        used = last["used"]
        percent = 100.0 * used / total if total else 0.0
        span_hours = (samples[-1]["_ts"] - samples[0]["_ts"]) / 3600.0
        entry = {
            "mount": mount,
            "fstype": last.get("fstype", ""),
            "samples": len(samples),
            "span_hours": round(span_hours, 2),
            "total": int(total),
            "used": int(used),
            "free": int(total - used),
            "percent": round(percent, 1),
            "bytes_per_day": 0,
            "days_left": None,
            "state": "stable",
            "last_seen": last["ts"],
        }
        if percent >= opts.full_percent:
            entry["state"] = "full"
            entry["days_left"] = 0.0
        elif len(samples) < opts.min_samples:
            entry["state"] = "few-samples"
        elif span_hours < opts.min_span_hours:
            entry["state"] = "short-span"
        else:
            per_day = slope_per_day(samples)
            entry["bytes_per_day"] = int(round(per_day))
            if per_day > 0:
                entry["days_left"] = round((total - used) / per_day, 1)
                if entry["days_left"] <= opts.warn_days:
                    entry["state"] = "warning"
                else:
                    entry["state"] = "ok"
            else:
                entry["state"] = "ok"
        results.append(entry)
    if opts.mount:
        wanted = set(opts.mount)
        results = [item for item in results if item["mount"] in wanted]
    return results


def human_bytes(value):
    size = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(size) < 1024.0 or unit == "TB":
            return "%.1f %s" % (size, unit)
        size /= 1024.0


def render_text(results, opts, history):
    out = ["openvps-disk-forecast", "  history: %s" % history]
    if not results:
        out.append("")
        out.append("no samples yet, run with --sample to record one")
        return "\n".join(out)
    out.append("")
    out.append("%-18s %7s %10s %12s %10s  %s"
               % ("mount", "used", "size", "growth/day", "days left", "state"))
    for item in results:
        days = "-" if item["days_left"] is None else "%.1f" % item["days_left"]
        growth = human_bytes(item["bytes_per_day"]) if item["bytes_per_day"] else "-"
        out.append("%-18s %6.1f%% %10s %12s %10s  %s"
                   % (item["mount"], item["percent"], human_bytes(item["total"]),
                      growth, days, item["state"]))
    problems = [item for item in results if item["state"] in ("warning", "full")]
    out.append("")
    if problems:
        for item in problems:
            if item["state"] == "full":
                out.append("FULL: %s is at %.1f%%" % (item["mount"], item["percent"]))
            else:
                out.append("WARNING: %s fills in about %.1f days at the current rate"
                           % (item["mount"], item["days_left"]))
    else:
        out.append("OK: no disk is projected to fill within %d days" % opts.warn_days)
    return "\n".join(out)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="openvps-disk-forecast",
        description="Sample disk usage and forecast when each disk fills.",
    )
    parser.add_argument("--sample", action="store_true",
                        help="record one usage sample into the history file")
    parser.add_argument("--history", default="disk-history.jsonl",
                        help="history file (default: disk-history.jsonl)")
    parser.add_argument("--warn-days", type=float, default=14.0,
                        help="warn when a disk fills within this many days (default 14)")
    parser.add_argument("--full-percent", type=float, default=95.0,
                        help="treat a disk at or above this use as full (default 95)")
    parser.add_argument("--min-samples", type=int, default=3,
                        help="samples needed before forecasting (default 3)")
    parser.add_argument("--min-span-hours", type=float, default=1.0,
                        help="minimum time between first and last sample (default 1)")
    parser.add_argument("--mount", action="append", metavar="PATH",
                        help="only report this mount point (repeatable)")
    parser.add_argument("--fstypes", default=",".join(DEFAULT_FSTYPES),
                        help="comma separated filesystem types to sample")
    parser.add_argument("--mounts-file", default="/proc/mounts",
                        help="mount table to read (default /proc/mounts)")
    parser.add_argument("--json", action="store_true", help="JSON output")
    opts = parser.parse_args(argv)

    if opts.sample:
        fstypes = tuple(item.strip() for item in opts.fstypes.split(",") if item.strip())
        rows = take_sample(read_mounts(opts.mounts_file), fstypes)
        if not rows:
            sys.stderr.write("openvps-disk-forecast: no filesystem matched, nothing recorded\n")
            return 2
        append_history(opts.history, rows)
        if opts.json:
            print(json.dumps({"recorded": len(rows), "history": opts.history,
                              "samples": rows}, indent=2))
        else:
            print("recorded %d sample%s into %s"
                  % (len(rows), "" if len(rows) == 1 else "s", opts.history))
            for row in rows:
                print("  %-18s %6.1f%% of %s"
                      % (row["mount"], 100.0 * row["used"] / row["total"],
                         human_bytes(row["total"])))
        return 0

    records = load_history(opts.history)
    results = forecast(records, opts)
    problems = [item for item in results if item["state"] in ("warning", "full")]

    if opts.json:
        print(json.dumps({
            "history": opts.history,
            "warn_days": opts.warn_days,
            "ok": not problems,
            "mounts": results,
        }, indent=2))
    else:
        print(render_text(results, opts, opts.history))

    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
