"""Email transport: IMAP inbound, SMTP outbound, optional Sent copy.

The account is a dedicated mailbox.  Tenant routing is by account, so the
mailbox itself is the routing key.  Replies keep the thread via Message-ID,
In-Reply-To and References; a copy is appended to the mailbox Sent folder so
the conversation stays visible to the sales/onboarding team.
"""

from __future__ import annotations

import email
import imaplib
import logging
import re
import smtplib
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.header import decode_header, make_header
from email.message import EmailMessage, Message
from email.utils import formatdate, getaddresses, make_msgid, parseaddr

from packages.messaging.base import SendResult

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class EmailInbound:
    message_id: str
    in_reply_to: str
    references: str
    from_email: str
    from_name: str
    subject: str
    text: str
    date: str
    uid: str
    auto: bool = False


@dataclass(frozen=True)
class EmailPollResult:
    messages: list[EmailInbound] = field(default_factory=list)
    uidvalidity: str = ""
    last_uid: int = 0
    baseline: bool = False


_HEADER_WS = re.compile(r"[\r\n\t]+")


def _clean_header(value: object) -> str:
    """Collapse folded header whitespace and block CR/LF header injection."""
    return _HEADER_WS.sub(" ", str(value or "")).strip()


def _header(value: object) -> str:
    if value is None:
        return ""
    try:
        return _clean_header(make_header(decode_header(str(value))))
    except Exception:  # noqa: BLE001 - malformed headers must not stop mail
        return _clean_header(value)


def _html_to_text(value: str) -> str:
    value = re.sub(r"(?i)<br\s*/?>", "\n", value)
    value = re.sub(r"(?i)</p\s*>", "\n", value)
    value = re.sub(r"<[^>]+>", "", value)
    return value.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")


def _part_text(part: Message) -> str:
    try:
        payload = part.get_payload(decode=True)
    except Exception:  # noqa: BLE001
        return ""
    if payload is None:
        value = part.get_payload()
        return str(value) if isinstance(value, str) else ""
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, "replace")
    except (LookupError, UnicodeDecodeError):
        return payload.decode("utf-8", "replace")


def _body_text(message: Message) -> str:
    plain: list[str] = []
    html: list[str] = []
    parts = message.walk() if message.is_multipart() else [message]
    for part in parts:
        if part.get_content_type() == "text/plain" and not part.get_filename():
            plain.append(_part_text(part))
        elif part.get_content_type() == "text/html" and not part.get_filename():
            html.append(_part_text(part))
    raw = "\n".join(plain).strip() if plain else _html_to_text("\n".join(html))
    lines = []
    for line in raw.splitlines():
        if line.lstrip().startswith(">"):
            continue
        if line.strip().lower().startswith("on ") and line.rstrip().lower().endswith("wrote:"):
            break
        lines.append(line)
    return "\n".join(lines).strip()[:12000]


def parse_email(raw: bytes, *, uid: str = "") -> EmailInbound | None:
    try:
        message = email.message_from_bytes(raw)
    except Exception:  # noqa: BLE001
        logger.warning("email: could not parse message uid=%s", uid)
        return None
    from_name, from_email = parseaddr(_header(message.get("From")))
    from_email = (from_email or "").strip().lower()
    if not from_email:
        return None
    message_id = _header(message.get("Message-ID"))
    if not message_id:
        message_id = f"<uid-{uid or uuid.uuid4().hex}@spootnik.local>"
    auto_submitted = _header(message.get("Auto-Submitted")).lower()
    precedence = _header(message.get("Precedence")).lower()
    report_type = str(message.get_param("report-type") or "").lower()
    auto = bool(
        (auto_submitted and auto_submitted != "no")
        or precedence in {"bulk", "list", "junk"}
        or _header(message.get("X-Sputnik-Auto"))
        or _header(message.get("List-Id"))
        or _header(message.get("X-Autoreply"))
        or report_type in {"dmarc", "arf"}
    )
    text = _body_text(message)
    if not text and not auto:
        return None
    return EmailInbound(
        message_id=message_id,
        in_reply_to=_header(message.get("In-Reply-To")),
        references=_header(message.get("References")),
        from_email=from_email,
        from_name=_header(from_name),
        subject=_header(message.get("Subject")),
        text=text,
        date=_header(message.get("Date")),
        uid=uid,
        auto=auto,
    )


