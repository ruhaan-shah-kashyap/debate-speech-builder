"""
speech_builder.py - core logic for the LD speech doc builder.

Reads a Verbatim-style block file (.docx):
    Heading 1 = Pocket, Heading 2 = Hat, Heading 3 = Block, Heading 4 = Tag
Every Tag plus everything under it (cite + card) is one pullable "unit".
"""
import copy
import difflib
import io
import math
import re
from dataclasses import dataclass, field

from docx import Document
from docx.shared import Pt
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph

VERSION = 12   # app.py checks this so a mismatched pair of files gives a clear message
SPEECH_LIMITS = {"1NC (NC)": 420, "NR": 360, "1AR": 240, "2AR": 180}   # seconds
# How each speech is split: seconds of refutation (blocks), seconds of weighing, and how many weighing items.
SPEECH_PLANS = {
    "1NC (NC)": {"blocks": 420, "weigh": 0, "n": 0},
    "NR":       {"blocks": 240, "weigh": 120, "n": 3},
    "1AR":      {"blocks": 240, "weigh": 0, "n": 0},
    "2AR":      {"blocks": 0, "weigh": 180, "n": 3},
}

HEADING_NAMES = {"pocket": 1, "hat": 2, "block": 3, "tag": 4}
STRAT_POCKETS = {"strat", "strategy", "strats"}

STOP = {"at", "the", "a", "an", "of", "and", "or", "to", "in", "is", "vs", "da", "aff", "neg",
        "answers", "answer", "block", "blocks", "1ar", "2ar", "nr", "1nc", "nc", "ac"}
BUILTIN_ALIASES = {
    "mil": ["militarization"], "militarism": ["militarization"],
    "cap": ["capitalism"], "repro": ["reproduction"],
    "settcol": ["settler", "colonialism"], "sc": ["settler", "colonialism"],
    "ext": ["extinction"], "cost": ["costs"], "nuc": ["nuclear"], "milit": ["militarization"],
    "reproduc": ["reproduction"], "ugenics": ["eugenics"],
}
STATUS_WORDS = {
    "dropped": "dropped", "drop": "dropped", "dr": "dropped", "d": "dropped",
    "extended": "extended", "extend": "extended", "ext": "extended", "e": "extended",
    "contested": "contested", "cont": "contested", "c": "contested", "answered": "contested",
    "live": "live",
}


# --------------------------------------------------------------------------- parsing
@dataclass
class Unit:
    idx: int
    pocket: str
    hat: str
    block: str
    tag: str
    elements: list = field(repr=False)
    body_words: int = 0
    read_words: int = 0
    basis: str = "all text"       # what the read count is based on
    text: str = ""                # body text, used for matching a pasted case
    read_text: str = ""           # what is actually read (highlighted words, else underlined, else all text)
    marked: bool = True

    @property
    def path(self):
        return " > ".join(x for x in (self.hat, self.block) if x)

    def seconds(self, wpm, overhead):
        return self.read_words / wpm * 60 + overhead


def _clean(t):
    return re.sub(r"\s+", " ", t or "").strip()


def _heading_level(par):
    try:
        name = par.style.name.lower()
    except Exception:
        return None
    m = re.match(r"heading (\d)", name)
    if m:
        return int(m.group(1))
    return HEADING_NAMES.get(name)


def _run_flags(run):
    hl = run.font.highlight_color is not None
    try:
        sname = (run.style.name or "").lower()
    except Exception:
        sname = ""
    ul = bool(run.font.underline) or "underline" in sname or "emphasis" in sname
    bold = bool(run.bold) or "bold" in sname or "cite" in sname
    return hl, ul or hl, bold


def _is_cite(par):
    text = par.text
    if "http" in text[:600] or re.search(r"\b\d{2}\b", text[:120]):
        for r in par.runs:
            if _run_flags(r)[2] and r.text.strip():
                return True
    return False


def _measure(unit, doc_body):
    """Fill body_words / read_words / basis for a unit."""
    tag_words = len(unit.tag.split())
    paras = [Paragraph(e, doc_body) for e in unit.elements[1:] if e.tag == qn("w:p")]
    paras = [p for p in paras if p.text.strip()]
    cite_words = 0
    if paras and _is_cite(paras[0]):
        cite_words = sum(len(r.text.split()) for r in paras[0].runs if _run_flags(r)[2] and r.text.strip()) or 2
        paras = paras[1:]
    total = hl = ul = 0
    hl_t, ul_t = [], []

    def put(lst, text):
        lst.append(text)

    for p in paras:
        for r in p.runs:
            n = len(r.text.split())
            total += n
            h, u, _ = _run_flags(r)
            hl += n if h else 0
            ul += n if u else 0
            (put(hl_t, r.text) if h else put(hl_t, " "))      # a gap between highlighted bits becomes a space
            (put(ul_t, r.text) if u else put(ul_t, " "))
        hl_t.append(" ")
        ul_t.append(" ")
    unit.body_words = total
    unit.text = " ".join(p.text for p in paras)
    unit.read_text = re.sub(r"\s+", " ", "".join(hl_t) if hl else "".join(ul_t) if ul else unit.text).strip()
    return tag_words, cite_words, total, hl, ul


def read_words_for(unit_stats, mode):
    tag_words, cite_words, total, hl, ul = unit_stats
    if mode == "highlight" and hl > 0:
        return tag_words + cite_words + hl, "highlighted", True
    if mode in ("highlight", "underline") and ul > 0:
        return tag_words + cite_words + ul, "underlined", True
    return tag_words + cite_words + total, "all text", (total == 0 or mode == "all")



def detect_unit_level(data):
    """Deepest heading level (4, 3 or 2) used at least twice: what one 'argument' is in a case file."""
    d = Document(io.BytesIO(data))
    counts = {}
    in_strat = False
    for p in d.paragraphs:
        lv = _heading_level(p)
        if lv == 1:
            in_strat = _clean(p.text).lower() in STRAT_POCKETS
        elif lv and not in_strat:
            counts[lv] = counts.get(lv, 0) + 1
    for lv in (4, 3, 2):
        if counts.get(lv, 0) >= 2:
            return lv
    return None


