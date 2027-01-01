"""spm_library.py -- Olli's library: what the models read before they answer, and Olli's own notes.

Three kinds of text:

* **Knowledge files** (agent/knowledge, written by people), cut at their '## ' headings into sections. Every section has
  one or more of the four topics in TOPICS: from 'topics:' in the file's front matter, or from a line
  '<!-- topics: co, afm -->' right under a heading. A section is always given in full or not at all, never cut.
* **Own notes** (agent/notes/olli.md): what the agent learned itself. A note is marked 'new' until the operator confirms it;
  one marked 'wrong' is kept so that it is not learned again, but no model sees it.
* **Records** of a goal (notebook, discussions, job reports): found by a word search only.

select() picks sections by topic (coded). consult() lets a model look over the index of everything first, choose what to
read and search the records; if that fails, select() decides. Notes and records are advice: they cannot change a rule or a
limit (those are in code), and they are never sent to the external model. No instrument access."""
import datetime as dt
import difflib
import glob
import json
import os
import re
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
KNOWLEDGE_DIR = os.path.join(HERE, "agent", "knowledge")
NOTES_FILE = os.path.join(HERE, "agent", "notes", "olli.md")
JOB_DIR = os.path.join(HERE, "gui_outputs", "jobs")
TOPICS = {"tip": "metal tip quality, dips and pulses, tip recovery", "co": "CO molecule: pickup, tests, loss",
          "afm": "constant-height AFM: height, current, noise, creep, image", "explore": "survey, zoom, navigation, hazards"}
NOT_LISTED = ("README.md", "proposed.md")
MAX_NEW_NOTES = 80            # unconfirmed notes kept; the oldest one seen only once goes first
NOTE_CHARS = (15, 400)
NOTES_BUDGET = 1500           # characters of own notes in a coded selection
STATUS = {"new": "own note, not confirmed", "ok": "own note, confirmed by the operator", "wrong": "wrong"}
_LOCK = threading.RLock()
_NOTE = re.compile(r"^- n(\d+) \| (\w+) \| ([\d-]+) \| (new|ok|wrong) \| seen (\d+) \| (.*?) \| (.+)$")
GUESS = {"tip": r"\b(tip|dip|dips|pulse|blunt|double|recover\w*|tune|df base)\b", "co": r"\bco\b|\bcarbon monoxide|pick.?up|halo",
         "afm": r"\b(afm|df|bond|ring|rings|constant height|creep|noise|noisy|current|height|drift|sts)\b",
         "explore": r"\b(survey|explore|search|zoom|where|area|site|map|find|hyperjump|cluster|move)\b"}


# ---- knowledge sections ------------------------------------------------------
def _topics(text):
    """Topic names in a text, known ones only.

    Args:
        text (str | list): "co, afm", "[co, afm]" or a list.

    Returns:
        tuple[str, ...]: topics in the given order.
    """
    return tuple(t for t in re.findall(r"\w+", text if isinstance(text, str) else " ".join(map(str, text or []))) if t in TOPICS)