class EmailAdapter:
    channel = "email"

    def __init__(
        self,
        *,
        address: str,
        smtp_host: str,
        smtp_port: int = 465,
        smtp_username: str = "",
        smtp_password: str = "",
        smtp_security: str = "ssl",
        from_address: str = "",
        from_name: str = "ИИ-помощник «Спутник»",
        imap_host: str = "",
        imap_port: int = 993,
        imap_username: str = "",
        imap_password: str = "",
        imap_ssl: bool = True,
        sent_folder: str = "Sent",
        timeout: float = 20.0,
    ) -> None:
        self._address = address.strip().lower()
        self._smtp_host = smtp_host.strip()
        self._smtp_port = int(smtp_port)
        self._smtp_username = smtp_username.strip()
        self._smtp_password = smtp_password
        self._smtp_security = smtp_security.strip().lower()
        self._from_address = (from_address or address).strip()
        self._from_name = from_name.strip() or "ИИ-помощник «Спутник»"
        self._imap_host = imap_host.strip()
        self._imap_port = int(imap_port)
        self._imap_username = imap_username.strip()
        self._imap_password = imap_password
        self._imap_ssl = imap_ssl
        self._sent_folder = sent_folder.strip() or "Sent"
        self._timeout = timeout

    @property
    def configured(self) -> bool:
        return bool(
            self._address
            and self._smtp_host
            and self._from_address
            and self._imap_host
            and (not self._imap_username or self._imap_password)
        )

    @property
    def address(self) -> str:
        return self._address

    def _smtp(self):
        if self._smtp_security == "ssl":
            return smtplib.SMTP_SSL(self._smtp_host, self._smtp_port, timeout=self._timeout)
        return smtplib.SMTP(self._smtp_host, self._smtp_port, timeout=self._timeout)

    def _imap(self):
        if self._imap_ssl:
            return imaplib.IMAP4_SSL(self._imap_host, self._imap_port, timeout=self._timeout)
        return imaplib.IMAP4(self._imap_host, self._imap_port, timeout=self._timeout)

    def _append_sent(self, message: EmailMessage) -> None:
        if not self._imap_host:
            return
        client = self._imap()
        try:
            client.login(self._imap_username, self._imap_password)
            client.append(
                self._sent_folder,
                "\\Seen",
                imaplib.Time2Internaldate(time.time()),
                message.as_bytes(),
            )
        finally:
            try:
                client.logout()
            except Exception:  # noqa: BLE001
                pass

    def send_text(
        self,
        external_id: str,
        text: str,
        *,
        reply_to: str = "",
        subject: str = "",
        in_reply_to: str = "",
        references: str = "",
        message_id: str = "",
    ) -> SendResult:
        to_email = _clean_header(external_id)
        if not to_email:
            return SendResult.failed("email recipient is empty")
        if not self.configured:
            return SendResult.failed("email transport is not configured")
        domain = self._from_address.partition("@")[2] or "spootnik.online"
        mid = _clean_header(message_id or make_msgid(domain=domain))
        message = EmailMessage()
        message["From"] = _clean_header(f"{self._from_name} <{self._from_address}>")
        message["To"] = to_email
        message["Subject"] = _clean_header(subject) or "ИИ-помощник «Спутник»"
        message["Date"] = formatdate(localtime=True)
        message["Message-ID"] = mid
        message["Reply-To"] = _clean_header(reply_to or self._from_address)
        if in_reply_to:
            message["In-Reply-To"] = _clean_header(in_reply_to)
        if references:
            message["References"] = _clean_header(references)
        message["X-Sputnik-Auto"] = "1"
        message.set_content(text[:20000])
        try:
            with self._smtp() as client:
                if self._smtp_security == "starttls":
                    client.starttls()
                if self._smtp_username:
                    client.login(self._smtp_username, self._smtp_password)
                client.send_message(message)
        except Exception as exc:  # noqa: BLE001 - transport errors are retryable
            logger.warning("email send failed to %s: %s", to_email, exc)
            return SendResult.failed(str(exc))
        try:
            self._append_sent(message)
        except Exception:  # noqa: BLE001 - the answer was sent; Sent copy is best-effort
            logger.exception("email: could not append sent copy")
        return SendResult.sent(mid)

    def _uidvalidity(self, client: imaplib.IMAP4) -> str:
        try:
            status = client.status("INBOX", "(UIDVALIDITY)")
            text = b" ".join(part for part in status[1] if isinstance(part, bytes))
            match = re.search(rb"UIDVALIDITY\s+(\d+)", text)
            if match:
                return match.group(1).decode()
        except Exception:  # noqa: BLE001
            pass
        return ""

    def poll(self, *, last_uid: int = 0, uidvalidity: str = "") -> EmailPollResult:
        if not self._imap_host:
            return EmailPollResult(uidvalidity=uidvalidity, last_uid=last_uid)
        client = self._imap()
        try:
            client.login(self._imap_username, self._imap_password)
            typ, _ = client.select("INBOX", readonly=True)
            if typ != "OK":
                return EmailPollResult(uidvalidity=uidvalidity, last_uid=last_uid)
            current_uidvalidity = self._uidvalidity(client) or uidvalidity or "0"
            typ, data = client.uid("SEARCH", None, "ALL")
            all_uids = [int(item) for item in (data[0] or b"").split()] if typ == "OK" and data else []
            latest = max(all_uids, default=0)
            baseline = not uidvalidity or (current_uidvalidity and current_uidvalidity != uidvalidity)
            if baseline:
                return EmailPollResult(
                    uidvalidity=current_uidvalidity,
                    last_uid=latest,
                    baseline=True,
                )
            if latest <= last_uid:
                return EmailPollResult(
                    uidvalidity=current_uidvalidity,
                    last_uid=last_uid,
                )
            messages: list[EmailInbound] = []
            for uid in [item for item in all_uids if item > last_uid]:
                try:
                    typ, fetched = client.uid("FETCH", str(uid), "(BODY.PEEK[])")
                except Exception:  # noqa: BLE001
                    logger.exception("email: fetch failed uid=%s", uid)
                    continue
                if typ != "OK" or not fetched:
                    continue
                raw = b""
                for item in fetched:
                    if isinstance(item, tuple) and len(item) > 1 and isinstance(item[1], bytes):
                        raw = item[1]
                        break
                if not raw:
                    continue
                parsed = parse_email(raw, uid=str(uid))
                if parsed is None:
                    continue
                if parsed.auto or parsed.from_email == self._address:
                    continue
                messages.append(parsed)
            return EmailPollResult(
                messages=messages,
                uidvalidity=current_uidvalidity,
                last_uid=latest,
                baseline=False,
            )
        finally:
            try:
                client.logout()
            except Exception:  # noqa: BLE001
                pass


class MockEmailAdapter:
    channel = "email"

    def __init__(self, address: str = "") -> None:
        self._address = address
        self.sent: list[dict] = []

    @property
    def configured(self) -> bool:
        return True

    @property
    def address(self) -> str:
        return self._address

    def send_text(self, external_id: str, text: str, **kwargs) -> SendResult:
        mid = f"<mock-mail-{uuid.uuid4().hex[:12]}@spootnik.local>"
        self.sent.append({"to": external_id, "text": text, **kwargs, "message_id": mid})
        return SendResult.mock(mid)

    def poll(self, *, last_uid: int = 0, uidvalidity: str = "") -> EmailPollResult:
        return EmailPollResult(uidvalidity=uidvalidity or "mock", last_uid=last_uid, baseline=not uidvalidity)
