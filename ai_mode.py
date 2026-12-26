"""
ai_mode.py - the AI does the thinking: reads the round, decides where a carded block is worth it and where a short
spoken analytic is better, and returns a speech plan as JSON. Uses a free Gemini API key (no extra libraries).
The same prompt also works pasted into ChatGPT/Claude as a backup.
"""
import json
import re
import urllib.error
import urllib.request

import speech_builder as sb

VERSION = 12
FALLBACKS = []        # other models to try if the chosen one isn't available (set by the app)
LAST_MODEL = [""]
WAIT = [4]           # seconds to wait before retrying an overloaded model
API = "https://generativelanguage.googleapis.com/v1beta"

ROLES = {
    "1NC (NC)": (
        "The NC is the negative constructive (the first negative speech). It does two jobs: (1) it reads my negative "
        "position(s) - the OFF-CASE arguments listed in (C) and, if they exist, theory in (T) - and (2) it answers "
        "the affirmative's case. FIRST decide which of my positions to run: (C) starts with a POSITIONS list, and you "
        "choose from it. You MUST run AT LEAST TWO of my positions (if (C) has only one position, run at least two of "
        "its arguments), because a negative needs real arguments. How many more, and "
        "how the time splits between positions and case answers, is your strategic call: read as many positions as "
        "fit while still answering what actually threatens me in their case. Your SPEECH must START with the items of "
        "the positions you chose, in reading order. A position is all the (C) items that "
        "share the same path; if you run it, include its items in reading order. Put the positions first, then case "
        "answers, unless the round clearly calls for the reverse."),
    "NR": (
        "The NR is the negative rebuttal (final negative speech). It collapses: choose the one or two arguments I am "
        "winning and go for them, and kick the rest ON PURPOSE (list each kicked argument and why in "
        "dropped_on_purpose). Answer what the 1AR said against the arguments I keep, extend my warrants, then "
        "weigh. No new arguments."),
    "1AR": (
        "The 1AR is the affirmative's first rebuttal. It has to answer everything the negative put out that "
        "matters, because the 2AR can only use what was said here, and it must rebuild any of my own case that "
        "they attacked. Use my own case items from (C) to extend/rebuild and put those LAST. Do not leave an "
        "argument unanswered unless dropping it is strategic and you say so in dropped_on_purpose."),
    "2AR": (
        "The 2AR is the affirmative's final speech. No new arguments and no new evidence. It is weighing only: "
        "collapse to the voting issues I am winning and explain why they beat the negative's offense."),
}

LEVELS = {
    "Lay": (
        "The judge is a LAY judge (parent or new judge). Speak in plain English with no debate jargon. Prefer fewer "
        "arguments, each explained clearly with real-world examples. Prefer a clear spoken analytic over a card "
        "unless a card genuinely wins that point, and use only the best cards. Weigh simply (what matters most and "
        "why). Do not pick theory or technical arguments."),
    "Circuit": (
        "The judge is a CIRCUIT / flow judge. Line-by-line is expected, technical language is fine, and more "
        "arguments and more cards are fine. Use blocks for anything that is being proven. Theory and kritiks are "
        "fine unless the judge paradigm says otherwise."),
}

PROVE_FRAME = (
    "HOW TO CHOOSE BETWEEN A CARDED BLOCK AND A SPOKEN ANALYTIC. For every argument, first decide what kind of move "
    "it is.\n"
    "- PROVE: the move does real work, e.g. showing the resolution causes a new harm, fails its own goal, or "
    "misallocates resources. Use a carded block from my files here: pre-written, fast and warranted. If a "
    "close call, go carded.\n"
    "- FRAME: the move frames or asks something instead of proving it, e.g. who bears the burden, what counts as "
    "the standard, how to read a term. Do NOT use a long block. Write a short ANALYTIC: the claim, one simple "
    "reason, and at most one example (about 35-90 words spoken). No card needed unless the opponent made a specific "
    "counter-argument that needs evidence.\n"
    "- Lead with logic and only pull a card when it actually wins that sub-issue.\n"
    "- Analytics may use logic, warrants, link and impact reasoning only. NEVER invent evidence, quotes, "
    "statistics, authors, or card names. If a point truly needs a card I do not have, write the analytic and list "
    "the missing card under needs_blocks."
)

NEVER_DROP = (
    "NOTHING IS EVER DROPPED BY ACCIDENT. Every argument the other side made (decode them from (A) and my flow) "
    "must end up in exactly one of: answered by a block, answered by an analytic, or listed in dropped_on_purpose "
    "with a STRATEGIC reason (for example: kicking it to collapse, it is irrelevant to the judge's decision, or it "
    "helps me if they keep it). Running out of time is NOT a strategic reason: if there is no time, list it under "
    "no_time instead. If none of my blocks answer something, list it under not_covered. Also keep my own offense "
    "alive: do not abandon my own arguments unless you say why."
)

def balance_limits(level, main_sec):
    """(max number of carded blocks, minimum share of the non-position time that must be spoken analytics)."""
    if level == "Lay":
        return max(2, round(main_sec / 120)), 0.5
    return max(3, round(main_sec / 70)), 0.3