class BlockFile:
    def __init__(self, data: bytes, mode="highlight", unit_lvl=4):
        self.unit_lvl = unit_lvl
        self.data = data
        self.doc = Document(io.BytesIO(data))
        self.units, self.strat_lines = [], []
        self._stats = {}
        self._parse()
        self.set_mode(mode)

    def _parse(self):
        pocket = hat = block = ""
        cur = None
        in_strat = False
        for el in self.doc.element.body.iterchildren():
            if el.tag not in (qn("w:p"), qn("w:tbl")):
                continue
            lvl, text = None, ""
            if el.tag == qn("w:p"):
                par = Paragraph(el, self.doc._body)
                lvl, text = _heading_level(par), _clean(par.text)
            if lvl == 1:
                pocket, hat, block, cur = text, "", "", None
                in_strat = text.lower() in STRAT_POCKETS
                continue
            if in_strat:
                if text:
                    self.strat_lines.append(text)
                continue
            ul = self.unit_lvl
            if lvl is not None and lvl == ul:
                if text:                       # skip empty stray headings
                    h_, b_ = (hat, block) if ul == 4 else (hat, "") if ul == 3 else ("", "")
                    cur = Unit(len(self.units), pocket, h_, b_, text, [el])
                    self.units.append(cur)
                else:
                    cur = None
            elif lvl is not None and lvl < ul:
                if lvl == 2:
                    hat, block = text, ""
                elif lvl == 3:
                    block = text
                cur = None
            elif cur is not None:
                cur.elements.append(el)
        for u in self.units:
            self._stats[u.idx] = _measure(u, self.doc._body)

    def set_mode(self, mode):
        self.mode = mode
        for u in self.units:
            u.read_words, u.basis, u.marked = read_words_for(self._stats[u.idx], mode)


# --------------------------------------------------------------------------- strategy file
@dataclass
class Strat:
    always: list = field(default_factory=list)      # (substring, speeches)
    priority: list = field(default_factory=list)    # (list of substrings, speeches)
    kickable: list = field(default_factory=list)
    if_dropped: list = field(default_factory=list)  # (keyword, target, speeches)
    aliases: dict = field(default_factory=dict)
    warnings: list = field(default_factory=list)


_RULE = re.compile(r"^\s*(ALWAYS|PRIORITY|KICKABLE|IF DROPPED|ALIAS)\s*(?:\(([^)]*)\))?\s*:\s*(.+?)\s*$", re.I)


def parse_strat(lines, speech):
    s = Strat()
    sp = speech.lower().split()[0]
    for line in lines:
        m = _RULE.match(line)
        if not m:
            s.warnings.append(f"Couldn't read strat line: {line[:70]}")
            continue
        kind, scope, val = m.group(1).upper(), m.group(2), m.group(3)
        if scope and sp not in [x.strip().lower() for x in scope.split(",")]:
            continue                                  # rule is for a different speech
        if kind == "ALWAYS":
            s.always += [v.strip().lower() for v in val.split(";") if v.strip()]
        elif kind == "PRIORITY":
            s.priority = [v.strip().lower() for v in re.split(r">", val) if v.strip()]
        elif kind == "KICKABLE":
            s.kickable += [v.strip().lower() for v in val.split(",") if v.strip()]
        elif kind == "IF DROPPED":
            if "=>" in val:
                k, t = val.split("=>", 1)
                s.if_dropped.append((k.strip().lower(), t.strip().lower()))
            else:
                s.warnings.append(f"IF DROPPED needs '=>': {line[:70]}")
        elif kind == "ALIAS":
            if "=" in val:
                k, t = val.split("=", 1)
                s.aliases[k.strip().lower()] = _tokens(t)
    return s


# --------------------------------------------------------------------------- flow + matching
def parse_flow(text):
    """One argument per line. Optional status after - : ( e.g. 'Costs DA - dropped'."""
    items = []
    pat = re.compile(r"^(?P<arg>.+?)\s*(?:[-\u2013\u2014:|(]\s*)(?P<st>[A-Za-z]+)\)?\s*$")
    for raw in text.splitlines():
        line = raw.strip().lstrip("-*\u2022").strip()
        if not line:
            continue
        status, arg = "live", line
        m = pat.match(line)
        if m and m.group("st").lower() in STATUS_WORDS:
            arg, status = m.group("arg").strip(), STATUS_WORDS[m.group("st").lower()]
        items.append({"arg": arg, "status": status})
    return items


def _stem(t):
    return t[:-1] if len(t) > 3 and t.endswith("s") and not t.endswith("ss") else t


def _tokens(text, aliases=None):
    out = []
    for t in re.findall(r"[a-z0-9]+", (text or "").lower()):
        if t in STOP:
            continue
        exp = (aliases or {}).get(t) or BUILTIN_ALIASES.get(t)
        out += [_stem(x) for x in exp] if exp else [_stem(t)]
    return out


class Matcher:
    def __init__(self, units, aliases=None):
        self.units, self.aliases = units, aliases or {}
        self.head = {u.idx: set(_tokens(u.hat + " " + u.block, self.aliases)) for u in units}
        self.tag = {u.idx: set(_tokens(u.tag, self.aliases)) for u in units}
        df = {}
        for u in units:
            for t in self.head[u.idx] | self.tag[u.idx]:
                df[t] = df.get(t, 0) + 1
        n = max(len(units), 1)
        self.weight = lambda t: math.log((n + 1) / (df.get(t, 0) + 0.5)) + 0.1
        self.vocab = set(df)

    def _fix(self, toks):
        """Repair typos in a messy flow by snapping unknown words to the closest word in your headings."""
        out = set()
        for t in toks:
            if t in self.vocab or len(t) < 4 or t.isdigit():
                out.add(t)
                continue
            m = difflib.get_close_matches(t, self.vocab, n=1, cutoff=0.78)
            out.add(m[0] if m else t)
        return out

    def _vecs(self):
        if hasattr(self, "_uv"):
            return
        self._uv = {}
        for u in self.units:
            head, body = {}, {}
            for t in _tokens(u.hat + " " + u.block, self.aliases):
                head[t] = head.get(t, 0) + 3
            for t in _tokens(u.tag, self.aliases):
                head[t] = head.get(t, 0) + 2
            for t in set(_tokens(u.text[:6000], self.aliases)):
                body[t] = 1
            head = {t: c * self.weight(t) for t, c in head.items()}
            body = {t: c * self.weight(t) for t, c in body.items()}
            norm = lambda v: math.sqrt(sum(x * x for x in v.values())) or 1.0
            self._uv[u.idx] = (head, norm(head), body, norm(body))

    def match_text(self, text, floor=0.12):
        """Match a passage (a chunk of their case): heading/tag overlap plus a smaller card-text term."""
        self._vecs()
        counts = {}
        for t in _tokens(text, self.aliases):
            counts[t] = counts.get(t, 0) + 1
        q = {t: (1 + math.log(c)) * self.weight(t) for t, c in counts.items()}
        qn = math.sqrt(sum(x * x for x in q.values())) or 1.0
        scored = []
        for u in self.units:
            h, hn, b, bn = self._uv[u.idx]
            sh = sum(x * h.get(t, 0) for t, x in q.items()) / (qn * hn)
            sb_ = sum(x * b.get(t, 0) for t, x in q.items()) / (qn * bn)
            sc = sh + 0.35 * sb_
            if sc >= floor:
                scored.append((sc, u))
        scored.sort(key=lambda x: (-x[0], x[1].idx))
        return scored

    def match(self, arg):
        toks = self._fix(set(_tokens(arg, self.aliases)))
        if not toks:
            return []
        denom = sum(self.weight(t) for t in toks)
        scored = []
        for u in self.units:
            s = 0.0
            for t in toks:
                if t in self.head[u.idx]:
                    s += 3 * self.weight(t)
                elif t in self.tag[u.idx]:
                    s += 2 * self.weight(t)
            s /= denom
            if s >= 1.0:
                scored.append((s, u))
        scored.sort(key=lambda x: (-x[0], x[1].idx))
        return scored


