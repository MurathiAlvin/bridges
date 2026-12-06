# Bridges Telemetry System

A lightweight, high-reliability system telemetry pipeline built for Linux environments. It uses a compiled C++ binary for low-overhead metric collection via `/proc`, coupled with an event-driven Python orchestrator featuring atomic state snapshots, size-bounded log rotation, an in-memory & disk resilience buffer, and multi-channel alerting (`ntfy`, Telegram, and custom JSON webhooks).

---

## Component Architecture

* **`collector.cpp`**: C++17 system metrics parser reading `/proc/uptime`, `/proc/meminfo`, `/proc/stat`, and `/proc/mounts`. Generates atomic JSON snapshots using PID-suffixed temporary file replacement.
* **`monitor.py`**: Python 3.13 orchestrator managing sample execution, threshold evaluations, size-bounded log rotation (`telemetry_history.jsonl`), and signal handling (`SIGTERM`/`SIGINT`).
* **`notifier.py`**: Multi-channel alert module supporting **`ntfy`**, **Telegram Bot API**, and **JSON webhooks** with configurable alert cooldown suppression.
* **`summarize.py`**: CLI analytics utility for calculating metric averages and auditing past alerts across JSONL logs.

---

## Build & Dependencies

### Prerequisites
* Linux OS (Tested on Parrot OS)
* `g++` with C++17 support
* Python 3.10+

### Compilation
Compile the collector binary:
```bash
g++ -O2 -std=c++17 collector.cpp -o collector