def balance_text(level, main_sec):
    mx, share = balance_limits(level, main_sec)
    return (
        "BALANCE (important). Cards are for PROVING; most of the speech should be YOU explaining and answering in "
        "your own words.\n"
        f"- Pick at most {mx} carded blocks (B or T items) in the whole speech, and at most ONE block per argument. "
        "Pick fewer if fewer truly win. Do not scatter many small blocks.\n"
        f"- At least {round(share * 100)}% of the time that is not used by my own positions must be spoken ANALYTICS "
        "(answers, explanations of why a warrant fails, impact comparison, framing). An analytic is 40-120 words: the "
        "claim, the reason, and an example. If no block answers an argument well, write an analytic for it instead of "
        "forcing a weak block.\n"
        "- Blocks are inserted by the program exactly as written, so just name them by ID.\n"
        "- Keep the speech focused: fewer, stronger answers beat a long list.\n")


HONESTY = (
    "HONESTY RULES. Never choose a block just to use up time: fill leftover time with real analysis instead. Only "
    "pick a block if it directly answers or supports a specific argument; if it is only a loose fit say so in the why "
    "field and start it with 'LOOSE FIT:'. If there is no block for something, say so under not_covered and answer it "
    "with an analytic. Never invent a block id, a quote, a statistic or an author."
)

SCHEMA = """Reply with ONLY one JSON object (no markdown fences, no text outside it) shaped exactly like this:
{
  "summary": "2-3 sentences: the plan for this speech and why",
  "flow": ["each argument on the round decoded from the messy flow/their case, with status if known"],
  "unclear": ["flow notes you could not decode"],
  "speech": [
    {"id": "B12", "type": "BLOCK", "move": "PROVE", "answers": "the specific argument this answers or the position it is",
     "why": "one short reason"},
    {"id": null, "type": "ANALYTIC", "move": "FRAME", "answers": "what it answers", "tag": "one short tag-style sentence",
     "say": "what I say out loud: claim, one reason, at most one example", "why": "one short reason"}
  ],
  "weighing": [{"tag": "one short tag-style sentence", "say": "what I say out loud"}],
  "positions_run": ["each of my own positions (from the POSITIONS list) that you run"],
  "positions_not_run": [{"position": "a position you did not run", "reason": "why"}],
  "dropped_on_purpose": [{"arg": "argument", "reason": "the strategic reason"}],
  "not_covered": ["arguments none of my blocks answer"],
  "no_time": ["arguments I have a block for but there is no time to answer"],
  "needs_blocks": ["blocks or cards I should build before the next round"],
  "paradigm_notes": ["each way the judge paradigm changed your choices, quoting its words; and any conflict with my strategy rules"],
  "time_check": "show the sum: block seconds + analytic seconds = total"
}
Rules for the JSON: "speech" is in the exact order I will read it. "id" is a letter and number from the lists below
(B = my blocks, C = my own case, T = my theory) and must exist. type is BLOCK (has id) or ANALYTIC (id null).
move is one of PROVE, FRAME, POSITION (reading my own off-case position), EXTEND, REBUILD. Use empty lists, not
missing keys."""


SCHEMA_TEXT = """Reply in PLAIN TEXT in exactly this format. No JSON, no tables, no code blocks. Put each header on its own
line, in this order. A line is only read as a speech item if it starts with [B12], [C3], [T5] or [ANALYTIC].

SUMMARY: 2-3 sentences: the plan for this speech and why
FLOW READ AS:
1. each argument on the round, decoded from the messy flow and their case (status if known)
UNCLEAR: flow notes you could not decode (or none)
POSITIONS RUN: each of my own positions (from the POSITIONS list in (C)) that you run, decided BEFORE the speech list (or none)
POSITIONS NOT RUN: a position - why you did not run it (one per line, or none)
SPEECH:
[B12] PROVE | answers: the specific argument it answers | why: one short reason
[C3] POSITION | answers: the position it is | why: one short reason
[ANALYTIC] FRAME | answers: what it answers | why: one short reason
TAG: one short tag-style sentence
SAY: what I say out loud: claim, one reason, at most one example
(one line per block, in the exact order I will read them. B = my blocks, C = my own case, T = my theory, with the
numbers from the lists below. An analytic has its TAG: and SAY: lines right under its line. The move word is one of
PROVE, FRAME, POSITION, EXTEND, REBUILD.)
WEIGHING:
1. TAG: one short tag-style sentence
SAY: what I say out loud
2. TAG: ...
SAY: ...
LEFT OUT ON PURPOSE: an argument - the strategic reason (one per line, or none)
NOT COVERED: arguments none of my blocks answer (or none)
NO TIME: arguments I have a block for but no time to answer (or none)
NEEDS BLOCKS: blocks or cards I should build before the next round (or none)
PARADIGM NOTES: each way the judge paradigm changed your choices, quoting it (or none)
TIME CHECK: block seconds + analytic seconds = total"""

_TEXT_NAMES = (("positions_not_run", "POSITIONS NOT RUN"), ("positions_run", "POSITIONS RUN"),
               ("dropped_on_purpose", "LEFT OUT ON PURPOSE"), ("not_covered", "NOT COVERED"), ("no_time", "NO TIME"),
               ("needs_blocks", "NEEDS BLOCKS"), ("paradigm_notes", "PARADIGM NOTES"), ('"speech"', "SPEECH"),
               ('"weighing"', "WEIGHING"))


# --------------------------------------------------------------------------- prompt
def _where(u):
    return u.path or u.pocket or "(no heading)"


def position_groups(own_bf):
    """My own positions: the items of the case file that share a path (hat > block). {path: [item numbers]}"""
    groups = {}
    for u in (own_bf.units if own_bf else []):
        groups.setdefault(_where(u), []).append(u.idx + 1)
    return groups