def _path_text(u):
    return " | ".join([u.pocket, u.hat, u.block, u.tag]).lower()


def _matches_any(u, subs):
    p = _path_text(u)
    return any(s in p for s in subs)


def _priority_index(u, priority):
    for i, s in enumerate(priority):
        if s in _path_text(u):
            return i
    return 999


def chunk_case(text, target=55):
    """Split a pasted case into passages. Keeps paragraphs apart when the paste has real
    paragraph breaks, and re-joins hard-wrapped lines (PDF copy/paste) when it doesn't."""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if not lines:
        return []
    avg = sum(len(l.split()) for l in lines) / len(lines)
    paras = lines if avg >= 22 else [" ".join(lines)]
    merged, carry = [], ""
    for p in paras:                       # glue short headings onto the paragraph after them
        p = (carry + " " + p).strip()
        if len(p.split()) < 14:
            carry = p
        else:
            merged.append(p)
            carry = ""
    if carry:
        merged.append(carry) if not merged else merged.__setitem__(-1, merged[-1] + " " + carry)
    chunks = []
    for p in merged:
        if len(p.split()) <= target * 2:
            chunks.append(p)
            continue
        cur, n = [], 0
        for sent in re.split(r"(?<=[.!?])\s+", p):
            cur.append(sent)
            n += len(sent.split())
            if n >= target:
                chunks.append(" ".join(cur))
                cur, n = [], 0
        if cur:
            if n < 20 and chunks:
                chunks[-1] += " " + " ".join(cur)
            else:
                chunks.append(" ".join(cur))
    return chunks


CASE_WORDS = 150      # pasted text at least this long is treated as their case


def is_case(text):
    return len(text.split()) >= CASE_WORDS


FILL_REL = 0.6      # a block must score at least 60% of the top match for its argument to be used as filler


def fit_to_time(rows, limit_sec):
    """Keep the default checkmarks inside the speech length. Always-include and kick-rule
    blocks stay checked; other blocks are checked in order until time runs out."""
    def pinned(r):
        return r["Section"] == "Always include" or r["Section"].startswith(("Kick rule", "Lead:"))
    used = sum(r["Read sec"] for r in rows if r["Include"] and pinned(r))
    for r in rows:
        if pinned(r) or not r["Include"]:
            continue
        if used + r["Read sec"] <= limit_sec:
            used += r["Read sec"]
        else:
            r["Include"] = False
    # fill any remaining time with the next-best RELEVANT blocks (never padding with weak matches)
    for r in sorted((r for r in rows if not r["Include"] and r["Rel"] >= FILL_REL),
                    key=lambda r: (-r["Rel"], r["Order"])):
        if used + r["Read sec"] <= limit_sec:
            r["Include"] = True
            r["Source"] = "filler"
            used += r["Read sec"]
    return rows


def build_suggestions(bf, flow_items, strat, wpm, overhead, case_text=None, limit_sec=None, lead=None):
    """Return a list of row dicts the UI shows and the user edits."""
    mt = Matcher(bf.units, strat.aliases)
    rows, seen = [], {}

    def add(u, section, include, score=0.0, order_key=0, rel=1.0):
        if u.idx in seen:
            seen[u.idx]["Rel"] = max(seen[u.idx]["Rel"], rel)
            if include:
                seen[u.idx]["Include"] = True
            return
        row = {
            "unit": u.idx, "Include": include, "Order": 0, "Section": section,
            "Tag": u.tag[:110], "Where": u.path,
            "Read sec": round(u.seconds(wpm, overhead), 1),
            "Kickable": _matches_any(u, strat.kickable) if strat.kickable else False,
            "Basis": u.basis, "_key": order_key, "Rel": rel,
            "Source": ("lead" if section.startswith("Lead:") else
                       "rule" if section == "Always include" or section.startswith("Kick rule") else "keyword"),
        }
        seen[u.idx] = row
        rows.append(row)

    for label, ids in (lead or {}).items():
        for k in ids:
            add(bf.units[k], f"Lead: {label}", True, order_key=(-1, 0, k))
    if case_text:
        for ci, chunk in enumerate(chunk_case(case_text)):
            scored = mt.match_text(chunk)
            if not scored:
                continue
            top = scored[0][0]
            for rank, (sc, u) in enumerate(scored[:6]):
                add(u, u.block or u.hat or "Their case", include=(sc >= 0.9 * top and rank < 2),
                    score=sc, order_key=(_priority_index(u, strat.priority), ci + 1, u.idx), rel=sc / top)
    for fi, item in enumerate(flow_items):
        scored = mt.match(item["arg"])
        if not scored:
            continue
        top = scored[0][0]
        section = f"{item['arg']} [{item['status']}]"
        for rank, (sc, u) in enumerate(scored[:8]):
            add(u, section, include=(sc >= 0.8 * top and rank < 3), score=sc,
                order_key=(_priority_index(u, strat.priority), fi + 1, u.idx), rel=sc / top)
    for sub in strat.always:
        for u in bf.units:
            if sub in _path_text(u):
                add(u, "Always include", True, order_key=(_priority_index(u, strat.priority), 0, u.idx))
    for kw, target in strat.if_dropped:
        kw_t = set(_tokens(kw, strat.aliases))
        if any(it["status"] == "dropped" and kw_t and kw_t <= set(_tokens(it["arg"], strat.aliases))
               for it in flow_items):
            for u in bf.units:
                if target in _path_text(u):
                    add(u, f"Kick rule: {kw} dropped", True,
                        order_key=(_priority_index(u, strat.priority), 0, u.idx))
    rows.sort(key=lambda r: r["_key"])
    for i, r in enumerate(rows, 1):
        r["Order"] = i
        del r["_key"]
    if limit_sec:
        fit_to_time(rows, limit_sec)
    return rows


