"""Plain-text email through any SMTP service."""

import logging
import smtplib
import ssl
from email.message import EmailMessage

from app.config import get_settings

logger = logging.getLogger(__name__)


def send_email(to: str, subject: str, body: str) -> None:
    """Runs after the response is sent, so a slow mail server delays nobody and its timing does
    not reveal which accounts exist. A failure is logged; the user can ask for another email."""
    settings = get_settings()
    if settings.email_provider == "log":
        logger.warning("email.not_sent", extra={"to": to, "subject": subject, "body": body})
        return
    message = EmailMessage()
    message["From"] = settings.email_from
    message["To"] = to
    message["Subject"] = subject
    message.set_content(body)
    try:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as server:
            if settings.smtp_starttls:
                server.starttls(context=ssl.create_default_context())
            if settings.smtp_username and settings.smtp_password:
                server.login(settings.smtp_username, settings.smtp_password.get_secret_value())
            server.send_message(message, to_addrs=[to])
    except (OSError, smtplib.SMTPException) as error:
        logger.error("email.failed", extra={"error_type": type(error).__name__})
