import argparse
import json
import os
import signal
import subprocess
import sys
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

from notifier import AlertNotifier, NotifierConfig

BYTES_PER_GB = 1024 ** 3
BYTES_PER_MB = 1024 ** 2

# Global shutdown flag for graceful termination
running = True


def handle_sigterm(signum, frame):
    global running
    running = False


def to_gb(num_bytes: int | float) -> float:
    return round(num_bytes / BYTES_PER_GB, 2)


def run_collector(binary_path: Path, json_path: Path, mount: str, delay_ms: int) -> None:
    cmd = [
        str(binary_path.resolve()),
        "--output",
        str(json_path.resolve()),
        "--mount",
        mount,
        "--delay-ms",
        str(delay_ms),
    ]
    subprocess.run(cmd, check=True)


def compute_usage_percentages(data: dict) -> dict[str, float]:
    cpu = data.get("cpu", {})
    mem = data.get("memory", {})
    stor = data.get("storage", {})

    cpu_pct = float(cpu.get("usage_percent", 0.0))

    mem_total = float(mem.get("total_bytes", 0))
    mem_used = float(mem.get("used_bytes", 0))
    ram_pct = (mem_used / mem_total * 100.0) if mem_total > 0 else 0.0

    stor_total = float(stor.get("total_bytes", 0))
    stor_used = float(stor.get("used_bytes", 0))
    disk_pct = (stor_used / stor_total * 100.0) if stor_total > 0 else 0.0

    return {
        "cpu": round(cpu_pct, 2),
        "ram": round(ram_pct, 2),
        "disk": round(disk_pct, 2),
    }


def evaluate_thresholds(
    percentages: dict[str, float],
    cpu_warn: float,
    ram_warn: float,
    disk_warn: float,
) -> list[str]:
    alerts: list[str] = []
    if percentages["cpu"] >= cpu_warn:
        alerts.append(f"CPU {percentages['cpu']:.2f}% >= {cpu_warn:.2f}%")
    if percentages["ram"] >= ram_warn:
        alerts.append(f"RAM {percentages['ram']:.2f}% >= {ram_warn:.2f}%")
    if percentages["disk"] >= disk_warn:
        alerts.append(f"DISK {percentages['disk']:.2f}% >= {disk_warn:.2f}%")
    return alerts


def format_report(data: dict, percentages: dict[str, float]) -> str:
    ts = data.get("timestamp", 0)
    dt_local = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone()
    time_str = dt_local.strftime("%Y-%m-%d %H:%M:%S %Z")

    cpu = data.get("cpu", {})
    mem = data.get("memory", {})
    stor = data.get("storage", {})

    ram_used_gb = to_gb(mem.get("used_bytes", 0))
    ram_avail_gb = to_gb(mem.get("available_bytes", 0))
    ram_total_gb = to_gb(mem.get("total_bytes", 0))

    stor_used_gb = to_gb(stor.get("used_bytes", 0))
    stor_avail_gb = to_gb(stor.get("available_bytes", 0))
    stor_total_gb = to_gb(stor.get("total_bytes", 0))

    return (
        f"[{time_str}] status={data.get('status', 'unknown')} | "
        f"CPU: {percentages['cpu']:.2f}% ({cpu.get('cores', 0)} cores, {cpu.get('processes', 0)} procs) | "
        f"RAM: {ram_used_gb:.2f}/{ram_total_gb:.2f} GB ({percentages['ram']:.1f}%, avail {ram_avail_gb:.2f} GB) | "
        f"Disk ({stor.get('mount', '/')}): {stor_used_gb:.2f}/{stor_total_gb:.2f} GB ({percentages['disk']:.1f}%, avail {stor_avail_gb:.2f} GB)"
    )


def rotate_log_if_needed(log_path: Path, max_bytes: int, keep_backups: int = 3) -> None:
    if max_bytes <= 0 or keep_backups < 0 or not log_path.exists():
        return
    if log_path.stat().st_size < max_bytes:
        return

    if keep_backups == 0:
        log_path.unlink(missing_ok=True)
        return

    for idx in range(keep_backups, 0, -1):
        older = Path(f"{log_path}.{idx}")
        newer = Path(f"{log_path}.{idx - 1}") if idx > 1 else log_path
        if idx == keep_backups and older.exists():
            older.unlink()
        if newer.exists():
            newer.replace(older)