def unit_row(bf, u, section, wpm, overhead, kickable_subs=()):
    return {"unit": u.idx, "Include": True, "Order": 0, "Section": section, "Tag": u.tag[:110],
            "Where": u.path, "Read sec": round(u.seconds(wpm, overhead), 1),
            "Kickable": _matches_any(u, kickable_subs) if kickable_subs else False, "Basis": u.basis, "Rel": 1.0,
            "Source": "manual"}


# --------------------------------------------------------------------------- reading attached files
def extract_text(name, data):
    """Open an attached case (.docx, .pdf, .txt, .md). Returns (text, info). Raises ValueError with a plain message."""
    ext = name.lower().rsplit(".", 1)[-1] if "." in name else ""
    info = {"name": name, "kind": ext, "headings": [], "warnings": [], "pages": None}
    if ext == "docx":
        d = Document(io.BytesIO(data))
        lines = []
        for el in d.element.body.iterchildren():
            if el.tag == qn("w:p"):
                par = Paragraph(el, d._body)
                t = _clean_md(par.text)
                if not t:
                    continue
                if _heading_level(par):
                    info["headings"].append(t)
                lines.append(t)
            elif el.tag == qn("w:tbl"):
                cells = [_clean_md("".join(x.text or "" for x in tc.iter(qn("w:t")))) for tc in el.iter(qn("w:tc"))]
                lines.append(" | ".join(c for c in cells if c))
        text = "\n".join(lines)
    elif ext == "pdf":
        try:
            from pypdf import PdfReader
        except ImportError:
            raise ValueError("Reading PDFs needs one more library. In Terminal run: pip3 install --user pypdf "
                             "(then restart the tool). Or attach a .docx or .txt version instead.")
        rd = PdfReader(io.BytesIO(data))
        info["pages"] = len(rd.pages)
        pages = [(p.extract_text() or "") for p in rd.pages]
        empty = [i + 1 for i, t in enumerate(pages) if len(t.split()) < 10]
        if empty and len(empty) == len(pages):
            raise ValueError("That PDF has no selectable text (it looks scanned). Attach a Word or text version, "
                             "or paste the case instead.")
        if empty:
            info["warnings"].append(f"{len(empty)} page(s) had almost no text: {empty[:8]}")
        text = "\n".join(pages)
    elif ext in ("txt", "md", "text"):
        text = data.decode("utf-8", errors="replace")
    else:
        raise ValueError(f"Can't read .{ext or '?'} files. Attach .docx, .pdf, or .txt.")
    text = text.strip()
    if len(text.split()) < 30:
        info["warnings"].append("Almost no text was found in this file. Check it's the right one.")
    info["words"] = len(text.split())
    return text, info


def passage_labels(text, n=40):
    """First few words of each passage, so the person can see what the tool found in a case."""
    return [" ".join(c.split()[:10]) + ("..." if len(c.split()) > 10 else "") for c in chunk_case(text)[:n]]


# --------------------------------------------------------------------------- lead position (neg 1NC)
def lead_groups(bf):
    """Positions you can lead with: each Hat, plus each Block inside a Hat ('Hat > Block')."""
    groups = {}
    for u in bf.units:
        hat = u.hat or u.pocket or "(ungrouped)"
        groups.setdefault(hat, []).append(u.idx)
        if u.block:
            groups.setdefault(f"{hat} > {u.block}", []).append(u.idx)
    return groups


def rank_groups(bf, their_text, strat=None, top=6):
    """Rank positions in the block file by how well they fit the other side's case."""
    if not (their_text or "").strip():
        return []
    mt = Matcher(bf.units, strat.aliases if strat else {})
    best = {}
    chunks = chunk_case(their_text)
    for ch in chunks:
        per = {}
        for sc, u in mt.match_text(ch, floor=0.0):
            lab = u.hat or u.pocket or "(ungrouped)"
            per[lab] = max(per.get(lab, 0), sc)
        for lab, sc in per.items():
            best[lab] = best.get(lab, 0) + sc
    n = max(len(chunks), 1)
    return sorted(((lab, sc / n) for lab, sc in best.items()), key=lambda x: -x[1])[:top]


# --------------------------------------------------------------------------- coverage check
STRONG_FLOW = 1.2     # flow-line keyword score that counts as a real match (scale 0-3)
STRONG_CASE = 0.30    # passage score that counts as a real match


def coverage_report(bf, flow_items, case_text, included_ids, strat, wpm, overhead, limit_sec, pinned_ids=(),
                    sources=None):
    """Tool-side honesty check. For every argument: is there a block, is it checked, or did time run out?
    Also flags checked blocks that match nothing on the flow (possible padding)."""
    mt = Matcher(bf.units, strat.aliases if strat else {})
    inc, pinned = set(included_ids), set(pinned_ids)
    args = [("flow", it["arg"], it["status"], mt.match(it["arg"])) for it in flow_items]
    for ch in chunk_case(case_text or ""):
        label = " ".join(ch.split()[:10]) + "..."
        args.append(("case", label, "", mt.match_text(ch, floor=0.12)))
    rows, touched, weak_only = [], set(), set()
    for kind, label, status, cands in args:
        cut = STRONG_FLOW if kind == "flow" else STRONG_CASE
        strong = [(s, u) for s, u in cands if s >= cut]
        weak = [(s, u) for s, u in cands if s < cut]
        touched |= {u.idx for _, u in cands}
        have = [u for _, u in strong if u.idx in inc]
        have_w = [u for _, u in weak if u.idx in inc]
        if have:
            st, note = "COVERED", f"{len(have)} block(s): " + have[0].tag[:70]
        elif strong:
            u = strong[0][1]
            st, note = "NO TIME", f"Best block not checked ({round(u.seconds(wpm, overhead))}s): " + u.tag[:60]
        elif have_w:
            st, note = "WEAK", "Only a loose keyword match is checked: " + have_w[0].tag[:60]
            weak_only |= {u.idx for u in have_w}
        elif weak:
            st, note = "NO BLOCK", "Only loose matches exist: " + weak[0][1].tag[:60]
        else:
            st, note = "NO BLOCK", "Nothing in your block file matches this."
        rows.append({"Argument": label + (f" [{status}]" if status and status != "live" else ""),
                     "Status": st, "Detail": note})
    sources = sources or {}
    # padding = blocks the tool added only to use time, plus checked blocks that match nothing on the flow
    # and were not picked by you, the chat, or a rule
    filler = [bf.units[i] for i in inc if i not in pinned and
              (sources.get(i) == "filler" or (i not in touched and sources.get(i) in (None, "keyword")))]
    loose = [bf.units[i] for i in weak_only if i not in pinned]
    used = sum(bf.units[i].seconds(wpm, overhead) for i in inc)
    return {"rows": rows, "filler": filler, "loose": loose, "used": used, "left": limit_sec - used}