def sections(samples=None, substrate=None, notes=True):
    """Everything a model can read, as a list of sections.

    Args:
        samples (Iterable[str] | None, optional): sample files listed by the goal. Defaults to None (none).
        substrate (str | None, optional): goal substrate; '## Substrate:' sections of other substrates are left out.
            Defaults to None.
        notes (bool, optional): include the own notes. Defaults to True.

    Returns:
        list[dict]: id ("k1", ...; valid for this list only), file, title, head, topics (tuple), key (bool: Key points),
        kind ("knowledge" | "sample" | "note"), text.
    """
    import yaml
    import spm_goals as G
    files = [(p, "knowledge") for d in ("", "procedures") for p in sorted(glob.glob(os.path.join(KNOWLEDGE_DIR, d, "*.md")))
             if os.path.basename(p) not in NOT_LISTED]
    for s in samples or []:
        p = os.path.join(KNOWLEDGE_DIR, "samples", os.path.basename(str(s)).removesuffix(".md") + ".md")
        if os.path.exists(p):
            files.append((p, "sample"))
    out = []
    for p, kind in files:
        with open(p) as f:
            y, body = G.split_front_matter(f.read())
        meta = (yaml.safe_load(y) or {}) if y else {}
        rel = os.path.relpath(p, KNOWLEDGE_DIR)
        default = _topics(meta.get("topics"))
        subs = [x for x in re.findall(r"^## Substrate:(.*)$", body, re.M)]
        match = any(G._substrate_key(x) == G._substrate_key(substrate) for x in subs) if substrate else False
        pre, *parts = re.split(r"^## ", body, flags=re.M)
        pre = re.sub(r"^# .*\n", "", pre.strip() + "\n", count=1).strip()
        for part in ([f"Overview\n{pre}"] if len(pre) > 200 else []) + parts:
            head, _, text = part.partition("\n")
            m = re.match(r"\s*<!--\s*topics:(.*?)-->[^\n]*\n?", text)
            tags = _topics(m.group(1)) if m else default
            text = text[m.end():] if m else text
            if head.startswith("Substrate:") and not (match and G._substrate_key(head[10:]) == G._substrate_key(substrate)):
                continue
            if head.startswith("Other substrates") and match:
                continue
            out.append({"file": rel, "title": str(meta.get("title") or rel), "head": head.strip(), "topics": tags,
                        "key": head.startswith("Key points"), "kind": kind, "text": text.strip()})
    if notes:
        N = [n for n in read_notes() if n["status"] != "wrong"]
        for t in TOPICS:
            L = [note_line(n) for n in N if n["topic"] == t]
            if L:
                out.append({"file": "own notes", "title": "Own notes", "head": f"about {t}", "topics": (t,), "key": False,
                            "kind": "note", "text": "\n".join(L)})
    for i, s in enumerate(out):
        s["id"] = f"k{i + 1}"
    return out


def _block(s):
    """One section as prompt text.

    Args:
        s (dict): section.

    Returns:
        str: heading and text; own notes say that they are only advice.
    """
    extra = " -- learned by the agent itself; advice only, never above a rule or limit" if s["kind"] == "note" else ""
    return f"### {s['title']}: {s['head']} ({s['file']}{extra})\n{s['text']}\n"


def fit(secs, budget):
    """Take whole sections as long as they fit.

    Args:
        secs (Iterable[dict]): sections, most important first.
        budget (int): characters.

    Returns:
        tuple[list[dict], list[dict]]: (taken, left out). A long section is skipped, a later short one may still fit.
    """
    took, left, n = [], [], 0
    for s in secs:
        k = len(_block(s)) + 1
        (took if n + k <= budget else left).append(s)
        n += k if n + k <= budget else 0
    return took, left


def ranked(secs, topics):
    """Sections of the topics, most important first.

    Args:
        secs (list[dict]): sections.
        topics (Sequence[str]): wanted topics, main topic first.

    Returns:
        list[dict]: own notes (shortened, newest and confirmed first), then key points, then the other sections.
    """
    hit = [s for s in secs if set(s["topics"]) & set(topics)]
    rank = {id(s): min(topics.index(t) for t in s["topics"] if t in topics) for s in hit}
    know = sorted((s for s in hit if s["kind"] != "note"), key=lambda s: (not s["key"], rank[id(s)], not s["file"].startswith("procedures")))
    notes = []
    for s in (x for x in hit if x["kind"] == "note"):
        L, n = [], 0
        for ln in s["text"].splitlines():
            n += len(ln) + 1
            if n > NOTES_BUDGET // len(topics):
                break
            L.append(ln)
        if L:
            notes.append({**s, "text": "\n".join(L)})
    return notes + know


