"""Outgoing email (SMTP), configured on the Administration > Email delivery page."""
import asyncio
import html
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

from . import security as sec
from .db import get_setting, put_setting

SETTING_KEY = "smtp"
SECURITY_MODES = ("starttls", "tls", "none")
DEFAULTS = {"enabled": False, "host": "", "port": 587, "security": "starttls", "verify_tls": True,
            "username": "", "password_enc": "", "from_address": "", "from_name": "Redis Cluster Manager",
            "base_url": "", "invite_hours": 72, "timeout": 15}


class MailError(Exception):
    pass


def load(db) -> dict:
    return {**DEFAULTS, **(get_setting(db, SETTING_KEY) or {})}


def public_view(cfg: dict) -> dict:
    """Settings as shown in the UI: never the password, only whether one is stored."""
    out = {k: v for k, v in cfg.items() if k != "password_enc"}
    out["password_set"] = bool(cfg.get("password_enc"))
    out["configured"] = bool(cfg.get("enabled") and cfg.get("host") and cfg.get("from_address"))
    return out


def save(db, new: dict, username: str) -> dict:
    """Merge and store settings. password: None = keep, "" = clear, other = replace."""
    cfg = load(db)
    password = new.pop("password", None)
    cfg.update({k: v for k, v in new.items() if k in DEFAULTS and k != "password_enc"})
    if password is not None:
        cfg["password_enc"] = sec.encrypt(password) if password else ""
    if cfg["security"] not in SECURITY_MODES:
        raise MailError("Unknown security mode")
    if cfg["enabled"] and (not cfg["host"] or not cfg["from_address"]):
        raise MailError("Enter the SMTP server and the sender address")
    cfg["base_url"] = cfg["base_url"].strip().rstrip("/")
    if cfg["base_url"] and not cfg["base_url"].startswith(("http://", "https://")):
        raise MailError("The web UI address must start with http:// or https://")
    put_setting(db, SETTING_KEY, cfg, username)
    return cfg


def _send_sync(cfg: dict, msg: EmailMessage) -> None:
    ctx = ssl.create_default_context()
    if not cfg["verify_tls"]:
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    host, port, timeout = cfg["host"], int(cfg["port"]), float(cfg.get("timeout") or 15)
    try:
        if cfg["security"] == "tls":
            server = smtplib.SMTP_SSL(host, port, timeout=timeout, context=ctx)
        else:
            server = smtplib.SMTP(host, port, timeout=timeout)
        with server:
            server.ehlo()
            if cfg["security"] == "starttls":
                if not server.has_extn("starttls"):
                    raise MailError("The server does not offer STARTTLS; choose another security mode")
                server.starttls(context=ctx)
                server.ehlo()
            if cfg["username"]:
                server.login(cfg["username"], sec.decrypt(cfg["password_enc"]) or "")
            server.send_message(msg)
    except MailError:
        raise
    except smtplib.SMTPAuthenticationError as e:
        raise MailError(f"The SMTP server rejected the username or password ({e.smtp_code})") from e
    except smtplib.SMTPRecipientsRefused as e:
        raise MailError(f"The SMTP server refused the recipient: {', '.join(e.recipients)}") from e
    except smtplib.SMTPException as e:
        raise MailError(f"SMTP error: {e}") from e
    except ssl.SSLError as e:
        raise MailError(f"TLS error talking to {host}:{port}: {e.reason or e}") from e
    except OSError as e:
        raise MailError(f"Could not connect to {host}:{port}: {e}") from e


async def send(cfg: dict, to: str, subject: str, text: str, html_body: str | None = None) -> None:
    if not (cfg.get("enabled") and cfg.get("host") and cfg.get("from_address")):
        raise MailError("Email delivery is not set up (Administration > Email delivery)")
    msg = EmailMessage()
    msg["From"] = formataddr((cfg["from_name"] or "", cfg["from_address"]))
    msg["To"] = to
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain=cfg["from_address"].rpartition("@")[2] or None)
    msg.set_content(text)
    if html_body:
        msg.add_alternative(html_body, subtype="html")
    await asyncio.to_thread(_send_sync, cfg, msg)


# ------------------------------------------------------------------ messages
def _html(title: str, paragraphs: list[str], button: tuple[str, str] | None = None, footer: str = "") -> str:
    btn = (f'<p style="margin:24px 0"><a href="{html.escape(button[1])}" style="background:#d63c3c;color:#fff;'
           f'padding:10px 18px;border-radius:6px;text-decoration:none;font-weight:600">{html.escape(button[0])}</a></p>'
           if button else "")
    body = "".join(f'<p style="margin:0 0 12px">{p}</p>' for p in paragraphs)
    return (f'<!DOCTYPE html><html><body style="font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;'
            f'color:#1c2330;background:#f4f6f9;padding:24px"><div style="max-width:520px;margin:auto;background:#fff;'
            f'border:1px solid #e2e6ec;border-radius:10px;padding:24px"><h2 style="margin:0 0 16px;font-size:18px">'
            f'{html.escape(title)}</h2>{body}{btn}<p style="color:#677285;font-size:12px;margin-top:24px">'
            f'{footer}</p></div></body></html>')


def invite_message(username: str, invited_by: str, role: str, link: str, hours: int) -> tuple[str, str, str]:
    subject = "You're invited to Redis Cluster Manager"
    text = (f"Hello,\n\n{invited_by} has created an account for you on Redis Cluster Manager.\n\n"
            f"Username: {username}\nRole: {role}\n\n"
            f"Open this link to choose your password and sign in:\n{link}\n\n"
            f"The link can be used once and expires in {hours} hours. If you weren't expecting this, "
            f"you can ignore this email.\n")
    e = html.escape
    body = _html("You're invited", [
        f"<b>{e(invited_by)}</b> has created an account for you on Redis Cluster Manager.",
        f"Username: <b>{e(username)}</b><br>Role: {e(role)}",
        "Choose your password to finish setting up your account.",
    ], ("Set your password", link),
        f"This link can be used once and expires in {hours} hours. If you weren't expecting this, "
        f"you can ignore this email.<br>{e(link)}")
    return subject, text, body


def reset_message(username: str, sent_by: str, link: str, hours: int) -> tuple[str, str, str]:
    subject = "Reset your Redis Cluster Manager password"
    text = (f"Hello {username},\n\n{sent_by} sent you a link to set a new password for Redis Cluster Manager.\n\n"
            f"Open this link to choose a new password:\n{link}\n\n"
            f"The link can be used once and expires in {hours} hours. Your current password keeps working "
            f"until you use it. If you weren't expecting this, you can ignore this email.\n")
    e = html.escape
    body = _html("Reset your password", [
        f"Hello <b>{e(username)}</b>,",
        f"<b>{e(sent_by)}</b> sent you a link to set a new password for Redis Cluster Manager.",
    ], ("Choose a new password", link),
        f"This link can be used once and expires in {hours} hours. Your current password keeps working until "
        f"you use it. If you weren't expecting this, you can ignore this email.<br>{e(link)}")
    return subject, text, body


def test_message(sent_by: str) -> tuple[str, str, str]:
    subject = "Redis Cluster Manager test email"
    text = f"This is a test email sent by {sent_by} from Redis Cluster Manager. Email delivery works.\n"
    return subject, text, _html("Email delivery works", [
        f"This is a test email sent by <b>{html.escape(sent_by)}</b> from Redis Cluster Manager."])