# --------------------------------------------------------------------------- ask Claude / ChatGPT (copy/paste)
def condense(text, max_chars):
    """Shrink a long pasted case to max_chars by keeping the start of every paragraph, so every
    contention and tag survives but the card bodies get cut. Returns (text, was_shortened)."""
    text = (text or "").strip()
    if len(text) <= max_chars:
        return text, False
    chunks = chunk_case(text, 55) or [text]
    out = text[:max_chars]
    for k in range(60, 9, -5):
        parts = [" ".join(c.split()[:k]) + (" ..." if len(c.split()) > k else "") for c in chunks]
        out = "\n".join(parts)
        if len(out) <= max_chars:
            return out, True
    return out[:max_chars], True


def build_prompt(bf, text, speech, side, limit_sec, wpm, overhead, strat=None, max_units=150,
                 weigh_sec=0, n_weigh=0, own_case="", max_chars=20000, case_text="", lead_ids=(),
                 lead_labels=()):
    """A ready-to-paste prompt, kept under max_chars. Returns (prompt, notes about what was shortened).
    text = the person's (messy) flow; case_text = the other side's case; limit_sec = refutation seconds
    including any lead position; weigh_sec = seconds of weighing."""
    notes = []
    has_case, has_own, has_flow = bool(case_text.strip()), bool(own_case.strip()), bool(text.strip())
    lead_ids = list(lead_ids)
    lead_sec = sum(bf.units[i].seconds(wpm, overhead) for i in lead_ids)
    blocks_sec = max(limit_sec - round(lead_sec), 0)
    total = limit_sec + weigh_sec
    words = round(weigh_sec * wpm / 60)
    head = [f"I'm a Lincoln-Douglas debater preparing a speech. I am on the {side} and giving the {speech}, which is "
            f"{total} seconds long. I speak at about {wpm} words per minute.\n"]
    secs = ["(A) what the other side argued"]
    if has_own:
        secs.append("(C) my own case")
    secs.insert(1, "(B) my numbered blocks")
    head.append("Below is " + ", ".join(secs) + ". Each block is one response I can read, with its estimated read "
                "time. Never invent a block number that isn't in (B).\n")
    if has_flow:
        head.append("MY FLOW NOTES IN (A) ARE MESSY. I wrote them fast during the round, with typos, abbreviations, and "
                    "half sentences. Decode them first: expand abbreviations, fix typos, merge duplicates, and use "
                    "their case in (A) to work out what a note refers to. If a note is truly undecipherable, list it "
                    "as UNCLEAR instead of guessing.\n")
    if lead_ids:
        head.append(f"ALREADY IN THE SPEECH ({round(lead_sec)} seconds, do not pick these): my lead position: "
                    + "; ".join(lead_labels) + f". That leaves {blocks_sec} seconds for the blocks you pick.\n")
    if blocks_sec > 0:
        head.append(
            f"TASK 1 - BLOCKS ({blocks_sec} seconds): Go through each argument in (A) one at a time. For each, pick "
            "your best 1 to 3 blocks that DIRECTLY ANSWER it, preferring blocks that respond to the specific warrant "
            "or claim and skipping blocks that only share a topic or would help their side. Then put all picks in "
            "the order I should read them, most important to winning first. Use most of the "
            f"{blocks_sec} seconds (add up the estimates) but do not go over. DO NOT PAD: never pick a block only to "
            "fill time. If no block truly answers an argument, say so. If a block is only a loose fit, still list "
            "it but mark it under WEAK FITS. If an argument deserves an answer but there isn't time, say so under "
            "NO TIME. If a status like dropped, extended, or contested ends a line, that is the argument's status "
            "in the round so far.\n")
    elif lead_ids:
        head.append("There is no time left for extra blocks after the lead. Do not pick blocks.\n")
    else:
        head.append("The blocks in (B) are for reference only. Do not pick blocks.\n")
    if weigh_sec > 0:
        n = n_weigh or 3
        task = "TASK 2 - WEIGHING" if blocks_sec > 0 else "TASK - WEIGHING"
        head.append(
            f"{task} ({weigh_sec} seconds, about {words} words total): Write the weighing as exactly {n} voting "
            f"issues. Choose the {n} issues that most decide who wins and compare my offense to theirs on magnitude, "
            "probability, timeframe, reversibility, scope, and which framework or layer comes first. Use what "
            "happened in the round from (A)" + (" and what my case argues from (C)" if has_own else "")
            + ". Only use claims my blocks, my case, or the flow support. Do not invent evidence, quotes, statistics, "
            "or cards. If I should kick one of my own arguments to protect the ones that win, make that one of the "
            "items. Write the SAY text the way I would say it out loud.\n")
    head.append("Reply in exactly this format (leave a section out only if it truly doesn't apply):")
    if has_flow:
        head.append("FLOW READ AS:\n1. the argument as you decoded it (status if known)\n2. ... (mark any UNCLEAR)")
    if blocks_sec > 0:
        head.append("PICKS: 12, 5, 30\n"
                    "Then one short line per pick: [12] the specific argument it answers and why it works.\n"
                    "NOT COVERED: arguments none of my blocks answer (or none)\n"
                    "NO TIME: arguments I have a block for but there isn't time to answer (or none)\n"
                    "WEAK FITS: picks that are only a loose fit, with why (or none)\n"
                    "UNUSED SECONDS: how many of the block seconds the picks leave empty\n"
                    "NEEDS MORE: which arguments need new blocks written or live analytics (or none)")
    if weigh_sec > 0:
        head.append("WEIGHING:\n1. TAG: one short tag-style sentence stating the weighing claim\n"
                    "SAY: what I will say, in spoken language\n2. TAG: ...\nSAY: ...\n"
                    f"(Keep the SAY text of all {n_weigh or 3} items to about {words} words combined.)")
    head.append("")
    fixed = "\n".join(head)

    a_case, a_cut = condense(case_text, int(max_chars * 0.35)) if has_case else ("", False)
    a_flow, f_cut = condense(text, int(max_chars * 0.12)) if has_flow else ("", False)
    c_txt, c_cut = condense(own_case, int(max_chars * 0.18)) if has_own else ("", False)
    if a_cut:
        notes.append(f"Their case was shortened from {len(case_text.strip()):,} to {len(a_case):,} characters "
                     "(each paragraph keeps its opening).")
    if f_cut:
        notes.append("Your flow notes were shortened.")
    if c_cut:
        notes.append(f"Your own case was shortened from {len(own_case.strip()):,} to {len(c_txt):,} characters.")
    a_block = "(A) WHAT THE OTHER SIDE ARGUED:\n"
    if has_case:
        a_block += "THEIR CASE:\n" + a_case + "\n"
    if has_flow:
        a_block += "MY FLOW NOTES (messy):\n" + a_flow + "\n"
    c_block = ("\n(C) MY OWN CASE (context only; do not pick blocks from this):\n" + c_txt) if has_own else ""

    budget = max_chars - len(fixed) - len(a_block) - len(c_block) - 40
    units = [u for u in bf.units if u.idx not in set(lead_ids)]
    mt = Matcher(units, strat.aliases if strat else {})
    probe = " ".join((a_case + " " + a_flow).split()[:700])
    score = {u.idx: sc for sc, u in mt.match_text(probe, floor=0.0)}
    ranked = sorted(units, key=lambda u: (-score.get(u.idx, 0), u.idx))
    if blocks_sec <= 0:
        ranked = ranked[:60]
    elif len(ranked) > max_units:
        ranked = ranked[:max_units]

    def line(u, compact):
        where = (u.block or u.hat or u.pocket) if compact else (u.path or u.pocket)
        return f"[{u.idx}] {where} > {u.tag[:100 if compact else 160]}  (~{round(u.seconds(wpm, overhead))}s)"

    keep, compact = list(ranked), False
    if sum(len(line(u, False)) + 1 for u in keep) > budget:
        compact = True
        notes.append("Block names were shortened to keep the prompt small.")
    while keep and sum(len(line(u, compact)) + 1 for u in keep) > budget and len(keep) > 12:
        keep.pop()
    if len(keep) < len(units) and blocks_sec > 0:
        notes.append(f"Only the {len(keep)} most relevant of your {len(units)} blocks are listed.")
    b_block = "(B) MY BLOCKS:\n" + "\n".join(line(u, compact) for u in sorted(keep, key=lambda u: u.idx))
    return "\n".join([fixed, a_block, b_block]) + c_block, notes


