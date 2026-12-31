"""
Keep the Swahili translation up to date, without needing GNU gettext installed.

    python manage.py translations             # find new texts, update the .po file, compile it
    python manage.py translations --compile   # only compile the .po file into the .mo file
    python manage.py translations --missing   # list texts that have no Swahili yet

Texts are found in templates ({% translate "..." %}) and in Python code
(gettext("...") / gettext_lazy("...")). The translations live in
locale/sw/LC_MESSAGES/django.po: edit it with any text editor or Poedit, then
run the command again (or with --compile) and restart the server.
"""
import ast
import os
import re
import struct

from django.conf import settings
from django.core.management.base import BaseCommand

TEMPLATE_RE = re.compile(r"""\{%\s*(?:translate|trans)\s+(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')""")
SKIP_DIRS = {"venv", ".venv", "node_modules", ".git", "__pycache__", "migrations", "staticfiles", "media", "locale"}
LANG = "sw"
HEADER = {
    "Project-Id-Version": "Company Management System",
    "Language": "sw",
    "MIME-Version": "1.0",
    "Content-Type": "text/plain; charset=UTF-8",
    "Content-Transfer-Encoding": "8bit",
    "Plural-Forms": "nplurals=2; plural=(n != 1);",
}


# ---------------------------------------------------------------- finding texts
def find_texts(root):
    found = {}  # msgid -> set of "file:line"
    for dirpath, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in names:
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            if name.endswith((".html", ".txt")) and "/templates/" in "/" + rel:
                _from_template(path, rel, found)
            elif name.endswith(".py") and name != "tests.py":
                _from_python(path, rel, found)
    return found


def _from_template(path, rel, found):
    text = open(path, encoding="utf-8").read()
    for m in TEMPLATE_RE.finditer(text):
        raw = m.group(1) if m.group(1) is not None else m.group(2)
        msgid = raw.replace('\\"', '"').replace("\\'", "'")
        msgid = msgid.replace("%", "%%")  # Django doubles % in template texts before looking them up
        line = text.count("\n", 0, m.start()) + 1
        found.setdefault(msgid, set()).add(f"{rel}:{line}")


def _from_python(path, rel, found):
    try:
        tree = ast.parse(open(path, encoding="utf-8").read())
    except (SyntaxError, UnicodeDecodeError):
        return
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id in ("gettext", "gettext_lazy", "gettext_noop", "_", "pgettext") and node.args
                and isinstance(node.args[-1] if node.func.id != "pgettext" else node.args[1], ast.Constant)):
            value = node.args[0].value if node.func.id != "pgettext" else node.args[1].value
            if isinstance(value, str) and value:
                found.setdefault(value, set()).add(f"{rel}:{node.lineno}")


# ---------------------------------------------------------------- .po files
def _unquote(s):
    return ast.literal_eval(s) if s.startswith('"') else s


def read_po(path):
    """{msgid: msgstr} plus fuzzy msgids."""
    entries, fuzzy = {}, set()
    if not os.path.exists(path):
        return entries, fuzzy
    msgid = msgstr = None
    field = None
    is_fuzzy = False

    def flush():
        if msgid is not None and msgstr is not None:
            entries[msgid] = msgstr
            if is_fuzzy:
                fuzzy.add(msgid)

    for line in open(path, encoding="utf-8"):
        line = line.rstrip("\n")
        if line.startswith("#,") and "fuzzy" in line:
            flush()
            msgid = msgstr = None
            is_fuzzy = True
            continue
        if line.startswith("#") or not line.strip():
            continue
        if line.startswith("msgid "):
            flush()
            if msgid is not None:
                is_fuzzy = False
            msgid, msgstr, field = _unquote(line[6:]), None, "id"
        elif line.startswith("msgstr "):
            msgstr, field = _unquote(line[7:]), "str"
        elif line.startswith('"'):
            if field == "id":
                msgid += _unquote(line)
            elif field == "str":
                msgstr += _unquote(line)
    flush()
    return entries, fuzzy