def _line(letter, n, u, wpm, overhead, tier):
    """tier 0: full tag + the first words that are actually read; 1: full tag; 2: short."""
    if tier >= 2:
        return f"[{letter}{n}] {(u.block or u.hat or u.pocket)} > {u.tag[:90]}  (~{round(u.seconds(wpm, overhead))}s)"
    out = f"[{letter}{n}] {_where(u)} > {u.tag[:240 if tier == 0 else 160]}  (~{round(u.seconds(wpm, overhead))}s)"
    if tier == 0 and getattr(u, "read_text", ""):
        words = u.read_text.split()
        out += ' | says: "' + " ".join(words[:32]) + (" ..." if len(words) > 32 else "") + '"'
    return out


def build_prompt(side, speech, main_sec, weigh_sec, n_weigh, wpm, overhead, level, paradigm, their_text,
                 flow_text, pools, own_context="", strat_lines=(), max_chars=150000, fmt="json"):
    """pools = {'B': BlockFile|None, 'C': BlockFile|None, 'T': BlockFile|None}.
    Returns (prompt, notes, listed ids per pool)."""
    notes = []
    total = main_sec + weigh_sec
    lo = max(round(main_sec) - 15, 0)
    words = round(weigh_sec * wpm / 60)
    head = [f"You are an expert Lincoln-Douglas debate coach building a speech for a student. I am on the {side} and "
            f"giving the {speech}. The whole speech is {total} seconds and I speak at about {wpm} words per minute.\n"]
    head.append("HOW THIS WORKS: A program will put my exact blocks into my Word document using the IDs you choose (B12, C3, T5). You do NOT need the block text and you must not rewrite or reproduce my blocks: you only choose IDs from the lists below, write the short analytics, and give the plan. Everything you need is in this message. Do not ask me to upload or send anything, and do not ask questions; if something is unclear, make the best choice and note it in the lists.\n")
    head.append("ROLE OF THIS SPEECH: " + ROLES.get(speech, "") + "\n")
    head.append(LEVELS.get(level, "") + "\n")
    if paradigm.strip():
        head.append("JUDGE PARADIGM (pasted by me, adapt to it: speed, theory, jargon, cards vs analytics, framework, "
                    "anything it says. In paradigm_notes say each way it changed your choices, quoting it. If it "
                    "conflicts with my strategy rules, do not silently choose: report the conflict):\n"
                    + paradigm.strip()[:6000] + "\n")
    head.append(PROVE_FRAME + "\n")
    head.append(NEVER_DROP + "\n")
    if main_sec > 0:
        head.append(balance_text(level, main_sec))
    if strat_lines:
        head.append("MY STANDING STRATEGY RULES (follow them unless the paradigm or time makes it impossible, and "
                    "say so):\n" + "\n".join("- " + x for x in strat_lines[:40]) + "\n")
    if main_sec > 0:
        head.append(
            f"TIME FOR THE SPEECH LIST: {main_sec} seconds. Add up the (~Ns) of every block you pick plus every "
            f"analytic at {wpm} words per minute (words / {wpm} x 60). The total MUST be between {lo} and {main_sec} "
            f"seconds. NEVER go over {main_sec} and NEVER come in under {lo}: the whole time must be used. If you are "
            "short, fill it with real analysis, not filler and not weak blocks: a deeper explanation of why my "
            "positions and warrants win, impact comparison, and answers to the responses they will likely make. "
            "Use no invented evidence.\n")
    else:
        head.append("There is no block time in this speech: leave \"speech\" as an empty list.\n")
    if weigh_sec > 0:
        n = n_weigh or 3
        head.append(
            f"WEIGHING ({weigh_sec} seconds, about {words} words total of SAY text): write exactly {n} voting issues "
            "as TAG + SAY. Pick the issues that most decide the round and compare my offense to theirs "
            "(magnitude, probability, timeframe, reversibility, scope, which framework comes first). Use only "
            "what the round, my blocks, and my case support.\n")
    else:
        head.append('Leave "weighing" as an empty list.\n')
    head.append(HONESTY + "\n")
    fixed = "\n".join(head)
    if fmt == "text":
        for a_, b_ in _TEXT_NAMES:
            fixed = fixed.replace(a_, b_)
        fixed += "\n" + SCHEMA_TEXT
    else:
        fixed += "\n" + SCHEMA

    a_case = (their_text or "").strip()
    a_flow = (flow_text or "").strip()
    cap = int(max_chars * 0.35)
    if len(a_case) > cap:
        a_case, _ = sb.condense(a_case, cap)
        notes.append("Their case was shortened (each paragraph keeps its opening) to fit the length limit.")
    a = "\n(A) WHAT THE OTHER SIDE ARGUED\n"
    if a_case:
        a += "THEIR CASE:\n" + a_case + "\n"
    if a_flow:
        a += ("MY FLOW NOTES (messy: typos, abbreviations, half sentences. Decode them first, using their case to "
              "work out what a note means. List a note under unclear rather than guessing):\n" + a_flow + "\n")
    if not (a_case or a_flow):
        a += "(nothing given)\n"
    ctx = ""
    if own_context.strip():
        c, cut = sb.condense(own_context, int(max_chars * 0.15))
        ctx = "\n(C-context) MY OWN CASE AS TEXT (read-only, for weighing and consistency; cannot be picked):\n" + c + "\n"
        if cut:
            notes.append("Your own case text was shortened.")

    budget = max_chars - len(fixed) - len(a) - len(ctx) - 400
    sections, listed = [], {}
    names = {"B": "(B) MY BLOCKS (pick with id like B12)",
             "C": "(C) MY OWN CASE: my off-case positions and case arguments (pick with id like C3)",
             "T": "(T) MY THEORY FILE (pick with id like T5)"}
    probe = " ".join((a_case + " " + a_flow).split()[:700])
    for letter in "CTB":
        bf = pools.get(letter)
        if not bf or not bf.units:
            continue
        units = list(bf.units)
        order = [u.idx for u in units]
        if letter == "B" and probe.strip():                # only used if the list has to be trimmed
            mt = sb.Matcher(units)
            score = {u.idx: s for s, u in mt.match_text(probe, floor=0.0)}
            order = [u.idx for u in sorted(units, key=lambda u: (-score.get(u.idx, 0), u.idx))]
        sections.append((letter, bf, order))
    # make sure ALL of my blocks fit: if the list would not fit, shorten their case further (never drop my blocks)
    need2 = sum(len(_line(l, u.idx + 1, u, wpm, overhead, 2)) + 1 for l, bf, _ in sections for u in bf.units)
    if budget < need2 and a_case:
        new_cap = max(1500, len(a_case) - (need2 - budget) - 200)
        short_case, _cut = sb.condense(a_case, new_cap)
        a = a.replace("THEIR CASE:\n" + a_case + "\n", "THEIR CASE:\n" + short_case + "\n")
        budget += len(a_case) - len(short_case)
        a_case = short_case
        notes.append("Their case was shortened further so that all of your blocks could be listed.")
    lines_by = {}
    tier = 2
    for t_ in (0, 1, 2):
        full = sum(len(_line(l, u.idx + 1, u, wpm, overhead, t_)) + 1 for l, bf, _ in sections for u in bf.units)
        if full <= budget:
            tier = t_
            break
    if tier == 1:
        notes.append("Block descriptions were shortened (the text excerpts were left out) to fit the length limit.")
    elif tier == 2:
        notes.append("Block names were shortened to keep the prompt within the length limit.")
    used = 0
    for letter, bf, order in sections:
        share = []
        for i in order:
            ln = _line(letter, i + 1, bf.units[i], wpm, overhead, tier)
            if used + len(ln) + 1 > budget and letter == "B":
                continue
            used += len(ln) + 1
            share.append((i, ln))
        share.sort()
        if letter == "B" and len(share) < len(bf.units):
            notes.append(f"Only the {len(share)} most relevant of your {len(bf.units)} blocks are listed "
                         "(raise the max prompt length to list them all).")
        lines_by[letter] = [ln for _, ln in share]
        listed[letter] = {i + 1 for i, _ in share}
        pos_text = ""
        if letter == "C":
            pg = position_groups(bf)
            pos_text = ("POSITIONS (choose which to run; an item belongs to the position with its path):\n" + "\n".join(
                f"P{k}: {path} - items C{v[0]}-C{v[-1]} ({len(v)} items, ~{round(sum(bf.units[i - 1].seconds(wpm, overhead) for i in v))}s)"
                for k, (path, v) in enumerate(pg.items(), 1)) + "\n")
        sections_text = names[letter] + ":\n" + pos_text + "\n".join(lines_by[letter]) + "\n"
        lines_by[letter] = sections_text
    body = a + ctx + "".join("\n" + lines_by[l] for l in "CTB" if l in lines_by)
    if "C" not in lines_by and not own_context.strip():
        body += "\n(C) MY OWN CASE: none attached.\n"
    return fixed + "\n" + body, notes, listed


