import argparse
import json
from pathlib import Path


def iter_log_paths(log_file: Path, include_rotated: bool) -> list[Path]:
    paths: list[Path] = []
    if include_rotated:
        parent = log_file.parent if log_file.parent != Path("") else Path(".")
        rotated = sorted(
            (p for p in parent.glob(f"{log_file.name}.*") if p.suffix.lstrip(".").isdigit()),
            key=lambda p: int(p.suffix.lstrip(".")),
            reverse=True,
        )
        paths.extend(rotated)
    if log_file.exists():
        paths.append(log_file)
    return paths


def summarize_logs(log_file: Path, include_rotated: bool, limit_alerts: int) -> None:
    files = iter_log_paths(log_file, include_rotated=include_rotated)
    if not files:
        print(f"No log files found matching {log_file}.")
        return

    samples = 0
    cpu_sum = 0.0
    ram_sum = 0.0
    disk_sum = 0.0
    recent_alerts: list[str] = []

    for path in files:
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                raw = line.strip()
                if not raw:
                    continue
                try:
                    entry = json.loads(raw)
                except json.JSONDecodeError:
                    continue

                pct = entry.get("percentages", {})
                cpu_sum += float(pct.get("cpu", 0.0))
                ram_sum += float(pct.get("ram", 0.0))
                disk_sum += float(pct.get("disk", 0.0))
                samples += 1

                ts = entry.get("timestamp", "?")
                for alert in entry.get("alerts", []):
                    recent_alerts.append(f"[{ts}] {alert}")

    if samples == 0:
        print("No valid telemetry samples found.")
        return

    print(f"Files read : {', '.join(str(p) for p in files)}")
    print(f"Samples    : {samples}")
    print(f"Avg CPU    : {cpu_sum / samples:.2f}%")
    print(f"Avg RAM    : {ram_sum / samples:.2f}%")
    print(f"Avg Disk   : {disk_sum / samples:.2f}%")

    if limit_alerts > 0:
        shown = recent_alerts[-limit_alerts:]
        print(f"Alerts ({len(shown)} of {len(recent_alerts)}):")
        for item in shown:
            print(f"  - {item}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Summarize telemetry JSONL logs and recent alerts.")
    parser.add_argument("--log-file", type=Path, default=Path("telemetry_history.jsonl"), help="Primary JSONL log")
    parser.add_argument("--include-rotated", action="store_true", help="Include rotated .1, .2, ... log files")
    parser.add_argument("--limit-alerts", type=int, default=10, help="Number of recent alerts to display")
    args = parser.parse_args()

    summarize_logs(
        log_file=args.log_file,
        include_rotated=args.include_rotated,
        limit_alerts=max(0, args.limit_alerts),
    )


if __name__ == "__main__":
    main()
