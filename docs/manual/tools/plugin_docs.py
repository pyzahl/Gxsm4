#!/usr/bin/env python3
"""Extract the plug-in documentation embedded in the GXSM4 plug-in sources and check it for staleness.

Replaces the old Perl docuscangxsmplugins.pl of the Gxsm-2/3 manuals. The documentation stays in the plug-in
source (one block per plug-in, next to the code it describes):

    % BeginPlugInDocuSection
    % PlugInDocuCaption: <short caption>
    % PlugInName: <name>
    % PlugInAuthor: <author(s)>
    % PlugInAuthorEmail: <email>                (kept for compatibility; not printed)
    % PlugInMenuPath: <Menu/Path/Entry>
    % PlugInStatus: current | needs-review | experimental | legacy   (new 2026-12, optional)
    % PlugInReviewed: YYYY-MM-DD                             (new 2026-12, optional)

    % PlugInDescription
    ...LaTeX...
    % PlugInUsage
    ...
    % OptPlugInSection: <title>  /  % OptPlugInSubSection: <title>   (repeatable)
    % OptPlugInSources / Objects / Dest / Config / Files / Refs / KnownBugs / Notes / Hints
    % EndPlugInDocuSection

A tag written with '%%' is disabled (template leftovers). '% PlugInModuleIgnore' excludes a block.

Usage:
    plugin_docs.py extract [--src PLUGINS_DIR] [--out GENERATED_DIR] [--all]   -> GENERATED_DIR/plugins.tex + per plug-in .tex
                                    (plug-ins not built by meson are left out unless --all)
    plugin_docs.py check   [--src PLUGINS_DIR] [--out GENERATED_DIR]   -> staleness report (stdout + report .md)
Default paths are relative to this file: ../../../plug-ins and ../generated.
"""

import argparse
import datetime as dt
import os
import re
import sys
import unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
DEF_SRC = os.path.normpath(os.path.join(HERE, "..", "..", "..", "plug-ins"))
DEF_OUT = os.path.normpath(os.path.join(HERE, "..", "generated"))

BEGIN, END = "% BeginPlugInDocuSection", "% EndPlugInDocuSection"
HEAD_TAGS = {"PlugInDocuCaption": "caption", "PlugInName": "name", "PlugInAuthor": "author",
             "PlugInAuthorEmail": "email", "PlugInMenuPath": "menupath", "PlugInStatus": "status",
             "PlugInReviewed": "reviewed"}
BODY_TAGS = {"PlugInDescription": "Description", "PlugInUsage": "Usage", "OptPlugInSources": "Sources",
             "OptPlugInObjects": "Objects", "OptPlugInDest": "Destination", "OptPlugInConfig": "Configuration",
             "OptPlugInFiles": "Files", "OptPlugInRefs": "References", "OptPlugInKnownBugs": "Known bugs",
             "OptPlugInNotes": "Notes", "OptPlugInHints": "Hints"}
BOXED = {"Known bugs": "caution", "Notes": "note", "Hints": "tip"}
STATUS_VALUES = ("current", "needs-review", "experimental", "legacy")
CATEGORY_TITLES = {"common": "Common tools", "control": "Instrument control", "hard": "Hardware interfaces",
                   "math": "Data processing (math)", "scan": "File import and export"}
RETIRED_RE = re.compile(r"\b(Gxsm[- ]?[23](?:\.0)?|GXSM[- ]?[23](?:\.0)?|GTK\+?\s?[123]\b|gtk[123]|Gnome\s?[12]\b|"
                        r"PCI32|sf\.net|sourceforge|SVN\b|CVS\b)", re.I)
TEMPLATE_RE = re.compile(r"replace this|Free Willy|the_plug_in_s_name|Write how to use it|A brief description goes here",
                         re.I)


# ----------------------------------------------------------------------------------------------- parsing

def find_sources(src):
    """All C/C++ plug-in sources below src (relative paths, sorted)."""
    out = []
    for root, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("__pycache__",)]
        for f in files:
            if f.endswith((".cpp", ".c", ".C", ".cc")):
                out.append(os.path.relpath(os.path.join(root, f), src))
    return sorted(out)