def build_enriched_record(data: dict, percentages: dict[str, float], alerts: list[str]) -> dict:
    mem = data.get("memory", {})
    stor = data.get("storage", {})

    return {
        **data,
        "percentages": percentages,
        "alerts": alerts,
        "memory_gb": {
            "total": to_gb(mem.get("total_bytes", 0)),
            "available": to_gb(mem.get("available_bytes", 0)),
            "used": to_gb(mem.get("used_bytes", 0)),
        },
        "storage_gb": {
            "total": to_gb(stor.get("total_bytes", 0)),
            "used": to_gb(stor.get("used_bytes", 0)),
            "available": to_gb(stor.get("available_bytes", 0)),
        },
    }


class ResilientBuffer:
    def __init__(self, max_memory_items: int = 200, spool_path: Path = Path("telemetry_spool.jsonl")) -> None:
        self.recent: deque[dict] = deque(maxlen=max(1, max_memory_items))
        self.spool_path = spool_path

    def push_memory(self, record: dict) -> None:
        self.recent.append(record)

    def enqueue_spool(self, record: dict) -> None:
        with self.spool_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")

    def flush_to_log(self, log_path: Path, max_bytes: int = 0, keep_backups: int = 3) -> tuple[int, int]:
        if not self.spool_path.exists():
            return 0, 0

        raw_lines = self.spool_path.read_text(encoding="utf-8").splitlines()
        if not raw_lines:
            self.spool_path.unlink(missing_ok=True)
            return 0, 0

        remaining: list[str] = []
        flushed = 0

        for line in raw_lines:
            cleaned = line.strip()
            if not cleaned:
                continue
            try:
                rotate_log_if_needed(log_path, max_bytes=max_bytes, keep_backups=keep_backups)
                with log_path.open("a", encoding="utf-8") as out:
                    out.write(cleaned + "\n")
                flushed += 1
            except OSError:
                remaining.append(cleaned)

        if remaining:
            tmp_spool = self.spool_path.with_name(f"{self.spool_path.name}.tmp")
            tmp_spool.write_text("\n".join(remaining) + "\n", encoding="utf-8")
            tmp_spool.replace(self.spool_path)
        else:
            self.spool_path.unlink(missing_ok=True)

        return flushed, len(remaining)


