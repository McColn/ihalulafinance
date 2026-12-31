"""
Settings from a `.env` file in the project folder (next to manage.py).

Each line is KEY=value. Blank lines and lines starting with # are ignored, and
values may be in single or double quotes. A variable that is already set in the
real environment (e.g. by the server or the terminal) wins over the file, so
production can set secrets without a file at all.

Copy `.env.example` to `.env` and edit it. Never commit `.env`: it holds passwords.
"""
import os
from pathlib import Path

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


def load_env_file(path=ENV_FILE):
    """Read KEY=value lines into os.environ (existing variables are kept). Returns True if the file exists."""
    if not path.is_file():
        return False
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if key.startswith("export "):
            key = key[7:].strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        elif " #" in value:                     # KEY=value  # comment
            value = value.split(" #", 1)[0].rstrip()
        os.environ.setdefault(key, value)
    return True


def env(key, default=""):
    """The variable's value; an unset or empty one (KEY=) gives the default."""
    value = os.environ.get(key, "")
    return value if value.strip() else default


def env_bool(key, default=False):
    value = os.environ.get(key)
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def env_int(key, default):
    value = os.environ.get(key, "").strip()
    return int(value) if value else default


def env_list(key, default=()):
    value = os.environ.get(key, "").strip()
    return [part.strip() for part in value.split(",") if part.strip()] if value else list(default)