def parse_blocks(text):
    """Parse every documentation block of one source file.

    Args:
        text (str): file contents.

    Returns:
        list[dict]: per block 'head' (dict caption/name/author/email/menupath/status/reviewed), 'parts' (list of
        (kind, title, body) with kind 'field' | 'section' | 'subsection'), 'ignore' (bool), 'line' (int)."""
    blocks = []
    pos = 0
    while True:
        b = text.find(BEGIN, pos)
        if b < 0:
            break
        e = text.find(END, b)
        if e < 0:
            break
        line0 = text.count("\n", 0, b) + 1
        head, parts, cur, ignore = {}, [], None, False
        for raw in text[b + len(BEGIN):e].splitlines():
            ln = raw.rstrip()
            m = re.match(r"^%\s*(\w+)\s*:?\s*(.*)$", ln)
            if m and not ln.startswith("%%"):
                tag, val = m.group(1), m.group(2).strip()
                if tag in HEAD_TAGS:
                    head[HEAD_TAGS[tag]] = val
                    cur = None
                    continue
                if tag in BODY_TAGS:
                    cur = ["field", BODY_TAGS[tag], []]
                    parts.append(cur)
                    continue
                if tag == "OptPlugInSection":
                    cur = ["section", val, []]
                    parts.append(cur)
                    continue
                if tag == "OptPlugInSubSection":
                    cur = ["subsection", val, []]
                    parts.append(cur)
                    continue
                if tag == "PlugInModuleIgnore":
                    ignore = True
                    continue
            if ln.startswith("%%"):              # disabled tag: its template text follows as % comment lines
                cur = None
                continue
            if cur is not None:
                cur[2].append(raw)
        clean = []
        for kind, title, body in parts:
            txt = "\n".join(body).strip("\n")
            if re.sub(r"(?m)^\s*%.*$", "", txt).strip():         # drop parts with only comments
                clean.append((kind, title, txt))
        blocks.append({"head": head, "parts": clean, "ignore": ignore, "line": line0})
        pos = e + len(END)
    return blocks


def _strip_c(text):
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.S)
    text = re.sub(r"//[^\n]*", " ", text)
    return "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))


def parse_struct(text):
    """Menu path and menu entry from the plug-in's GxsmPlugin struct.

    Args:
        text (str): file contents.

    Returns:
        dict | None: 'menupath' (str | None, gxsm menu section id), 'menuentry' (str | None), 'description'
        (str | None); None if no 'GxsmPlugin <x> = {' was found."""
    m = re.search(r"GxsmPlugin\s+\w+\s*=\s*\{", text)
    if not m:
        return None
    body, depth, i = "", 1, m.end()
    while i < len(text) and depth:
        c = text[i]
        depth += c == "{"
        depth -= c == "}"
        if depth:
            body += c
        i += 1
    items, cur, d = [], "", 0
    for c in _strip_c(body):
        if c in "([":
            d += 1
        elif c in ")]":
            d -= 1
        if c == "," and d == 0:
            items.append(cur.strip())
            cur = ""
        else:
            cur += c
    items.append(cur.strip())

    def lit(s):
        parts = re.findall(r'"((?:[^"\\]|\\.)*)"', s or "")
        return "".join(parts) if parts else None
    if len(items) < 12:
        return {"menupath": None, "menuentry": None, "description": None}
    return {"description": lit(items[6]), "menupath": lit(items[8]), "menuentry": lit(items[9])}


def built_sources(src):
    """Plug-in source files that meson builds (from the plugin_list dicts in every meson.build).

    Returns:
        dict[str, str]: relative source path -> meson plug-in name."""
    out = {}
    for root, dirs, files in os.walk(src):
        if "meson.build" not in files:
            continue
        txt = open(os.path.join(root, "meson.build"), encoding="utf-8", errors="replace").read()
        txt = re.sub(r"#[^\n]*", "", txt)
        for m in re.finditer(r"\{\s*'name'\s*:\s*'([^']+)'(.*?)\}", txt, re.S):
            name, rest = m.group(1), m.group(2)
            sm = re.search(r"'sources'\s*:\s*(\[[^\]]*\]|'[^']*')", rest)
            srcs = re.findall(r"'([^']+)'", sm.group(1)) if sm else [name + ".cpp"]
            for s_ in srcs:
                out[os.path.normpath(os.path.relpath(os.path.join(root, s_), src))] = name
    return out


