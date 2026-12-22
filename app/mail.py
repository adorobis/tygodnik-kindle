"""Wysyłka przez Gmail."""
import smtplib
import ssl
import time
from email.message import EmailMessage

HOST, PORT = "smtp.gmail.com", 465
RETRY = 5.0  # sekundy przed pierwszą ponowną próbą


class MailAuthError(Exception):
    pass


def retry(action):
    for attempt in range(4):
        try:
            return action()
        except OSError:
            if attempt == 3:
                raise
            time.sleep(RETRY * 3 ** attempt)


def _connect(cfg):
    # Ponawiamy tylko samo połączenie, więc nic nie wyśle się dwa razy.
    smtp = retry(lambda: smtplib.SMTP_SSL(HOST, PORT, timeout=120, context=ssl.create_default_context()))
    try:
        smtp.login(cfg["GMAIL_ADDRESS"], cfg["GMAIL_APP_PASSWORD"])
    except smtplib.SMTPAuthenticationError as e:
        smtp.close()
        raise MailAuthError("Gmail odrzucił logowanie (sprawdź GMAIL_ADDRESS i GMAIL_APP_PASSWORD)") from e
    return smtp


def check(cfg):
    _connect(cfg).quit()


def _message(cfg, to, subject, text):
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = cfg["GMAIL_ADDRESS"], to, subject
    msg.set_content(text)
    return msg


def send_epub(cfg, title, filename, data):
    msg = _message(cfg, cfg["KINDLE_EMAIL"], title, title)
    msg.add_attachment(data, maintype="application", subtype="epub+zip", filename=filename)
    with _connect(cfg) as smtp:
        smtp.send_message(msg)


def notify(cfg, subject, text):
    with _connect(cfg) as smtp:
        smtp.send_message(_message(cfg, cfg["GMAIL_ADDRESS"], subject, text))
