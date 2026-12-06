import json
import re
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field


@dataclass
class NotifierConfig:
    # Base server URL (do NOT include the topic here)
    ntfy_url: str = "https://ntfy.sh"
    # Pick a unique, hard-to-guess topic name so strangers can't view your alerts
    ntfy_topic: str = "murathi-parrot-bridge-9482"
    # Leave empty unless you locked your topic with an ntfy account/server token
    ntfy_token: str = ""
    ntfy_priority: str = "high"
    ntfy_tags: str = "warning,computer"

    # Optional generic JSON webhook (leave empty if unused)
    webhook_url: str = ""
    webhook_bearer_token: str = ""

    # Minimum seconds before repeating the same type of alert
    cooldown_sec: float = 300.0
    timeout_sec: float = 5.0


@dataclass
class AlertNotifier:
    config: NotifierConfig
    last_sent_by_alert: dict[str, float] = field(default_factory=dict)

    @staticmethod
    def _normalize_key(msg: str) -> str:
        """Strip dynamic numbers so 'CPU 91.2%' and 'CPU 94.8%' share the same cooldown."""
        return re.sub(r"\d+(\.\d+)?", "#", msg).strip()

    def _filter_by_cooldown(self, alerts: list[str], now: float) -> list[str]:
        if self.config.cooldown_sec <= 0:
            return list(alerts)

        eligible: list[str] = []
        for msg in alerts:
            key = self._normalize_key(msg)
            prev = self.last_sent_by_alert.get(key)
            if prev is None or (now - prev) >= self.config.cooldown_sec:
                eligible.append(msg)
        return eligible

    def _mark_sent(self, alerts: list[str], now: float) -> None:
        for msg in alerts:
            key = self._normalize_key(msg)
            self.last_sent_by_alert[key] = now

    def _post_json(self, url: str, payload: dict, extra_headers: dict[str, str] | None = None) -> None:
        headers = {"Content-Type": "application/json"}
        if extra_headers:
            headers.update(extra_headers)
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=self.config.timeout_sec) as resp:
            if resp.status < 200 or resp.status >= 300:
                raise urllib.error.HTTPError(url, resp.status, f"HTTP {resp.status}", resp.headers, None)

    def _send_ntfy(self, host: str, alerts: list[str], percentages: dict[str, float]) -> None:
        if not self.config.ntfy_topic.strip():
            return

        base = self.config.ntfy_url.rstrip("/")
        topic = self.config.ntfy_topic.strip().lstrip("/")
        url = f"{base}/{topic}"

        body = (
            f"Host: {host}\n"
            f"CPU: {percentages.get('cpu', 0.0):.2f}% | "
            f"RAM: {percentages.get('ram', 0.0):.2f}% | "
            f"Disk: {percentages.get('disk', 0.0):.2f}%\n"
            f"Alerts: " + "; ".join(alerts)
        )
        headers = {
            "Title": f"Telemetry Alert on {host}",
            "Priority": self.config.ntfy_priority,
            "Tags": self.config.ntfy_tags,
        }
        if self.config.ntfy_token.strip():
            headers["Authorization"] = f"Bearer {self.config.ntfy_token.strip()}"

        req = urllib.request.Request(url, data=body.encode("utf-8"), headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=self.config.timeout_sec) as resp:
            if resp.status < 200 or resp.status >= 300:
                raise urllib.error.HTTPError(url, resp.status, f"HTTP {resp.status}", resp.headers, None)

    def _send_webhook(self, host: str, alerts: list[str], percentages: dict[str, float], payload: dict) -> None:
        url = self.config.webhook_url.strip()
        if not url:
            return

        headers: dict[str, str] = {}
        if self.config.webhook_bearer_token.strip():
            headers["Authorization"] = f"Bearer {self.config.webhook_bearer_token.strip()}"

        body = {
            "host": host,
            "timestamp": payload.get("timestamp"),
            "status": payload.get("status"),
            "percentages": percentages,
            "alerts": alerts,
        }
        self._post_json(url, body, extra_headers=headers)

    def notify(self, alerts: list[str], percentages: dict[str, float], payload: dict) -> list[str]:
        if not alerts:
            return []

        now = time.monotonic()
        eligible = self._filter_by_cooldown(alerts, now)
        if not eligible:
            return []

        host = socket.gethostname()
        errors: list[str] = []

        try:
            self._send_ntfy(host, eligible, percentages)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            errors.append(f"ntfy: {exc}")

        try:
            self._send_webhook(host, eligible, percentages, payload)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            errors.append(f"webhook: {exc}")

        # Only start the cooldown timer if sending actually succeeded
        if not errors:
            self._mark_sent(eligible, now)

        return errors


# Quick standalone test: run `python3 notifier.py` to verify ntfy delivery
if __name__ == "__main__":
    notifier = AlertNotifier(NotifierConfig())
    test_errors = notifier.notify(
        alerts=["Test alert: High CPU usage (92.5%)"],
        percentages={"cpu": 92.5, "ram": 64.1, "disk": 48.0},
        payload={"timestamp": int(time.time()), "status": "warning"},
    )
    if test_errors:
        print("Failed:", test_errors)
    else:
        print(f"Sent! Check https://ntfy.sh{notifier.config.ntfy_topic}")