def scan(src):
    """Scan all plug-in sources.

    Returns:
        list[dict]: one per source file with a struct or a doc block: 'file', 'category', 'subcategory',
        'struct' (parse_struct()), 'blocks' (parse_blocks()), 'built' (bool)."""
    built = built_sources(src)
    recs = []
    for rel in find_sources(src):
        text = open(os.path.join(src, rel), encoding="utf-8", errors="replace").read()
        st = parse_struct(text) if "GxsmPlugin" in text else None
        blocks = parse_blocks(text) if BEGIN in text else []
        if st is None and not blocks:
            continue
        parts = rel.split(os.sep)
        recs.append({"file": rel, "category": parts[0], "subcategory": parts[1] if len(parts) > 2 else "",
                     "struct": st, "blocks": blocks, "built": os.path.normpath(rel) in built,
                     "meson_name": built.get(os.path.normpath(rel))})
    return recs


# ----------------------------------------------------------------------------------------------- LaTeX output

ACCENTS = {'"': "\u0308", "'": "\u0301", "`": "\u0300", "^": "\u0302", "~": "\u0303"}


def tex_to_unicode(s):
    """LaTeX accents and the degree sign in header values as characters: Schr\\"oder -> Schröder, 90$^\\circ$ -> 90°."""
    s = re.sub(r"""\\(["'`^~])(?:\{([A-Za-z])\}|([A-Za-z]))""",
               lambda m: unicodedata.normalize("NFC", (m.group(2) or m.group(3)) + ACCENTS[m.group(1)]), s)
    s = re.sub(r"\\ss(?:\{\}|\b)", "ß", s)
    return re.sub(r"\$\^\{?\\circ\}?\$", "°", s)


def tex_escape(s):
    """Escape plain text (header values) for LaTeX."""
    s = tex_to_unicode(s or "")
    rep = {"\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#", "_": r"\_", "{": r"\{",
           "}": r"\}", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}"}
    return "".join(rep.get(c, c) for c in s or "")


def label_of(rec, blk):
    n = blk["head"].get("name") or os.path.splitext(os.path.basename(rec["file"]))[0]
    stem = os.path.splitext(rec["file"])[0].replace(os.sep, "-")          # unique even if two blocks share a name
    return "pi:" + re.sub(r"[^A-Za-z0-9]+", "-", f"{stem}-{n}-{blk['line']}").strip("-")


def plugin_tex(rec, blk):
    """LaTeX of one plug-in documentation block (one \\subsection)."""
    h = blk["head"]
    cap = h.get("caption") or h.get("name") or rec["file"]
    status = (h.get("status") or "unreviewed").lower()
    L = [f"% generated from plug-ins/{rec['file']} line {blk['line']} -- edit the source, not this file",
         f"\\subsection{{{tex_escape(cap)}}}", f"\\label{{{label_of(rec, blk)}}}", "",
         "\\begin{plugininfo}",
         f"  Menu & \\leavevmode\\gui{{{tex_escape(h.get('menupath', '-'))}}} \\\\",
         f"  Plug-in & \\cmd{{{tex_escape(h.get('name', '-'))}}}, \\file{{plug-ins/{tex_escape(rec['file'])}}} \\\\",
         f"  Author & {tex_escape(h.get('author', '-'))} \\\\",
         f"  Status & \\pistatus{{{tex_escape(status)}}}"
         + (f", reviewed {tex_escape(h['reviewed'])}" if h.get("reviewed") else "") + " \\\\",
         "\\end{plugininfo}", ""]
    for kind, title, body in blk["parts"]:
        if kind == "section":
            L += [f"\\subsubsection{{{title}}}", body, ""]
        elif kind == "subsection":
            L += [f"\\paragraph{{{title}}}", body, ""]
        elif title in BOXED:
            L += [f"\\begin{{{BOXED[title]}}}[{title}]", body, f"\\end{{{BOXED[title]}}}", ""]
        else:
            L += [f"\\pifield{{{title}}}", body, ""]
    return "\n".join(L) + "\n"