def _quote(s):
    s = s.replace("\\", "\\\\").replace('"', '\\"').replace("\t", "\\t")
    if "\n" in s:
        parts = s.split("\n")
        lines = ['""'] + [f'"{p}\\n"' for p in parts[:-1]] + ([f'"{parts[-1]}"'] if parts[-1] else [])
        return "\n".join(lines)
    return f'"{s}"'


def write_po(path, found, existing, fuzzy):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    out = ["# Swahili translation of the Company Management System.",
           "# Update with: python manage.py translations",
           'msgid ""', 'msgstr ""']
    out += [f'"{k}: {v}\\n"' for k, v in HEADER.items()]
    out.append("")
    for msgid in sorted(found, key=lambda m: (sorted(found[m])[0], m)):
        refs = sorted(found[msgid])
        out.append("#: " + " ".join(refs[:4]) + (" …" if len(refs) > 4 else ""))
        if "{0" in msgid or "{1" in msgid:
            out.append("#, python-brace-format" + (", fuzzy" if msgid in fuzzy else ""))
        elif msgid in fuzzy:
            out.append("#, fuzzy")
        out.append("msgid " + _quote(msgid))
        out.append("msgstr " + _quote(existing.get(msgid, "")))
        out.append("")
    open(path, "w", encoding="utf-8", newline="\n").write("\n".join(out))


def compile_mo(po_path, mo_path):
    entries, fuzzy = read_po(po_path)
    header = "".join(f"{k}: {v}\n" for k, v in HEADER.items())
    catalog = {"": header}
    for msgid, msgstr in entries.items():
        if msgid and msgstr and msgid not in fuzzy:
            catalog[msgid] = msgstr
    keys = sorted(catalog)
    ids = b""
    strs = b""
    offsets = []
    for k in keys:
        kb, vb = k.encode("utf-8"), catalog[k].encode("utf-8")
        offsets.append((len(ids), len(kb), len(strs), len(vb)))
        ids += kb + b"\0"
        strs += vb + b"\0"
    n = len(keys)
    key_start = 7 * 4 + 16 * n
    value_start = key_start + len(ids)
    koffsets, voffsets = [], []
    for o1, l1, o2, l2 in offsets:
        koffsets += [l1, o1 + key_start]
        voffsets += [l2, o2 + value_start]
    data = struct.pack("Iiiiiii", 0x950412DE, 0, n, 7 * 4, 7 * 4 + n * 8, 0, 0)
    data += struct.pack(f"{len(koffsets)}i", *koffsets) + struct.pack(f"{len(voffsets)}i", *voffsets)
    data += ids + strs
    open(mo_path, "wb").write(data)
    return len(catalog) - 1


class Command(BaseCommand):
    help = "Update and compile the Swahili translation (no GNU gettext needed)."

    def add_arguments(self, parser):
        parser.add_argument("--compile", action="store_true", help="Only compile the .po file.")
        parser.add_argument("--missing", action="store_true", help="List texts without a translation.")

    def handle(self, *args, compile=False, missing=False, **options):
        root = str(settings.BASE_DIR)
        po = os.path.join(root, "locale", LANG, "LC_MESSAGES", "django.po")
        mo = po[:-3] + ".mo"
        existing, fuzzy = read_po(po)
        if missing:
            todo = [m for m in find_texts(root) if not existing.get(m)]
            for m in sorted(todo):
                self.stdout.write(m)
            self.stdout.write(self.style.WARNING(f"{len(todo)} texts have no Swahili yet."))
            return
        if not compile:
            found = find_texts(root)
            write_po(po, found, existing, fuzzy)
            done = sum(1 for m in found if existing.get(m))
            self.stdout.write(f"{len(found)} texts; {done} translated, {len(found) - done} still in English only.")
        count = compile_mo(po, mo)
        self.stdout.write(self.style.SUCCESS(f"Compiled {count} Swahili translations into {os.path.relpath(mo, root)}."))