# --------------------------------------------------------------------------- reading the reply
class ReplyFormatError(ValueError):
    def __init__(self, msg, raw=""):
        super().__init__(msg)
        self.raw = raw


def _close_json(t):
    """Best-effort repair of a cut-off JSON reply: close an open string, drop a dangling comma, close brackets."""
    stack, in_str, esc = [], False, False
    for ch in t:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]" and stack:
            stack.pop()
    if in_str:
        t += '"'
    t = re.sub(r"[,:]\s*$", "", t.rstrip())
    return t + "".join(reversed(stack))


def extract_json(text):
    raw = (text or "").strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.I).strip()
    a = t.find("{")
    cands = [t] + ([t[a:]] if a > 0 else [])
    b = t.rfind("}")
    if a >= 0 and b > a:
        cands.append(t[a:b + 1])
    for c in cands:
        for fix in (lambda x: x, lambda x: re.sub(r",(\s*[}\]])", r"\1", x), _close_json,
                    lambda x: re.sub(r",(\s*[}\]])", r"\1", _close_json(x))):
            try:
                out = json.loads(fix(c), strict=False)      # strict=False allows raw line breaks inside strings
                if isinstance(out, dict):
                    return out
            except ValueError:
                continue
    raise ReplyFormatError("The reply wasn't in the expected format (JSON). Paste the whole reply, or build again.", raw)


def _strs(v):
    out = []
    for x in v or []:
        if isinstance(x, dict):
            x = " - ".join(str(y) for y in x.values() if y)
        x = str(x).strip()
        if x and x.lower().strip(" .") not in ("none", "n/a"):
            out.append(x)
    return out


_HDR = re.compile(r"^[\W_]*(SUMMARY|FLOW READ AS|UNCLEAR|SPEECH|WEIGHING|POSITIONS NOT RUN|POSITIONS RUN|LEFT OUT ON PURPOSE|DROPPED ON PURPOSE|"
                  r"NOT COVERED|NO TIME|NEEDS BLOCKS|NEEDS MORE|PARADIGM NOTES|TIME CHECK)\b[\W_]*?:?[\s_*]*(.*)$", re.I)