def extract(src, out, include_unbuilt=False):
    """Write OUT/plugins.tex (index + inputs) and OUT/plugins/<category>/<name>.tex.

    Plug-ins that meson does not build (not in any plugin_list) are left out of the manual unless
    include_unbuilt is set (operator decision 2026-12-22); check() still reports them."""
    recs = scan(src)
    skipped = [r["file"] for r in recs if r["blocks"] and not r["built"]]
    if not include_unbuilt:
        recs = [r for r in recs if r["built"]]
    os.makedirs(out, exist_ok=True)
    groups = {}
    n = 0
    for r in recs:
        for blk in r["blocks"]:
            if blk["ignore"]:
                continue
            key = (r["category"], r["subcategory"])
            name = re.sub(r"[^A-Za-z0-9_-]+", "_", blk["head"].get("name") or os.path.basename(r["file"]))
            rel = os.path.join("plugins", r["category"], (r["subcategory"] + "_" if r["subcategory"] else "") + name + ".tex")
            os.makedirs(os.path.join(out, os.path.dirname(rel)), exist_ok=True)
            open(os.path.join(out, rel), "w", encoding="utf-8").write(plugin_tex(r, blk))
            groups.setdefault(key, []).append((blk["head"].get("caption") or name, rel, r, blk))
            n += 1
    order = list(CATEGORY_TITLES)
    keys = sorted(groups, key=lambda k: (order.index(k[0]) if k[0] in order else 99, k[1]))
    L = [f"% generated by docs/manual/tools/plugin_docs.py on {dt.date.today()} -- do not edit", ""]
    for k in keys:
        title = CATEGORY_TITLES.get(k[0], k[0]) + (f": {k[1]}" if k[1] else "")
        L += [f"\\section{{{tex_escape(title)}}}", ""]
        for cap, rel, r, blk in sorted(groups[k], key=lambda g: g[0].lower()):
            L.append(f"\\input{{{os.path.join(os.path.basename(out), rel).replace(os.sep, '/')}}}")
        L.append("")
    open(os.path.join(out, "plugins.tex"), "w", encoding="utf-8").write("\n".join(L))
    print(f"plugin docs: {n} blocks from {len(recs)} files -> {out}/plugins.tex"
          + ("" if include_unbuilt else f" ({len(skipped)} not built plug-ins left out)"))
    return n


# ----------------------------------------------------------------------------------------------- staleness check