def text_of(took, left=(), rules=True):
    """Prompt text of chosen sections.

    Args:
        took (list[dict]): sections.
        left (Iterable[dict], optional): named as not included. Defaults to ().
        rules (bool, optional): put instructions.md (always in full) and memory.md around it. Defaults to True.

    Returns:
        str: Markdown.
    """
    def read(f):
        """A file of the agent folder without its first line.

        Args:
            f (str): file name.

        Returns:
            str: text, '' if the file is missing.
        """
        p = os.path.join(HERE, "agent", f)
        if not os.path.exists(p):
            return ""
        with open(p) as h:
            return h.read().split("\n", 1)[-1].strip()
    L = [f"### Operator rules (instructions.md, binding)\n{read('instructions.md')}\n"] if rules else []
    L += [_block(s) for s in took]
    if rules:
        L.append(f"### Learned facts (memory.md, operator-approved)\n{read('memory.md')}\n")
    if left:
        L.append("Not included here: " + "; ".join(f"{s['title']}: {s['head']}" for s in left))
    return "\n".join(L).strip()


def select(topics, budget, samples=None, substrate=None, notes=True, rules=True):
    """Coded choice: the sections of some topics that fit.

    Args:
        topics (Sequence[str]): topics, main one first.
        budget (int): characters for the sections (the rules come on top of it).
        samples, substrate, notes: see sections(). For the external model: samples=None, notes=False.
        rules (bool, optional): add instructions.md and memory.md. Defaults to True.

    Returns:
        str: Markdown.
    """
    return text_of(*fit(ranked(sections(samples, substrate, notes), tuple(topics)), budget), rules=rules)


def guess_topics(text, default=("explore", "tip")):
    """Topics a question is about, by words.

    Args:
        text (str): question or message.
        default (Sequence[str], optional): if no word fits. Defaults to ("explore", "tip").

    Returns:
        tuple[str, ...]: topics, most hits first.
    """
    n = {t: len(re.findall(p, (text or "").lower())) for t, p in GUESS.items()}
    return tuple(sorted((t for t in n if n[t]), key=lambda t: -n[t])) or tuple(default)


# ---- word search over everything ---------------------------------------------
def _records(goal):
    """Record pieces of a goal (notebook, discussions) and the job reports about it.

    Args:
        goal (str | None): goal name.

    Returns:
        list[tuple[str, str]]: (source, text), cut at the headings or blank lines.
    """
    import spm_goals as G
    if not goal:
        return []
    F = [G.goal_path(goal, "notebook.md"), *sorted(glob.glob(G.goal_path(goal, "discussions", "*.md")))]
    out = []
    for p in F + sorted(glob.glob(os.path.join(JOB_DIR, "*.md")))[-40:]:
        try:
            with open(p) as f:
                txt = f.read()
        except OSError:
            continue
        if p not in F and goal not in txt:
            continue
        name = os.path.basename(p)
        out += [(name, x.strip()) for x in re.split(r"\n(?=#{2,3} )", txt) if len(x.strip()) > 40]
    return out


def search(words, goal=None, secs=(), n=5, chars=900):
    """Word search over sections, own notes and the goal's records.

    Args:
        words (str): search words; rare words count more.
        goal (str | None, optional): goal whose records are searched. Defaults to None.
        secs (Iterable[dict], optional): sections to search too. Defaults to ().
        n (int, optional): most hits returned. Defaults to 5.
        chars (int, optional): longest excerpt of a record, cut at a line end. Defaults to 900.

    Returns:
        tuple[list[dict], list[tuple[str, str]]]: (sections found, records found as (source, excerpt)).
    """
    W = {w for w in re.findall(r"[\w#-]+", (words or "").lower()) if len(w) > 2 or w in TOPICS}
    items = [(s, s["head"] + " " + s["text"]) for s in secs] + [((a, b), b) for a, b in _records(goal)]
    low = [t.lower() for _, t in items]
    df = {w: sum(w in t for t in low) for w in W}
    score = [sum(1.0 / df[w] ** .5 for w in W if w in t) for t in low]
    best = [i for i in sorted(range(len(items)), key=lambda i: -score[i]) if score[i] > 0][:n]
    S, R = [], []
    for i in best:
        it = items[i][0]
        if isinstance(it, dict):
            S.append(it)
            continue
        src, txt = it
        L = txt.splitlines()
        hit = next((k for k, ln in enumerate(L) if any(w in ln.lower() for w in W)), 0)
        keep, m = L[:1] if hit > 1 else [], 0
        for ln in L[max(0, hit - 1):]:
            m += len(ln) + 1
            if m > chars:
                break
            keep.append(ln)
        R.append((src, "\n".join(keep) or txt[:chars]))
    return S, R


