"""
Tafuta settings za email zinazofanya kazi, tuma email ya majaribio, kisha ziandike kwenye .env.
Endesha kwenye server, ndani ya folda yenye manage.py:

    python setup_email.py katika@mfano.com
"""
import getpass
import shutil
import smtplib
import sys
from email.message import EmailMessage

from project.env import ENV_FILE, env, load_env_file

ACCOUNT = "info@ihalulafinance.com"


def connect(host, port, security, user, password):
    if security == "ssl":
        server = smtplib.SMTP_SSL(host, port, timeout=12)
    else:
        server = smtplib.SMTP(host, port, timeout=12)
    try:
        if security == "tls":
            server.starttls()
        if user:
            server.login(user, password)
    except Exception:
        server.close()
        raise
    return server


def candidates():
    found = []
    if env("EMAIL_HOST") and "twcc" not in env("EMAIL_HOST"):
        security = "ssl" if env("EMAIL_USE_SSL").lower() == "true" else \
            "tls" if env("EMAIL_USE_TLS").lower() == "true" else "plain"
        found.append((env("EMAIL_HOST"), int(env("EMAIL_PORT", "587")), security, True))
    for host in ("mail.ihalulafinance.com", "ihalulafinance.com", "localhost"):
        found += [(host, 465, "ssl", True), (host, 587, "tls", True)]
    # The mail server on the same hosting account, the last resort.
    found += [("localhost", 25, "plain", True), ("localhost", 25, "plain", False)]
    return list(dict.fromkeys(found))


def write_env(values):
    lines = ENV_FILE.read_text(encoding="utf-8").splitlines() if ENV_FILE.is_file() else []
    if lines:
        shutil.copy2(ENV_FILE, str(ENV_FILE) + ".backup")
    # Every old line goes: when a key appears twice, the FIRST one wins.
    kept = [l for l in lines if l.split("=")[0].strip().replace("export ", "") not in values]
    kept += ["", "# Email (imeandikwa na setup_email.py)"] + [f'{k}="{v}"' for k, v in values.items()]
    ENV_FILE.write_text("\n".join(kept) + "\n", encoding="utf-8")


def main():
    load_env_file()
    to = sys.argv[1] if len(sys.argv) > 1 else ACCOUNT
    password = env("EMAIL_HOST_PASSWORD") if env("EMAIL_HOST_USER").lower() == ACCOUNT else ""
    if not password:
        password = getpass.getpass(f"Password ya {ACCOUNT}: ")
    for host, port, security, auth in candidates():
        print(f"Najaribu {host}:{port} ({security}{'' if auth else ', bila login'}) ... ", end="", flush=True)
        try:
            server = connect(host, port, security, ACCOUNT if auth else "", password)
            message = EmailMessage()
            message["Subject"] = "Jaribio la email - Ihalula Staff"
            message["From"], message["To"] = ACCOUNT, to
            message.set_content("Email ya mfumo inafanya kazi.")
            with server:
                server.send_message(message)
        except smtplib.SMTPAuthenticationError:
            print("PASSWORD IMEKATALIWA. Hakikisha password ya email kwenye cPanel.")
            return 1  # trying again would only get the account locked
        except Exception as error:
            print(f"imeshindikana: {error}")
            continue
        print("IMEFANIKIWA")
        write_env({
            "EMAIL_MODE": "smtp", "EMAIL_HOST": host, "EMAIL_PORT": port,
            "EMAIL_USE_SSL": str(security == "ssl").lower(), "EMAIL_USE_TLS": str(security == "tls").lower(),
            "EMAIL_HOST_USER": ACCOUNT if auth else "", "EMAIL_HOST_PASSWORD": password if auth else "",
            "DEFAULT_FROM_EMAIL": f"Ihalula Staff <{ACCOUNT}>",
        })
        restart = ENV_FILE.parent / "tmp" / "restart.txt"
        if restart.parent.is_dir():
            restart.touch()
        print(f"\n.env imeandikwa na app ime-restart. Angalia inbox/spam ya {to}.")
        return 0
    print("\nHakuna iliyofanya kazi. Nitumie maandishi yote yaliyotokea hapo juu.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