def main() -> None:
    signal.signal(signal.SIGTERM, handle_sigterm)
    signal.signal(signal.SIGINT, handle_sigterm)

    parser = argparse.ArgumentParser(description="Schedule, alert, buffer, and log ./collector telemetry.")
    parser.add_argument("--binary", type=Path, default=Path("./collector"), help="Path to collector binary")
    parser.add_argument("--json-file", type=Path, default=Path("telemetry.json"), help="Output JSON file path")
    parser.add_argument("--log-file", type=Path, default=Path("telemetry_history.jsonl"), help="Append log path")
    parser.add_argument("--spool-file", type=Path, default=Path("telemetry_spool.jsonl"), help="Resilience spool path")
    parser.add_argument("--memory-buffer", type=int, default=200, help="Max recent records kept in memory")
    parser.add_argument("--mount", type=str, default="/", help="Target mount point")
    parser.add_argument("--delay-ms", type=int, default=500, help="CPU sample window in ms")
    parser.add_argument("--interval", type=float, default=5.0, help="Seconds between runs")
    parser.add_argument("--count", type=int, default=0, help="Number of samples (0 = run until stopped)")
    parser.add_argument("--cpu-warn", type=float, default=80.0, help="CPU usage alert threshold (%)")
    parser.add_argument("--ram-warn", type=float, default=80.0, help="RAM usage alert threshold (%)")
    parser.add_argument("--disk-warn", type=float, default=85.0, help="Disk usage alert threshold (%)")
    parser.add_argument(
        "--max-log-mb",
        type=float,
        default=10.0,
        help="Rotate JSONL log when size reaches this limit in MB (0 = disable rotation)",
    )
    parser.add_argument(
        "--keep-backups",
        type=int,
        default=3,
        help="Number of rotated .1, .2, ... log files to keep",
    )

    # Notification parameters (supports CLI flags and environment variables)
    parser.add_argument("--ntfy-url", type=str, default=os.environ.get("NTFY_URL", "https://ntfy.sh"))
    parser.add_argument("--ntfy-topic", type=str, default=os.environ.get("NTFY_TOPIC", ""))
    parser.add_argument("--ntfy-token", type=str, default=os.environ.get("NTFY_TOKEN", ""))
    parser.add_argument("--ntfy-priority", type=str, default=os.environ.get("NTFY_PRIORITY", "high"))
    parser.add_argument("--telegram-token", type=str, default=os.environ.get("TELEGRAM_BOT_TOKEN", ""))
    parser.add_argument("--telegram-chat-id", type=str, default=os.environ.get("TELEGRAM_CHAT_ID", ""))
    parser.add_argument("--webhook-url", type=str, default=os.environ.get("TELEMETRY_WEBHOOK_URL", ""))
    parser.add_argument("--webhook-token", type=str, default=os.environ.get("TELEMETRY_WEBHOOK_TOKEN", ""))
    parser.add_argument(
        "--alert-cooldown",
        type=float,
        default=300.0,
        help="Seconds before repeating notification for the same alert",
    )

    args = parser.parse_args()

    max_log_bytes = int(max(0.0, args.max_log_mb) * BYTES_PER_MB)
    keep_backups = max(0, args.keep_backups)
    buffer = ResilientBuffer(max_memory_items=args.memory_buffer, spool_path=args.spool_file)

    notifier = AlertNotifier(
        NotifierConfig(
            ntfy_url=args.ntfy_url,
            ntfy_topic=args.ntfy_topic,
            ntfy_token=args.ntfy_token,
            ntfy_priority=args.ntfy_priority,
            telegram_token=args.telegram_token,
            telegram_chat_id=args.telegram_chat_id,
            webhook_url=args.webhook_url,
            webhook_bearer_token=args.webhook_token,
            cooldown_sec=args.alert_cooldown,
        )
    )

    runs = 0
    try:
        while running and (args.count == 0 or runs < args.count):
            loop_start = time.monotonic()
            try:
                run_collector(args.binary, args.json_file, args.mount, args.delay_ms)
                with args.json_file.open("r", encoding="utf-8") as f:
                    payload = json.load(f)

                percentages = compute_usage_percentages(payload)
                alerts = evaluate_thresholds(
                    percentages,
                    cpu_warn=args.cpu_warn,
                    ram_warn=args.ram_warn,
                    disk_warn=args.disk_warn,
                )

                print(format_report(payload, percentages), flush=True)
                for msg in alerts:
                    print(f"  [ALERT] {msg}", flush=True)

                if alerts:
                    notify_errors = notifier.notify(alerts, percentages, payload)
                    for err in notify_errors:
                        print(f"  [WARN] notification failed ({err})", flush=True)

                record = build_enriched_record(payload, percentages, alerts)
                buffer.push_memory(record)
                buffer.enqueue_spool(record)

                try:
                    _, pending = buffer.flush_to_log(
                        args.log_file,
                        max_bytes=max_log_bytes,
                        keep_backups=keep_backups,
                    )
                    if pending > 0:
                        print(f"[WARN] {pending} telemetry record(s) still queued in {args.spool_file}", flush=True)
                except OSError as exc:
                    print(f"[WARN] log flush deferred ({exc}); queued in {args.spool_file}", flush=True)

            except subprocess.CalledProcessError as exc:
                print(f"[ERROR] collector exited with code {exc.returncode}", flush=True)
            except json.JSONDecodeError as exc:
                print(f"[ERROR] invalid JSON in {args.json_file}: {exc}", flush=True)
            except OSError as exc:
                print(f"[ERROR] I/O failure during telemetry cycle: {exc}", flush=True)

            runs += 1
            if args.count != 0 and runs >= args.count:
                break

            elapsed = time.monotonic() - loop_start
            sleep_for = max(0.0, args.interval - elapsed)
            
            # Sleep in short intervals to respond rapidly to SIGTERM/SIGINT
            sleep_until = time.monotonic() + sleep_for
            while running and time.monotonic() < sleep_until:
                time.sleep(min(0.2, max(0.0, sleep_until - time.monotonic())))

    finally:
        print("\nStopping telemetry monitor gracefully...")
        # Attempt one final flush before exiting
        try:
            buffer.flush_to_log(args.log_file, max_bytes=max_log_bytes, keep_backups=keep_backups)
        except Exception:
            pass


if __name__ == "__main__":
    main()