_ITEM = re.compile(r"^[\W_]*(?:\d+[.)]\s*)?[\W_]*\[?\s*([BCTbct]\s?\d+|ANALYTIC)\s*\]?[\s:.\-–—)]*(.*)$", re.I)
_MOVES = ("PROVE", "FRAME", "POSITION", "EXTEND", "REBUILD")


def _md(t):
    return re.sub(r"\s+", " ", (t or "").replace("**", "").replace("__", "")).strip(" *_#\t")


def _text_to_data(text):
    """Read the plain-text reply format. Returns a dict shaped like the JSON reply, or None if it isn't that format."""
    sections, cur, found = {}, None, set()
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        m = _HDR.match(line)
        # inside SPEECH/WEIGHING, an item line or TAG:/SAY: line is never a new header
        if m and not (cur in ("SPEECH", "WEIGHING") and (_ITEM.match(line) or re.match(r"^[\W_]*(TAG|SAY)\b", line, re.I))):
            h = m.group(1).upper()
            h = {"DROPPED ON PURPOSE": "LEFT OUT ON PURPOSE", "NEEDS MORE": "NEEDS BLOCKS"}.get(h, h)
            cur = h
            found.add(h)
            sections.setdefault(cur, [])
            if m.group(2).strip():
                sections[cur].append(m.group(2).strip())
        elif cur:
            sections[cur].append(line)
    if not (found & {"SPEECH", "WEIGHING", "SUMMARY"}):
        return None
    speech, last = [], None
    for line in sections.get("SPEECH", []):
        mi = _ITEM.match(line)
        if mi and not re.match(r"^[\W_]*(TAG|SAY)\b", line, re.I):
            ident = re.sub(r"\s", "", mi.group(1)).upper()
            rest = _md(mi.group(2))
            move = next((w for w in _MOVES if re.match(w, rest, re.I)), "")
            ans = re.search(r"answers?\s*:\s*(.*?)(?=\s*[|;]\s*why\s*:|\s+why\s*:|$)", rest, re.I)
            why = re.search(r"why\s*:\s*(.*)$", rest, re.I)
            last = {"id": None if ident == "ANALYTIC" else ident, "type": "ANALYTIC" if ident == "ANALYTIC" else "BLOCK",
                    "move": move or ("FRAME" if ident == "ANALYTIC" else "PROVE"),
                    "answers": ans.group(1).strip(" |") if ans else "", "why": why.group(1).strip() if why else "",
                    "tag": "", "say": ""}
            speech.append(last)
        elif last is not None and last["type"] == "ANALYTIC":
            mt = re.match(r"^[\W_]*TAG[\W_]*:\s*(.*)$", line, re.I)
            ms = re.match(r"^[\W_]*SAY[\W_]*:\s*(.*)$", line, re.I)
            if mt:
                last["tag"], last["_f"] = _md(mt.group(1)), "tag"
            elif ms:
                last["say"], last["_f"] = _md(ms.group(1)), "say"
            elif last.get("_f") == "say":
                last["say"] = (last["say"] + " " + _md(line)).strip()
            elif last.get("_f") == "tag":
                last["tag"] = (last["tag"] + " " + _md(line)).strip()
    for it in speech:
        it.pop("_f", None)
    weighing = sb.parse_weighing("WEIGHING:\n" + "\n".join(sections.get("WEIGHING", [])))

    def lst(h):
        out = []
        for x in sections.get(h, []):
            x = re.sub(r"^[-*\u2022\d.)\s]+", "", _md(x))
            if x and x.lower().strip(" .") not in ("none", "n/a"):
                out.append(x)
        return out
    return {"summary": " ".join(_md(x) for x in sections.get("SUMMARY", [])), "flow": lst("FLOW READ AS"),
            "unclear": lst("UNCLEAR"), "speech": speech,
            "weighing": [{"tag": w["Tag"], "say": w["Say"]} for w in weighing],
            "positions_run": lst("POSITIONS RUN"), "positions_not_run": lst("POSITIONS NOT RUN"),
            "dropped_on_purpose": lst("LEFT OUT ON PURPOSE"), "not_covered": lst("NOT COVERED"),
            "no_time": lst("NO TIME"), "needs_blocks": lst("NEEDS BLOCKS"), "paradigm_notes": lst("PARADIGM NOTES"),
            "time_check": " ".join(_md(x) for x in sections.get("TIME CHECK", [])), "_found": sorted(found)}