# ---- the model looks things up -----------------------------------------------
def index_text(secs):
    """The table of contents a model chooses from.

    Args:
        secs (list[dict]): sections.

    Returns:
        str: one line per section: id, topics, title, length.
    """
    return "\n".join(f"{s['id']} [{', '.join(s['topics']) or 'other'}] {s['title'][:60]}: {s['head'][:80]} ({len(s['text'])} characters)"
                     for s in secs)


def pick_prompt(question, secs, budget, read=(), records=True):
    """Prompt: choose what to read before answering.

    Args:
        question (str): the question to be answered later.
        secs (list[dict]): sections not read yet.
        budget (int): characters still free.
        read (Iterable[dict], optional): sections read already (given in full). Defaults to ().
        records (bool, optional): whether there are records to search. Defaults to True.

    Returns:
        str: prompt.
    """
    return "\n".join([
        "You are the assistant of a scanning probe microscope (STM/AFM). Before you answer the question below, choose what you "
        "want to read. Do not answer the question yet.", "", "## Question", question.strip(), "",
        *(["## Read already", *(_block(s) for s in read)] if read else []),
        f"## Contents of the library (you may read about {budget} characters)", index_text(secs), "",
        "'Own notes' are your own earlier lessons. " + ("With 'search' you look for words in the notebook, the discussions and the "
                                                       "job reports." if records else "There are no records to search."), "",
        'Answer with one JSON object: {"read": ["ids, most important first"], "search": "a few search words, or empty", '
        '"again": true only if you may need a second look after reading}'])


