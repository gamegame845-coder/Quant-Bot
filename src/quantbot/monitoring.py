from __future__ import annotations

import json
import os
import smtplib
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from email.message import EmailMessage
from pathlib import Path
from typing import Protocol
from urllib.request import Request, urlopen


@dataclass(frozen=True)
class HealthCheck:
    name: str
    ok: bool
    message: str
    severity: str = "info"


@dataclass(frozen=True)
class HealthReport:
    timestamp: datetime
    checks: list[HealthCheck]

    @property
    def ok(self) -> bool:
        return all(check.ok for check in self.checks)

    @property
    def worst_severity(self) -> str:
        order = {"info": 0, "warning": 1, "error": 2}
        return max((check.severity for check in self.checks), key=lambda item: order.get(item, 0), default="info")


class EventLog:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, event: str, payload: dict | None = None, level: str = "info") -> None:
        row = {
            "timestamp": datetime.now(tz=UTC).isoformat(),
            "level": level,
            "event": event,
            "payload": payload or {},
        }
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")


class Notifier(Protocol):
    def send(self, title: str, message: str, level: str = "info") -> None:
        raise NotImplementedError


class ConsoleNotifier:
    def send(self, title: str, message: str, level: str = "info") -> None:
        print(f"[{level.upper()}] {title}: {message}")


@dataclass
class WebhookNotifier:
    url: str

    def send(self, title: str, message: str, level: str = "info") -> None:
        payload = json.dumps({"title": title, "message": message, "level": level}).encode("utf-8")
        request = Request(self.url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
        with urlopen(request, timeout=10):
            return


@dataclass
class TelegramNotifier:
    token: str
    chat_id: str

    def send(self, title: str, message: str, level: str = "info") -> None:
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        payload = json.dumps({"chat_id": self.chat_id, "text": f"[{level}] {title}\n{message}"}).encode("utf-8")
        request = Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
        with urlopen(request, timeout=10):
            return


@dataclass
class EmailNotifier:
    host: str
    port: int
    username: str
    password: str
    sender: str
    recipient: str

    def send(self, title: str, message: str, level: str = "info") -> None:
        email = EmailMessage()
        email["From"] = self.sender
        email["To"] = self.recipient
        email["Subject"] = f"[Quantbot {level}] {title}"
        email.set_content(message)
        with smtplib.SMTP_SSL(self.host, self.port, timeout=10) as server:
            server.login(self.username, self.password)
            server.send_message(email)


def notifier_from_env() -> Notifier:
    if os.getenv("TELEGRAM_BOT_TOKEN") and os.getenv("TELEGRAM_CHAT_ID"):
        return TelegramNotifier(os.environ["TELEGRAM_BOT_TOKEN"], os.environ["TELEGRAM_CHAT_ID"])
    if os.getenv("DISCORD_WEBHOOK_URL"):
        return WebhookNotifier(os.environ["DISCORD_WEBHOOK_URL"])
    if os.getenv("ALERT_WEBHOOK_URL"):
        return WebhookNotifier(os.environ["ALERT_WEBHOOK_URL"])
    if os.getenv("SMTP_HOST") and os.getenv("ALERT_EMAIL_TO"):
        return EmailNotifier(
            host=os.environ["SMTP_HOST"],
            port=int(os.getenv("SMTP_PORT", "465")),
            username=os.getenv("SMTP_USERNAME", ""),
            password=os.getenv("SMTP_PASSWORD", ""),
            sender=os.getenv("ALERT_EMAIL_FROM", os.getenv("SMTP_USERNAME", "quantbot@example.com")),
            recipient=os.environ["ALERT_EMAIL_TO"],
        )
    return ConsoleNotifier()


def alert_health(report: HealthReport, notifier: Notifier | None = None) -> None:
    if report.ok:
        return
    notifier = notifier or notifier_from_env()
    problems = [check.message for check in report.checks if not check.ok]
    notifier.send("Quantbot 점검 필요", "\n".join(problems), level=report.worst_severity)


def build_health_report(
    *,
    data_rows: int,
    candidate_count: int,
    order_count: int,
    live_enabled: bool,
    risk_reason: str = "",
) -> HealthReport:
    checks = [
        HealthCheck(
            name="price_data",
            ok=data_rows > 0,
            message="가격 자료 수신 정상" if data_rows > 0 else "가격 자료가 비어 있습니다",
            severity="info" if data_rows > 0 else "error",
        ),
        HealthCheck(
            name="candidate_scan",
            ok=candidate_count > 0,
            message=f"후보 {candidate_count}개 확인" if candidate_count > 0 else "조건에 맞는 후보가 없습니다",
            severity="info" if candidate_count > 0 else "warning",
        ),
        HealthCheck(
            name="paper_safety",
            ok=not live_enabled,
            message="모의 주문 모드" if not live_enabled else "실거래 허용 상태입니다",
            severity="info" if not live_enabled else "warning",
        ),
        HealthCheck(
            name="risk_guard",
            ok=not risk_reason,
            message=risk_reason or "위험 관리 정상",
            severity="warning" if risk_reason else "info",
        ),
        HealthCheck(
            name="orders",
            ok=order_count >= 0,
            message=f"주문 후보 {order_count}개",
            severity="info",
        ),
    ]
    return HealthReport(timestamp=datetime.now(tz=UTC), checks=checks)


def serialize_health(report: HealthReport) -> dict:
    return {
        "timestamp": report.timestamp.isoformat(),
        "ok": report.ok,
        "worstSeverity": report.worst_severity,
        "checks": [asdict(check) for check in report.checks],
    }