def make_prompt(*args, **kwargs):
    return build_prompt(*args, **kwargs)[0]


def build_gap_prompt(gaps, speech, side, wpm, secs_left, own_case="", max_chars=14000):
    """Second prompt: ask the chat to write analytics (and say what blocks to build) for the gaps."""
    n = max(len(gaps), 1)
    per = 45 if secs_left <= 0 else min(max(round(secs_left * wpm / 60 / n), 30), 120)
    lines = []
    for i, g in enumerate(gaps, 1):
        lines.append(f"{i}. {g['arg']}  [why: {g['why']}]")
        if g.get("text"):
            lines.append("   their wording: " + " ".join(g["text"].split()[:60]))
    own, _ = condense(own_case, 3500) if own_case.strip() else ("", False)
    budget = (f"I have about {secs_left} seconds left for these, so keep each around {per} words."
              if secs_left > 0 else
              f"I have no spare time yet, so keep each short (about {per} words) and I will decide what to cut.")
    p = (f"I'm a Lincoln-Douglas debater on the {side} giving the {speech}. I speak at about {wpm} words per minute. "
         "My prepared blocks don't cover the arguments below, or there wasn't time to answer them with blocks.\n\n"
         f"Write a short spoken ANALYTIC response for each one. {budget} Use only logic, warrants, uniqueness, link, "
         "and impact arguments. DO NOT invent evidence, quotes, statistics, or card names. If an argument really "
         "needs a card to win, say NEEDS CARD in the tag. Then list what blocks I should build before my next "
         "round.\n\n"
         "Reply in exactly this format:\nANALYTICS:\n1. ARG: the argument you are answering\n"
         "TAG: one short tag-style sentence\nSAY: what I will say out loud\n2. ARG: ...\n"
         "BLOCKS TO BUILD:\n- the argument: suggested tag, and what evidence or warrant to find\n\n"
         "ARGUMENTS WITH NO BLOCK OR NO TIME:\n" + "\n".join(lines) + "\n")
    if own:
        p += "\nMY OWN CASE (context):\n" + own + "\n"
    return p[:max_chars]


_HEADERS = ["FLOW READ AS", "PICKS", "NOT COVERED", "NO TIME", "WEAK FITS", "UNUSED SECONDS", "NEEDS MORE",
            "WEIGHING", "ANALYTICS", "BLOCKS TO BUILD"]


def parse_report(answer):
    """Split a reply into its labelled sections. Returns {header: [lines]}."""
    pat = re.compile(r"^[*_#\s]*(" + "|".join(_HEADERS) + r")[*_\s]*:?[*_\s]*(.*)$", re.I)
    out, cur = {}, None
    for raw in (answer or "").splitlines():
        s = raw.strip()
        m = pat.match(s)
        if m and (m.group(1).upper() != "PICKS" or True):
            cur = m.group(1).upper()
            rest = _clean_md(m.group(2))
            out.setdefault(cur, [])
            if rest and rest.lower() not in ("none", "n/a"):
                out[cur].append(rest)
            elif rest:
                out[cur].append("none")
        elif cur and s:
            out[cur].append(_clean_md(s))
    return out


def parse_analytics(answer):
    """Returns (analytics [{'Arg','Tag','Say'}], blocks_to_build [str])."""
    rep = parse_report(answer)
    items, cur, mode = [], None, None
    m = None
    for m in re.finditer(r"^[*_#\s]*ANALYTICS[*_\s]*:?[*_\s]*$", answer or "", re.I | re.M):
        pass
    text = answer[m.end():] if m else (answer or "")
    for raw in text.splitlines():
        s = raw.strip()
        if re.match(r"^[*_#\s]*BLOCKS TO BUILD", s, re.I):
            break
        ma = re.match(r"^[*_#\s-]*(?:\d+[.)]\s*)?[*_#\s-]*ARG[*_\s]*:[*_\s]*(.*)$", s, re.I)
        mt = re.match(r"^[*_#\s-]*(?:\d+[.)]\s*)?[*_#\s-]*TAG[*_\s]*:[*_\s]*(.*)$", s, re.I)
        ms = re.match(r"^[*_#\s-]*SAY[*_\s]*:[*_\s]*(.*)$", s, re.I)
        if ma:
            cur = {"Arg": _clean_md(ma.group(1)), "Tag": "", "Say": ""}
            items.append(cur)
            mode = "arg"
        elif mt:
            if cur is None or cur["Tag"]:
                cur = {"Arg": "", "Tag": "", "Say": ""}
                items.append(cur)
            cur["Tag"] = _clean_md(mt.group(1))
            mode = "tag"
        elif ms and cur is not None:
            cur["Say"] = _clean_md(ms.group(1))
            mode = "say"
        elif cur is not None and s and mode == "say":
            cur["Say"] = (cur["Say"] + " " + _clean_md(s)).strip()
    build = [re.sub(r"^[-*•\d.)\s]+", "", x) for x in rep.get("BLOCKS TO BUILD", []) if x and x != "none"]
    return [i for i in items if i["Tag"] or i["Say"]], build