def consult(ask, question, topics, budget, goal=None, samples=None, substrate=None, rules=True, rounds=2):
    """Let a model choose what it reads; the coded choice is the safety net.

    The key points of the main topic are always included. The rules (instructions.md) are always added in full and are not
    part of the choice.

    Args:
        ask (Callable[[str], dict]): one call of the local model: prompt -> JSON answer.
        question (str): the question to be answered later.
        topics (Sequence[str]): topics for the coded part, main one first.
        budget (int): characters for sections and records (the rules come on top of it).
        goal (str | None, optional): goal whose records can be searched. Defaults to None.
        samples, substrate, rules: see select().
        rounds (int, optional): most times the model may look. Defaults to 2.

    Returns:
        tuple[str, str]: (text for the prompt, short note what was read or why the coded choice was used).
    """
    secs = sections(samples, substrate)
    order = ranked(secs, tuple(topics))
    base, _ = fit([s for s in order if s["key"] or s["kind"] == "note"][:3], budget // 2)
    took, recs, why = list(base), [], ""
    left = budget - sum(len(_block(s)) + 1 for s in took)
    ids = {s["id"]: s for s in secs}
    done = set()                                        # a shortened note section may still be asked for in full
    for r in range(rounds):
        rest = [s for s in secs if s["id"] not in {t["id"] for t in took}]
        try:
            a = ask(pick_prompt(question, rest, left, took if r else (), bool(goal)))
            want = a.get("read") if isinstance(a.get("read"), list) else []
            words = a["search"] if isinstance(a.get("search"), str) else ""
        except Exception as e:
            why = f"look-up failed ({str(e)[:60]})"
            break
        new = [ids[i] for i in dict.fromkeys(str(x).strip() for x in want) if i in ids and i not in {t["id"] for t in took}]
        if words.strip() and words not in done:
            done.add(words)
            S, R = search(words, goal, rest)
            for src, txt in R[:3]:
                if (src, txt) not in recs and len(txt) + len(src) + 20 <= min(left, budget // 4):
                    recs.append((src, txt))
                    left -= len(txt) + len(src) + 20
            new += [s for s in S[:2] if s not in new]
        more, _ = fit(new, left)
        took += more
        left -= sum(len(_block(s)) + 1 for s in more)
        if not (a.get("again") and more) or left < 800:
            break
    if len(took) == len(base) and not recs:             # the model chose nothing usable
        took, out = fit(order, budget)
        return text_of(took, out, rules), "coded choice: " + (why or "the model named nothing it could read")
    text = text_of(took, rules=rules)
    if recs:
        text += "\n\n### Found in the records (what was said or done then; not a rule)\n" + "\n\n".join(f"[{a}]\n{b}" for a, b in recs)
    return text, "read: " + "; ".join([f"{s['title'][:40]}: {s['head'][:40]}" for s in took] + [f"record {a}" for a, _ in recs])


# ---- own notes ----------------------------------------------------------------
def read_notes():
    """All own notes.

    Returns:
        list[dict]: n (int), topic, date, status ("new" | "ok" | "wrong"), seen (int), source, text; file order.
    """
    try:
        with open(NOTES_FILE) as f:
            L = f.read().splitlines()
    except OSError:
        return []
    return [dict(zip(("n", "topic", "date", "status", "seen", "source", "text"),
                     (int(m[1]), m[2], m[3], m[4], int(m[5]), m[6], m[7]))) for m in map(_NOTE.match, L) if m]


def note_line(n):
    """A note as a model sees it.

    Args:
        n (dict): note.

    Returns:
        str: one bullet with its standing.
    """
    return f"- {n['text']} (n{n['n']}, {n['date']}, {STATUS[n['status']]}, seen {n['seen']}x)"


def _write_notes(N):
    """Write the notes file (new file, then rename).

    Args:
        N (list[dict]): notes.

    Returns:
        None.
    """
    os.makedirs(os.path.dirname(NOTES_FILE), exist_ok=True)
    head = ("# Olli's own notes\n\nWritten by the agent. Columns: number | topic | last date | new, ok (confirmed) or wrong | how often "
            "| source | text.\nEdit freely, but keep the columns. Not in git, never sent to the external model.\n")
    body = "".join(f"\n## {t}\n" + "".join("- n{n} | {topic} | {date} | {status} | seen {seen} | {source} | {text}\n".format(**x)
                                          for x in N if x["topic"] == t) for t in TOPICS if any(x["topic"] == t for x in N))
    tmp = NOTES_FILE + ".tmp"
    with open(tmp, "w") as f:
        f.write(head + body)
    os.replace(tmp, NOTES_FILE)


def _numbers(text):
    """Numbers in a text, without sign and trailing zeros.

    Args:
        text (str): text.

    Returns:
        set[float]: values.
    """
    return {float(x) for x in re.findall(r"\d+(?:\.\d+)?", text or "")}


def add_note(text, topic, source, facts=None, status="new"):
    """Write down a lesson, or count it again if it is known already.

    Args:
        text (str): one or two sentences.
        topic (str): one of TOPICS.
        source (str): who and when (job, model, operator); a second time from the same source does not count.
        facts (str | None, optional): what the writer knew; a number that is not in it makes the note invalid (models
            invent numbers). Defaults to None (not checked: coded or operator text).
        status (str, optional): "new" or "ok". Defaults to "new".

    Returns:
        tuple[int | None, str]: (note number, "new" | "seen again" | "known") or (None, why it was not taken).
    """
    text = re.sub(r"\s+", " ", str(text or "")).replace("|", "/").strip(" -")
    source = re.sub(r"[\s|]+", " ", str(source)).strip() or "?"
    if topic not in TOPICS:
        return None, f"unknown topic '{topic}'"
    if not NOTE_CHARS[0] <= len(text) <= NOTE_CHARS[1]:
        return None, f"length {len(text)}"
    if facts is not None and _numbers(text) - _numbers(facts):
        return None, f"number not in the facts: {sorted(_numbers(text) - _numbers(facts))[:3]}"
    today = dt.date.today().isoformat()
    with _LOCK:
        N = read_notes()
        for x in N:
            same = difflib.SequenceMatcher(None, x["text"].lower(), text.lower()).ratio() > 0.85
            if x["topic"] == topic and same and _numbers(x["text"]) == _numbers(text):
                if status == "ok":
                    x["status"] = "ok"
                elif x["status"] == "wrong" or x["source"] == source:
                    return x["n"], "known"
                x.update(seen=x["seen"] + 1, date=today, source=source)
                _write_notes(N)
                return x["n"], "seen again"
        new = [x for x in N if x["status"] == "new"]
        if len(new) >= MAX_NEW_NOTES:
            N.remove(min(new, key=lambda x: (x["seen"] > 1, x["date"], x["n"])))
        k = max([x["n"] for x in N] or [0]) + 1
        N.append({"n": k, "topic": topic, "date": today, "status": status, "seen": 1, "source": source, "text": text})
        _write_notes(N)
    return k, "new"


def set_note(n, status):
    """The operator's judgement of a note.

    Args:
        n (int): note number.
        status (str): "new", "ok", "wrong".

    Returns:
        str: reply.
    """
    with _LOCK:
        N = read_notes()
        x = next((x for x in N if x["n"] == n), None)
        if not x or status not in STATUS:
            return f"No note n{n}."
        x["status"] = status
        _write_notes(N)
    return f"n{n}: {STATUS[status]}. {x['text']}"


def notes_md():
    """The notes for the GUI.

    Returns:
        str: Markdown table, newest first.
    """
    N = sorted(read_notes(), key=lambda x: (x["status"] != "new", -x["n"]))
    if not N:
        return "No own notes yet."
    return "| Note | Topic | Standing | Seen | Text | Source |\n|---|---|---|---|---|---|\n" + "\n".join(
        f"| n{x['n']} | {x['topic']} | {dict(new='to check', ok='confirmed', wrong='wrong')[x['status']]} | {x['seen']} | {x['text']} "
        f"| {x['source']}, {x['date']} |" for x in N)


def note_from_answer(out, facts, source):
    """Take the optional "note" of a model's JSON answer.

    Args:
        out (dict | None): answer; "note" is {"topic": ..., "text": ...} or null.
        facts (str): the prompt the model answered (for the number check).
        source (str): see add_note().

    Returns:
        tuple[int | None, str]: see add_note(); (None, "") without a note.
    """
    x = (out or {}).get("note") if isinstance(out, dict) else None
    if not isinstance(x, dict) or not x.get("text"):
        return None, ""
    return add_note(x["text"], str(x.get("topic") or "").strip().lower(), source, facts)


NOTE_ASK = ('"note": {"topic": "tip, co, afm or explore", "text": "one general lesson for later, only if these facts show it"} '
            'or null (null is the normal case)')


def learn_prompt(facts):
    """Prompt: what is worth remembering after a job.

    Args:
        facts (dict): what happened.

    Returns:
        str: prompt.
    """
    own = "\n".join(note_line(n) for n in read_notes() if n["status"] != "wrong")[-3000:] or "- none"
    return "\n".join([
        "You keep the notebook of an assistant that makes STM and constant-height AFM images with a CO tip. A job has ended. Is there "
        "a general lesson for the next job? One case proves little: write 'may' where it is a guess. Use only the facts "
        "below and only numbers from them. Do not write down what is known already, and never suggest to change a safety limit.",
        "", "Facts:", *[f"- {k}: {v}" for k, v in facts.items()], "", "Notes so far:", own, "", "Topics: "
        + "; ".join(f"{k} = {v}" for k, v in TOPICS.items()), "",
        'Answer with one JSON object: {"notes": [{"topic": "...", "text": "one sentence"}], "confidence": 0 to 1}. '
        'At most 2 notes; an empty list is a good answer.'])


def log_read(what, note):
    """Keep track of what was read for which question (logs/library.jsonl); errors are ignored.

    Args:
        what (str): purpose.
        note (str): second value of consult().

    Returns:
        None.
    """
    try:
        os.makedirs(os.path.join(HERE, "logs"), exist_ok=True)
        with open(os.path.join(HERE, "logs", "library.jsonl"), "a") as f:
            f.write(json.dumps({"t": dt.datetime.now().isoformat(timespec="seconds"), "what": what, "note": note}) + "\n")
    except OSError:
        pass