def parse_reply(text, pools, wpm, overhead):
    data = None
    try:
        d = extract_json(text)
        if any(k in d for k in ("speech", "weighing", "summary")):
            data = d
    except ReplyFormatError:
        pass
    if data is None:
        data = _text_to_data(text)
    if data is None:
        raise ReplyFormatError("I couldn't find the SPEECH: or WEIGHING: sections in that reply. Make sure you pasted "
                               "the chat's whole reply, or use the 'format fix' message below.", str(text))
    res = {"summary": str(data.get("summary") or "").strip(), "flow": _strs(data.get("flow")),
           "unclear": _strs(data.get("unclear")), "dropped": _strs(data.get("dropped_on_purpose")),
           "not_covered": _strs(data.get("not_covered")), "no_time": _strs(data.get("no_time")),
           "needs_blocks": _strs(data.get("needs_blocks")), "paradigm": _strs(data.get("paradigm_notes")),
           "time_check": str(data.get("time_check") or "").strip(), "items": [], "weighing": [], "warnings": [],
           "found": data.get("_found"), "pos_run_said": _strs(data.get("positions_run")),
           "pos_not_said": _strs(data.get("positions_not_run"))}
    seen = set()
    for it in data.get("speech") or []:
        if not isinstance(it, dict):
            continue
        ident = str(it.get("id") or "").upper().replace("[", "").replace("]", "").replace(" ", "")
        move = str(it.get("move") or "").upper() or "PROVE"
        answers = str(it.get("answers") or "").strip()
        why = str(it.get("why") or "").strip()
        if ident:
            m = re.match(r"^([BCT])(\d+)$", ident)
            pool = pools.get(m.group(1)) if m else None
            n = int(m.group(2)) if m else 0
            if not pool or not (1 <= n <= len(pool.units)):
                res["warnings"].append(f"The AI named {ident or '?'}, which isn't in your files. Skipped it.")
                continue
            if ident in seen:
                res["warnings"].append(f"The AI picked {ident} twice. Kept the first.")
                continue
            seen.add(ident)
            u = pool.units[n - 1]
            sec = answers or u.block or u.hat or "Blocks"
            if m.group(1) == "C" and not sec.lower().startswith("my case"):
                sec = "My case: " + sec
            res["items"].append({"kind": "block", "src": m.group(1), "unit": n - 1, "Item": ident, "Move": move,
                                 "Section": sec[:120], "Tag": u.tag[:150], "Say": "", "Why": why,
                                 "Where": _where(u)})
        else:
            tag, say = str(it.get("tag") or "").strip(), str(it.get("say") or "").strip()
            if not (tag or say):
                continue
            res["items"].append({"kind": "analytic", "src": "", "unit": -1, "Item": "analytic",
                                 "Move": move if move != "PROVE" else "FRAME", "Section": (answers or "Analytic")[:120],
                                 "Tag": tag, "Say": say, "Why": why, "Where": ""})
    for i, r in enumerate(res["items"], 1):
        r["Order"] = i
    for w in data.get("weighing") or []:
        if isinstance(w, dict) and str(w.get("tag") or "").strip():
            res["weighing"].append({"Tag": str(w["tag"]).strip(), "Say": str(w.get("say") or "").strip()})
    return res


def items_seconds(items, pools, wpm, overhead):
    return sum(sb.item_seconds(pools, r, wpm, overhead) for r in items)


# --------------------------------------------------------------------------- Gemini
class AIError(Exception):
    pass


class ServiceBusy(AIError):
    pass


class RateLimited(AIError):
    pass


class BadRequest(AIError):
    def __init__(self, code, detail=""):
        super().__init__(f"The AI service refused the request ({code}). {detail[:200]}")
        self.detail = detail


class ModelNotFound(AIError):
    def __init__(self, detail=""):
        super().__init__("That model isn't available. " + (detail[:160] if detail else ""))
        self.detail = detail


def _http(url, key, body=None, timeout=180):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"x-goog-api-key": key, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = json.loads(e.read().decode("utf-8", "replace")).get("error", {}).get("message", "")
        except Exception:
            pass
        if e.code in (400, 401, 403) and ("key" in detail.lower() or e.code in (401, 403)):
            raise AIError("Google didn't accept that API key. Check you copied the whole key from Google AI Studio.")
        if e.code == 404:
            raise ModelNotFound(detail)
        if e.code == 429:
            raise RateLimited("You've hit the free limit for now. Wait a minute and try again, pick another model, or "
                              "use the paste-into-ChatGPT backup below.")
        if e.code >= 500:
            raise ServiceBusy("Google's service is overloaded right now. Try again in a minute.")
        raise BadRequest(e.code, detail)
    except urllib.error.URLError as e:
        raise AIError("Couldn't reach Google. Check your internet connection. (" + str(getattr(e, "reason", e))[:80] + ")")
    except TimeoutError:
        raise AIError("The AI took too long to answer. Try again, or shorten the prompt in the sidebar.")


def list_models(key):
    data = _http(f"{API}/models?pageSize=200", key, timeout=30)
    names = []
    for m in data.get("models", []):
        if "generateContent" in (m.get("supportedGenerationMethods") or []) and m.get("name", "").startswith("models/gemini"):
            names.append(m["name"].split("/", 1)[1])
    return names


def pick_default(names):
    bad = ("lite", "image", "tts", "live", "audio", "embedding", "robotics", "computer", "vision", "thinking-exp")

    def ver(n):
        m = re.search(r"gemini-(\d+(?:\.\d+)?)", n)
        return float(m.group(1)) if m else 0.0

    good = [n for n in names if "flash" in n and not any(b in n for b in bad)]
    if not good:
        good = [n for n in names if not any(b in n for b in bad)] or names
    good.sort(key=lambda n: (-ver(n), "preview" in n or "exp" in n, len(n)))
    return good[0] if good else "gemini-2.5-flash"


def _gen_config(model, tokens, short_thinking):
    cfg = {"temperature": 0.3, "responseMimeType": "application/json", "maxOutputTokens": tokens}
    if short_thinking:                         # hidden "thinking" counts against the answer budget, so keep it small
        if "gemini-2.5-pro" in model:
            cfg["thinkingConfig"] = {"thinkingBudget": 128}
        elif "gemini-2.5" in model:
            cfg["thinkingConfig"] = {"thinkingBudget": 0}
        elif "gemini-3" in model:
            cfg["thinkingConfig"] = {"thinkingLevel": "low"}
    return cfg