def parse_picks(answer, n_units):
    """Pull block numbers, in order, out of the reply. An empty PICKS line means no picks."""
    m = re.search(r"^\W*PICKS\W*:[ \t]*(.*)$", answer, re.I | re.M)
    nums = re.findall(r"\d+", m.group(1)) if m else re.findall(r"\[(\d+)\]", answer)
    out = []
    for x in nums:
        i = int(x)
        if 0 <= i < n_units and i not in out:
            out.append(i)
    return out


def picks_said_none(answer):
    return bool(re.search(r"^\W*PICKS\W*:[ \t]*(none|n/a|no\b|$)", answer, re.I | re.M))


def _clean_md(t):
    return re.sub(r"\s+", " ", (t or "").replace("**", "").replace("__", "")).strip(" *_#\t")


def parse_weighing(answer):
    """Pull the TAG / SAY pairs out of a reply. Returns [{'Tag':..., 'Say':...}, ...]."""
    m = None
    for m in re.finditer(r"^\W*WEIGHING\W*:?[ \t]*$", answer, re.I | re.M):
        pass
    text = answer[m.end():] if m else answer
    items, cur, mode = [], None, None
    for raw in text.splitlines():
        s = raw.strip()
        if re.match(r"^\W*(NOT COVERED|PICKS)\b", s, re.I):
            mode = None
            continue
        mt = re.match(r"^[*_#\s-]*(?:\d+[.)]\s*)?[*_#\s-]*TAG[*_\s]*:[*_\s]*(.*)$", s, re.I)
        ms = re.match(r"^[*_#\s-]*SAY[*_\s]*:[*_\s]*(.*)$", s, re.I)
        if mt:
            cur = {"Tag": _clean_md(mt.group(1)), "Say": ""}
            items.append(cur)
            mode = "tag"
        elif ms and cur is not None:
            cur["Say"] = _clean_md(ms.group(1))
            mode = "say"
        elif cur is not None and s and mode == "say":
            cur["Say"] = (cur["Say"] + " " + _clean_md(s)).strip()
        elif cur is not None and s and mode == "tag":
            cur["Tag"] = (cur["Tag"] + " " + _clean_md(s)).strip()
    return [i for i in items if i["Tag"]]


def weigh_seconds(items, wpm):
    """Spoken length of the weighing, from the SAY text (or the tag if there is no SAY text)."""
    words = sum(len((i.get("Say") or i.get("Tag") or "").split()) for i in items)
    return words / wpm * 60


# --------------------------------------------------------------------------- export
def fmt_time(sec):
    sec = int(round(sec))
    return f"{sec // 60}:{sec % 60:02d}"


def _add(doc, text, style, bold=False, size=None):
    try:
        p = doc.add_paragraph(style=style)
    except KeyError:
        p = doc.add_paragraph()
        bold = True
    p.paragraph_format.page_break_before = False   # Verbatim headings force page breaks
    run = p.add_run(text)
    run.bold = bold or None
    if size:
        from docx.shared import Pt
        run.font.size = Pt(size)
    return p


def export_docx(bf, rows, title, subtitle, limit_sec, wpm, overhead, weighing=None, show_say=True, analytics=None):
    """rows: dicts with unit, Section, Order (already filtered to Include=True)."""
    doc = Document(io.BytesIO(bf.data))            # reuse the block file's styles
    # Persistent anti-generative-AI notice: visible on every page of exported docs.
    for section in doc.sections:
        header = section.header
        hp = header.paragraphs[0]
        hp.alignment = 1
        hr = hp.add_run("IMPORTANT: I OPPOSE GENERATIVE AI IN DEBATE — MOCK ROUNDS ONLY; NEVER USE TO GENERATE A COMPETITIVE-ROUND SPEECH!!!")
        hr.bold = True
        hr.font.size = Pt(8)
        footer = section.footer
        fp = footer.paragraphs[0]
        fp.alignment = 1
        fr = fp.add_run("DEBATE SHOULD DEVELOP YOUR OWN THINKING. DO YOUR OWN RESEARCH, FLOWING, ANALYSIS, AND WRITING!!!")
        fr.bold = True
        fr.font.size = Pt(8)
    body = doc.element.body
    for child in list(body):
        if child.tag != qn("w:sectPr"):
            body.remove(child)
    sect = body.find(qn("w:sectPr"))

    rows = sorted(rows, key=lambda r: r["Order"])
    weighing = [w for w in (weighing or []) if (w.get("Tag") or "").strip()]
    analytics = [a for a in (analytics or []) if (a.get("Tag") or a.get("Say") or "").strip()]
    ana_sec = sum(len((a.get("Say") or a.get("Tag") or "").split()) for a in analytics) / wpm * 60
    total = sum(bf.units[r["unit"]].seconds(wpm, overhead) for r in rows) + weigh_seconds(weighing, wpm) + ana_sec
    over = total - limit_sec
    _add(doc, "IMPORTANT: I AM AGAINST GENERATIVE AI IN DEBATE!!!", "Heading 1", bold=True)
    _add(doc, "THIS TOOL IS AN EXPERIMENT FOR MOCK ROUNDS. DO NOT USE IT TO GENERATE OR ASSEMBLE SPEECHES DURING COMPETITIVE ROUNDS. THE THINKING SHOULD COME FROM YOU!!!", "Normal", bold=True)
    _add(doc, title, "Heading 1")
    status = (f"{fmt_time(over)} OVER" if over > 0 else f"{fmt_time(-over)} under")
    _add(doc, f"{subtitle}   |   Est. read time {fmt_time(total)} of {fmt_time(limit_sec)} ({status})"
              f"   |   {wpm} wpm", "Normal", bold=True)

    section_times = {}
    for r in rows:
        section_times[r["Section"]] = section_times.get(r["Section"], 0) + \
            bf.units[r["unit"]].seconds(wpm, overhead)
    last = None
    for r in rows:
        u = bf.units[r["unit"]]
        if r["Section"] != last:
            _add(doc, f"{r['Section']}  ({fmt_time(section_times[r['Section']])})", "Heading 2")
            last = r["Section"]
        for el in u.elements:
            new = copy.deepcopy(el)
            for s in new.findall(".//" + qn("w:sectPr")):
                s.getparent().remove(s)
            sect.addprevious(new)
    if weighing:
        _add(doc, f"WEIGHING  ({fmt_time(weigh_seconds(weighing, wpm))})", "Heading 2")
        for w in weighing:
            _add(doc, w["Tag"].strip(), "Heading 4")
            if show_say and (w.get("Say") or "").strip():
                _add(doc, w["Say"].strip(), "Normal")
    if analytics:
        _add(doc, f"ANALYTICS - AI-written, check before reading  ({fmt_time(ana_sec)})", "Heading 2")
        for a in analytics:
            if (a.get("Arg") or "").strip():
                _add(doc, "vs. " + a["Arg"].strip(), "Normal", bold=True)
            _add(doc, (a.get("Tag") or "Analytic").strip(), "Heading 4")
            if (a.get("Say") or "").strip():
                _add(doc, a["Say"].strip(), "Normal")
    _add(doc, "ANALYTICS (write live)", "Heading 2")
    _add(doc, "", "Normal")
    _add(doc, "", "Normal")
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