def _norm(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def check(src, out):
    """Staleness report: missing docs, menu mismatches, not built, retired mentions, empty usage, template text."""
    recs = scan(src)
    issues = {k: [] for k in ("missing", "menu", "name", "unparsed", "notbuilt", "retired", "nousage", "template", "status")}
    stats = {"files": len(recs), "blocks": 0, "status": {}}
    for r in recs:
        f = r["file"]
        docs = [b for b in r["blocks"] if not b["ignore"]]
        if r["struct"] is not None and not docs and r["built"]:
            issues["missing"].append(f"{f}: no documentation block")
        if r["blocks"] and r["struct"] is not None and not r["built"]:
            issues["notbuilt"].append(f"{f}: documented, but not in any meson plugin_list")
        for b in docs:
            stats["blocks"] += 1
            h = b["head"]
            st = (h.get("status") or "unreviewed").lower()
            stats["status"][st] = stats["status"].get(st, 0) + 1
            if h.get("status") and st not in STATUS_VALUES:
                issues["status"].append(f"{f}:{b['line']}: unknown PlugInStatus '{h['status']}'")
            if h.get("reviewed") and not re.match(r"^\d{4}-\d{2}-\d{2}$", h["reviewed"]):
                issues["status"].append(f"{f}:{b['line']}: PlugInReviewed '{h['reviewed']}' is not YYYY-MM-DD")
            s_ = r["struct"]
            entry = (s_ or {}).get("menuentry")
            parsed = bool(entry) and not entry.endswith("-section") and not entry.startswith("-") \
                and bool((s_ or {}).get("menupath"))
            if not h.get("menupath"):
                issues["menu"].append(f"{f}:{b['line']}: no PlugInMenuPath")
            elif s_ is not None and not parsed:
                issues["unparsed"].append(f"{f}: menu not checked")
            elif parsed:
                mp = re.sub(r"^[\w-]*-section\s*", "", h["menupath"])               # 'windows-sectionDSP Mover'
                if not _norm(mp).endswith(_norm(entry)):                          # entries may contain '/'
                    last = None
                else:
                    last = entry
                if last is None:
                    issues["menu"].append(f"{f}:{b['line']}: doc menu '{h['menupath']}' vs. menu entry "
                                          f"'{entry}' (section {s_.get('menupath')})")
            if "sf.net" in (h.get("email") or "") or "sourceforge" in (h.get("email") or ""):
                stats["old_email"] = stats.get("old_email", 0) + 1
            txt = "\n".join([h.get("caption", "")] + [p[2] for p in b["parts"]])
            ret = sorted(set(m.group(0) for m in RETIRED_RE.finditer(txt)))
            if ret:
                issues["retired"].append(f"{f}:{b['line']}: mentions {', '.join(ret)}")
            stem = os.path.splitext(os.path.basename(f))[0]
            if h.get("name") and _norm(h["name"]) not in (_norm(stem), _norm(r.get("meson_name"))) and len(docs) == 1:
                issues["name"].append(f"{f}:{b['line']}: PlugInName '{h['name']}' differs from the file name")
            if not any(p[0] == "field" and p[1] == "Usage" for p in b["parts"]):
                issues["nousage"].append(f"{f}:{b['line']}: no usage text")
            if TEMPLATE_RE.search(txt + h.get("name", "") + h.get("author", "")):
                issues["template"].append(f"{f}:{b['line']}: template text left")
    titles = {"missing": "Built plug-ins without documentation", "menu": "Menu path differs from the plug-in",
              "name": "PlugInName differs from the source file name", "unparsed": "Menu not checked (no static menu entry in the GxsmPlugin struct, or macros)", "notbuilt": "Documented but not built", "retired": "Mentions of retired versions / hosts",
              "nousage": "No usage section", "template": "Template text left over",
              "status": "Invalid status / review date"}
    L = [f"# Plug-in documentation check ({dt.date.today()})", "",
         f"Files scanned: {stats['files']}, documentation blocks: {stats['blocks']}, status: "
         + ", ".join(f"{k} {v}" for k, v in sorted(stats["status"].items())),
         f"Author emails at the old sf.net / sourceforge addresses: {stats.get('old_email', 0)} (PlugInAuthorEmail, not printed)",
         ""]
    for k, t in titles.items():
        L += [f"## {t} ({len(issues[k])})", ""] + [f"- {x}" for x in issues[k]] + [""]
    shots_json = os.path.join(HERE, "..", "screenshots.json")
    try:
        import json
        listed = {x["name"] for x in json.load(open(shots_json)).get("shots", [])}
    except (OSError, ValueError):
        listed = set()
    redo = {}
    for r in recs:
        for b in r["blocks"]:
            for kind, title, body in b["parts"]:
                for m in re.finditer(r"\\Gxsm(?:ScreenShot\w*|Graphic)\{([^}]+)\}", body):
                    if m.group(1) not in listed:
                        redo.setdefault(m.group(1), set()).add(r["file"])
    L += [f"## Screenshots to redo ({len(redo)}: referenced in the docs, not yet in screenshots.json)", ""] + \
         [f"- {n}: {', '.join(sorted(fs))}" for n, fs in sorted(redo.items())] + [""]
    rep = "\n".join(L)
    os.makedirs(out, exist_ok=True)
    open(os.path.join(out, "plugin_docs_report.md"), "w", encoding="utf-8").write(rep)
    print(rep)
    return issues


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=["extract", "check"])
    ap.add_argument("--src", default=DEF_SRC, help="plug-ins folder")
    ap.add_argument("--out", default=DEF_OUT, help="output folder for generated files")
    ap.add_argument("--all", action="store_true", help="extract: include plug-ins that are not built")
    a = ap.parse_args()
    if a.cmd == "extract":
        extract(a.src, a.out, a.all)
    else:
        check(a.src, a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
