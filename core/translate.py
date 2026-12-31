"""
Kiswahili for the finished HTML page: whole phrases are looked up in core/sw.py.
Only text that matches a phrase exactly (or one of the patterns) changes, so names
and what people typed stay as they are. To add a translation, edit core/sw.py.
"""
import html
import re

from .sw import PATTERNS, PHRASES

TOKEN = re.compile(
    r"""(<!--.*?-->|<(?:script|style|textarea)\b(?:[^<>"']|"[^"]*"|'[^']*')*>.*?</(?:script|style|textarea)>"""
    r"""|</?[a-zA-Z!](?:[^<>"']|"[^"]*"|'[^']*')*>)""", re.S)
ATTRS = re.compile(r'\b(placeholder|title|aria-label|alt|data-loading-text|data-confirm-title|data-confirm|'
                   r'data-confirm-message|data-confirm-label)="([^"]*)"')


def _norm(text):
    return " ".join(text.split())


_PHRASES = {_norm(k): v for k, v in PHRASES.items()}
_PATTERNS = [(re.compile(p), r) for p, r in PATTERNS]


def phrase(text):
    """The Kiswahili for one piece of text, or None when there is none."""
    key = _norm(html.unescape(text))
    if not key:
        return None
    if key in _PHRASES:
        return _PHRASES[key]
    for prefix in ("· ", "— "):
        if key.startswith(prefix) and key[2:] in _PHRASES:
            return prefix + _PHRASES[key[2:]]
    for pattern, replacement in _PATTERNS:
        if pattern.fullmatch(key):
            return pattern.sub(replacement, key)
    return None


def _text(part):
    found = phrase(part)
    if found is None:
        return part
    left = part[:len(part) - len(part.lstrip())]
    right = part[len(part.rstrip()):]
    return left + html.escape(found, quote=False) + right


def _attr(match):
    found = phrase(match.group(2))
    return match.group(0) if found is None else f'{match.group(1)}="{html.escape(found)}"'


def translate_html(page):
    parts = TOKEN.split(page)
    for i, part in enumerate(parts):
        if not part:
            continue
        if i % 2:  # a tag, or a script/style/textarea block: only the opening tag's labels
            if not part.startswith(("<!--", "<script", "<style")):
                head, sep, tail = part.partition(">")
                parts[i] = ATTRS.sub(_attr, head) + sep + tail
        else:
            parts[i] = _text(part)
    return "".join(parts)