# --------------------------------------------------------------------------- AI-mode export
def _strip_foreign(el):
    """Make a copied paragraph safe to paste into another document (no dangling links, images, notes)."""
    for h in list(el.iter(qn("w:hyperlink"))):
        parent = h.getparent()
        i = parent.index(h)
        for child in list(h):
            parent.insert(i, child)
            i += 1
        parent.remove(h)
    for tag in ("w:drawing", "w:pict", "w:object", "w:footnoteReference", "w:endnoteReference",
                "w:commentReference", "w:commentRangeStart", "w:commentRangeEnd"):
        for x in list(el.iter(qn(tag))):
            x.getparent().remove(x)
    for sp in list(el.iter(qn("w:sectPr"))):
        sp.getparent().remove(sp)
    return el


def _merge_styles(dst_doc, src_doc):
    have = {x.get(qn("w:styleId")) for x in dst_doc.styles.element.findall(qn("w:style"))}
    for x in src_doc.styles.element.findall(qn("w:style")):
        if x.get(qn("w:styleId")) not in have:
            dst_doc.styles.element.append(copy.deepcopy(x))


def analytic_seconds(say, tag, wpm):
    return len((say or tag or "").split()) / wpm * 60


def item_seconds(pools, it, wpm, overhead):
    if it.get("kind") == "analytic":
        return analytic_seconds(it.get("Say"), it.get("Tag"), wpm)
    return pools[it["src"]].units[int(it["unit"])].seconds(wpm, overhead)


def export_items(pools, items, title, subtitle, total_sec, wpm, overhead, weighing=None, show_say=True):
    """pools: {'B': BlockFile, 'C': own case BlockFile, 'T': theory BlockFile} (None = absent).
    items: dicts with kind ('block'/'analytic'), src, unit, Section, Tag, Say, Order. Written in Order."""
    avail = [b for b in pools.values() if b]
    doc = Document(io.BytesIO(avail[0].data)) if avail else Document()
    for b in avail[1:]:
        _merge_styles(doc, b.doc)
    # Persistent anti-generative-AI notice: visible on every page of exported docs.
    for section in doc.sections:
        header = section.header
        hp = header.paragraphs[0]
        hp.alignment = 1
        hr = hp.add_run("IMPORTANT: I OPPOSE GENERATIVE AI IN DEBATE — MOCK ROUNDS ONLY; NEVER USE TO GENERATE A COMPETITIVE-ROUND SPEECH!!!")
        hr.bold = True
        hr.font.size = Pt(8)
        footer = section.footer
        fp = footer.paragraphs[0]
        fp.alignment = 1
        fr = fp.add_run("DEBATE SHOULD DEVELOP YOUR OWN THINKING. DO YOUR OWN RESEARCH, FLOWING, ANALYSIS, AND WRITING!!!")
        fr.bold = True
        fr.font.size = Pt(8)
    body = doc.element.body
    for child in list(body):
        if child.tag != qn("w:sectPr"):
            body.remove(child)
    sect = body.find(qn("w:sectPr"))
    items = sorted(items, key=lambda r: r["Order"])
    weighing = [w for w in (weighing or []) if (w.get("Tag") or "").strip()]
    main = sum(item_seconds(pools, r, wpm, overhead) for r in items)
    total = main + weigh_seconds(weighing, wpm)
    over = total - total_sec
    _add(doc, "IMPORTANT: I AM AGAINST GENERATIVE AI IN DEBATE!!!", "Heading 1", bold=True)
    _add(doc, "THIS TOOL IS AN EXPERIMENT FOR MOCK ROUNDS. DO NOT USE IT TO GENERATE OR ASSEMBLE SPEECHES DURING COMPETITIVE ROUNDS. THE THINKING SHOULD COME FROM YOU!!!", "Normal", bold=True)
    _add(doc, title, "Heading 1")
    status = f"{fmt_time(over)} OVER" if over > 0 else f"{fmt_time(-over)} under"
    _add(doc, f"{subtitle}   |   Est. read time {fmt_time(total)} of {fmt_time(total_sec)} ({status})"
              f"   |   {wpm} wpm", "Normal", bold=True)
    groups = []
    for r in items:
        if groups and groups[-1][0] == r["Section"]:
            groups[-1][1].append(r)
        else:
            groups.append((r["Section"], [r]))
    for sec, rs in groups:
        t = sum(item_seconds(pools, r, wpm, overhead) for r in rs)
        _add(doc, f"{sec}  ({fmt_time(t)})", "Heading 2")
        for r in rs:
            if r["kind"] == "analytic":
                _add(doc, "AI-written analytic - check before reading", "Normal", bold=True, size=8)
                _add(doc, (r.get("Tag") or "Analytic").strip(), "Heading 4")
                if (r.get("Say") or "").strip():
                    _add(doc, r["Say"].strip(), "Normal")
            else:
                for el in pools[r["src"]].units[int(r["unit"])].elements:
                    sect.addprevious(_strip_foreign(copy.deepcopy(el)))
    if weighing:
        _add(doc, f"WEIGHING  ({fmt_time(weigh_seconds(weighing, wpm))})", "Heading 2")
        for w in weighing:
            _add(doc, w["Tag"].strip(), "Heading 4")
            if show_say and (w.get("Say") or "").strip():
                _add(doc, w["Say"].strip(), "Normal")
    _add(doc, "ANALYTICS (write live)", "Heading 2")
    _add(doc, "", "Normal")
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()