def call_gemini(key, model, prompt, timeout=180):
    tokens, short = 32000, True
    for _ in range(4):
        body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": _gen_config(model, tokens, short)}
        try:
            data = _http(f"{API}/models/{model}:generateContent", key, body, timeout)
        except BadRequest as e:
            if short and "think" in (e.detail or "").lower():
                short = False                      # this model doesn't accept our thinking setting: ask without it
                continue
            raise
        cands = data.get("candidates") or []
        if not cands:
            why = (data.get("promptFeedback") or {}).get("blockReason", "")
            raise AIError("The AI returned nothing" + (f" (blocked: {why})." if why else ". Try again."))
        parts = (cands[0].get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        if cands[0].get("finishReason") == "MAX_TOKENS" or not text.strip():
            if tokens < 60000:
                tokens = 60000                     # ran out of room: ask again with the biggest budget
                continue
            raise AIError("The AI ran out of room before finishing, even with the biggest budget. Pick a faster "
                          "model like gemini-2.5-flash-lite, or lower Max prompt length, and try again.")
        return text
    raise AIError("The AI didn't give a usable answer. Try again or pick another model.")


def fallback_order(names):
    """Models to try, best first: the default pick, other stable Flash models, then previews, then Flash-Lite."""
    bad = ("image", "tts", "live", "audio", "embedding", "robotics", "computer", "vision")
    ok = [n for n in names if not any(b in n for b in bad)]
    first = pick_default(names)
    flash = sorted((n for n in ok if "flash" in n and "lite" not in n and n != first),
                   key=lambda n: ("preview" in n or "exp" in n, n))
    lite = [n for n in ok if "lite" in n and "flash" in n]
    rest = [n for n in ok if n not in flash + lite + [first]]
    return [first] + flash + lite + rest


def call_model(key, model, prompt):
    """Ask the chosen model. If it is missing, over its free limit, or Google is overloaded, wait briefly and/or
    move on to the next model. Says which one answered."""
    import time
    tried, last = [], None
    for m in [model] + [x for x in FALLBACKS if x != model]:
        for attempt in range(2):
            try:
                text = call_gemini(key, m, prompt)
                LAST_MODEL[0] = m
                return text
            except ServiceBusy as e:
                last = e
                if attempt == 0:
                    time.sleep(WAIT[0])            # overloaded: wait a few seconds and try the same model once more
                    continue
                tried.append(m)
            except (ModelNotFound, RateLimited) as e:
                last = e
                tried.append(m)
            break
    if isinstance(last, ServiceBusy):
        raise ServiceBusy("Google's service is overloaded right now (tried " + ", ".join(tried[:4])
                          + "). Wait a minute and click Build again, or use the ChatGPT backup.")
    if isinstance(last, RateLimited):
        raise RateLimited("You've hit the free limit on every model for now (tried " + ", ".join(tried[:4])
                          + "). Wait a few minutes, or use the ChatGPT backup.")
    raise AIError("None of these models worked with your key: " + ", ".join(tried[:6])
                  + (f". Google said: {last.detail[:160]}" if getattr(last, "detail", "") else "")
                  + ". Ask whoever made the key to check it in Google AI Studio, or use the ChatGPT backup.")


# --------------------------------------------------------------------------- build with one retry on time
def time_problem(res, pools, wpm, overhead, main_sec, weigh_sec):
    """Returns a plain sentence describing a time problem, or ''."""
    used = items_seconds(res["items"], pools, wpm, overhead)
    msgs = []
    if main_sec > 0 and used > main_sec + 1:
        msgs.append(f"The speech list adds up to {round(used)} seconds, which is {round(used - main_sec)} seconds OVER the "
                    f"{main_sec} second limit. Remove or shorten items until it fits.")
    elif main_sec > 0 and used < main_sec - 15:
        short = main_sec - used
        msgs.append(f"The speech list adds up to only {round(used)} of {main_sec} seconds, {round(short)} seconds "
                    f"SHORT. It must use the whole time. Add about {round(short * wpm / 60)} words of spoken analysis "
                    "(deeper explanation, impact comparison, answers to likely responses) or another useful block.")
    if weigh_sec > 0:
        w = sb.weigh_seconds(res["weighing"], wpm)
        if w > weigh_sec * 1.1:
            msgs.append(f"The weighing SAY text is {round(w)} seconds, over {weigh_sec}. Shorten it.")
        elif w < weigh_sec * 0.8:
            msgs.append(f"The weighing SAY text is only {round(w)} of {weigh_sec} seconds. Lengthen it to about "
                        f"{round(weigh_sec * wpm / 60)} words total.")
    return " ".join(msgs)


def build_speech(prompt, key, model, pools, wpm, overhead, main_sec, weigh_sec, retry=True):
    """Ask the AI, check its time, and let it fix a time problem once. Returns (result, log lines)."""
    log = []
    text = call_model(key, model, prompt)
    try:
        res = parse_reply(text, pools, wpm, overhead)
    except ReplyFormatError:
        log.append("The first reply wasn't valid JSON, so the AI was asked again.")
        text = call_model(key, model, prompt + "\n\nYOUR PREVIOUS REPLY COULD NOT BE READ AS JSON. Reply again with ONLY "
                          "the single JSON object, valid JSON, no text before or after it.")
        res = parse_reply(text, pools, wpm, overhead)          # a second failure is shown to the person with the raw reply
    problem = time_problem(res, pools, wpm, overhead, main_sec, weigh_sec)
    if problem and retry:
        log.append("First answer had a time problem, asked the AI to fix it: " + problem)
        text2 = call_model(key, model, prompt + "\n\nYOUR PREVIOUS ANSWER:\n" + text + "\n\nPROBLEM WITH IT: "
                           + problem + "\nReturn the complete corrected JSON in the same format.")
        try:
            res2 = parse_reply(text2, pools, wpm, overhead)
            res = res2
        except ValueError:
            log.append("The corrected answer couldn't be read, so the first answer is shown.")
    res["time_problem"] = time_problem(res, pools, wpm, overhead, main_sec, weigh_sec)
    return res, log


def ping(key, model):
    """Tiny test call: confirms the key and model work, and how fast they answer. Returns (seconds, model used)."""
    import time
    t = time.time()
    call_model(key, model, 'Reply with exactly this JSON and nothing else: {"ok": true}')
    return time.time() - t, LAST_MODEL[0] or model


FORMAT_FIX = ("You do NOT need the block text: a program inserts my exact blocks by ID, so choose only from the IDs "
              "(B, C, T numbers) and positions listed in my first message, and never ask me to upload anything. "
              "Your last reply wasn't in the format I need. Please send it again as PLAIN TEXT with these headers on "
              "their own lines: SUMMARY, FLOW READ AS, UNCLEAR, SPEECH, WEIGHING, LEFT OUT ON PURPOSE, NOT COVERED, NO TIME, "
              "NEEDS BLOCKS, PARADIGM NOTES, TIME CHECK. Under SPEECH put one line per item, like:\n"
              "[B12] PROVE | answers: the argument | why: reason\n"
              "[ANALYTIC] FRAME | answers: what it answers | why: reason\n"
              "TAG: short tag\nSAY: what I say out loud\n"
              "No JSON, no tables, no code blocks. Keep the same speech you already chose.")


def followup_prompt(rows, pools, wpm, overhead, main_sec, weigh_sec, weigh_now, issues=()):
    """A short message to paste into the SAME chat when the speech is over or under time. rows = included items."""
    lines, used = [], 0.0
    for r in sorted(rows, key=lambda r: r["Order"]):
        sec = sb.item_seconds(pools, r, wpm, overhead)
        used += sec
        lines.append(f"{r.get('Item', '?') if r['kind'] == 'block' else '[ANALYTIC]'} {str(r['Tag'])[:70]} (~{round(sec)}s)")
    lines = [("[" + l.split(" ", 1)[0] + "] " + l.split(" ", 1)[1]) if not l.startswith("[") else l for l in lines]
    p = [f"The speech list you gave me adds up to {round(used)} seconds, but I have {main_sec} seconds (it must be "
         f"between {main_sec - 15} and {main_sec}). "]
    if main_sec - 15 <= used <= main_sec:
        p = [f"The speech list you gave me adds up to {round(used)} seconds, which fits my {main_sec} seconds. "]
    elif used > main_sec:
        p.append(f"It is {round(used - main_sec)} seconds OVER. Cut the least important items or shorten analytics.")
    else:
        p.append(f"It is {round(main_sec - used)} seconds SHORT and the whole time must be used. Add about "
                 f"{round((main_sec - used) * wpm / 60)} words of real spoken analysis (deeper explanation of why my "
                 "arguments win, impact comparison, answers to likely responses) or another useful block. No filler "
                 "and no invented evidence.")
    if weigh_sec:
        p.append(f" The weighing SAY text should be about {round(weigh_sec * wpm / 60)} words in total "
                 f"(it is about {round(weigh_now * wpm / 60)} now).")
    if issues:
        p.append("\nAlso fix this: " + " ".join(issues))
    p.append("\n\nCurrent list:\n" + "\n".join(lines) + "\n\nReply again with the COMPLETE corrected answer in "
             "the same plain-text format (SUMMARY, FLOW READ AS, SPEECH, WEIGHING, and the lists).")
    return "".join(p)


def balance_issues(items, pools, speech, level, main_sec, wpm, overhead):
    """Plain sentences about a speech that has the wrong mix (too many blocks, too little analysis, no positions)."""
    if main_sec <= 0 or not items:
        return []
    sec = lambda rs: sum(sb.item_seconds(pools, r, wpm, overhead) for r in rs)
    blocks = [r for r in items if r["kind"] == "block" and r["src"] in ("B", "T")]
    own = [r for r in items if r["kind"] == "block" and r["src"] == "C"]
    an = [r for r in items if r["kind"] == "analytic"]
    mx, share = balance_limits(level, main_sec)
    out = []
    if speech.startswith("1NC") and pools.get("C") and pools["C"].units:
        groups = position_groups(pools["C"])
        ran = {_where(pools["C"].units[int(r["unit"])]) for r in own}
        if len(groups) >= 2 and len(ran) < 2:
            out.append(f"You ran {len(ran)} of my positions. The NC must run AT LEAST TWO different positions from the "
                       "POSITIONS list, with their items first.")
        elif len(groups) < 2 and len(own) < 2:
            out.append("The NC must run at least two of my own arguments from (C), with them first.")
    if len(blocks) > mx:
        out.append(f"You picked {len(blocks)} carded blocks. Use at most {mx}, and at most one per argument.")
    rest = sec(blocks) + sec(an)
    if rest > 0 and sec(an) / rest < share:
        out.append(f"Only {round(100 * sec(an) / rest)}% of the answering time is spoken analytics. It should be at "
                   f"least {round(share * 100)}%: replace some blocks with 40-120 word analytics.")
    return out
