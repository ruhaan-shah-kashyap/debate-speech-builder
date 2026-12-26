"""app.py - run with:  streamlit run app.py"""
import hashlib
import os
import time

import pandas as pd
import streamlit as st

import speech_builder as sb

st.set_page_config(page_title="LD Speech Builder", layout="wide")
if getattr(sb, "VERSION", 0) < 12:
    st.error("speech_builder.py in your ld_tool folder is out of date. Replace ALL the files in the folder "
             "(app.py, speech_builder.py, ai_mode.py, requirements.txt) with the newest ones, then restart the tool.")
    st.stop()
try:
    import ai_mode as ai
except ImportError:
    st.error("ai_mode.py is missing from your ld_tool folder. Put it in the same folder as app.py, then restart.")
    st.stop()
if getattr(ai, "VERSION", 0) < 12:
    st.error("ai_mode.py in your ld_tool folder is out of date. Replace ALL the files in the folder, then restart.")
    st.stop()

st.title("LD Speech Doc Builder")

WARNING = "IMPORTANT: I AM AGAINST GENERATIVE AI IN DEBATE. DO NOT USE THIS TOOL TO GENERATE OR ASSEMBLE SPEECHES DURING COMPETITIVE ROUNDS!!!"
def anti_ai_warning():
    st.markdown(
        "<div style=\"border:4px solid #b00020;background:#fff0f1;color:#8b0018;"
        "padding:14px 18px;border-radius:8px;margin:10px 0;font-weight:900;"
        "font-size:1.15rem;text-align:center;\">"
        + WARNING + "</div>",
        unsafe_allow_html=True,
    )

anti_ai_warning()
st.markdown("**MY POSITION: GENERATIVE AI UNDERMINES THE INDEPENDENT RESEARCH, CRITICAL THINKING, LISTENING, AND REAL-TIME REASONING THAT DEBATE IS SUPPOSED TO DEVELOP. THIS IS AN EXPERIMENTAL MOCK-ROUND TOOL — NOT AN ENDORSEMENT OF AI IN COMPETITIVE DEBATE!!!**")
KEYFILE = os.path.expanduser("~/.ld_tool_key")


def saved_key():
    if os.environ.get("GEMINI_API_KEY"):
        return os.environ["GEMINI_API_KEY"].strip()
    try:
        return open(KEYFILE).read().strip()
    except OSError:
        return ""


# ----------------------------------------------------------------- sidebar
with st.sidebar:
    st.error("IMPORTANT: I OPPOSE GENERATIVE AI IN DEBATE. MOCK-ROUND EXPERIMENT ONLY. DO NOT USE IN COMPETITIVE ROUNDS!!!")
    st.header("Setup")
    up = st.file_uploader("My blocks (.docx)", type="docx", key="up_blocks")
    own_files = st.file_uploader("My case: NC / 1AC (.docx; .pdf/.txt count as context only)",
                                 type=["docx", "pdf", "txt", "md"], accept_multiple_files=True, key="up_own")
    th_up = st.file_uploader("My theory file (.docx)", type="docx", key="up_theory")
    side = st.radio("Side", ["Aff", "Neg"], horizontal=True)
    speech = st.selectbox("Speech", list(sb.SPEECH_PLANS))
    level = st.radio("Judge", ["Lay", "Circuit"], horizontal=True,
                     help="Lay: plain English, fewer arguments, more explaining. Circuit: line by line, more cards.")
    plan = sb.SPEECH_PLANS[speech]
    limit = st.number_input("Time for blocks + analytics (seconds)", 0, 900, plan["blocks"], step=15,
                            key=f"blk_{speech}")
    weigh_sec = st.number_input("Weighing time (seconds)", 0, 600, plan["weigh"], step=15, key=f"wgh_{speech}")
    n_weigh = st.number_input("Weighing items (voting issues)", 1, 6, plan["n"] or 3,
                              key=f"n_{speech}") if weigh_sec else 0
    total_len = limit + weigh_sec
    st.caption(f"Whole speech: {sb.fmt_time(total_len)}")
    wpm = st.slider("Your speed (words/min)", 100, 450, 170 if level == "Lay" else 250, step=5,
                    key=f"wpm_{level}")
    overhead = st.number_input("Seconds per block for transitions", 0, 10, 2)
    max_chars = st.number_input("Max prompt length for Gemini (characters)", 5000, 400000, 120000, step=5000,
                                help="Only for the Gemini key route. The paste-into-chat route has its own length setting.")
    mode = st.selectbox("What counts as read?", ["highlight", "underline", "all"],
                        help="highlight: only highlighted text (falls back to underlined, then whole card).")
    st.divider()
    st.subheader("AI connection (free)")
    if "key_in" not in st.session_state:
        st.session_state["key_in"] = saved_key()
    api_key = st.text_input("Gemini API key", type="password", key="key_in",
                            help="Free from Google AI Studio (aistudio.google.com). It stays on this Mac.")
    remember = st.checkbox("Remember the key on this Mac", value=bool(saved_key()))
    if api_key and remember and api_key != saved_key():
        try:
            with open(KEYFILE, "w") as f:
                f.write(api_key)
            os.chmod(KEYFILE, 0o600)
        except OSError:
            st.caption("Couldn't save the key; you'll paste it next time.")
    elif not remember and os.path.exists(KEYFILE):
        try:
            os.remove(KEYFILE)
        except OSError:
            pass

    @st.cache_data(show_spinner=False, ttl=900)
    def _models(k):
        return ai.list_models(k)

    model = "gemini-2.5-flash"
    if api_key:
        try:
            names = _models(api_key)
            if names:
                model = st.selectbox("Model", names, index=names.index(ai.pick_default(names)))
                ai.FALLBACKS[:] = ai.fallback_order(names)
        except ai.AIError as e:
            st.caption(f"Couldn't load models: {e}")
            model = st.text_input("Model name", model)
        except Exception:
            model = st.text_input("Model name", model)

    if api_key and st.button("Test my key"):
        try:
            with st.spinner("Testing..."):
                secs_, used_ = ai.ping(api_key, model)
            st.success(f"Works. {used_} answered in {secs_:.1f} seconds.")
        except ai.AIError as e:
            st.error(str(e))
    st.caption("LD Speech Builder - final build 19")

# ----------------------------------------------------------------- read the uploads
pools = {"B": None, "C": None, "T": None}
own_context_parts = []


@st.cache_resource(show_spinner=False)
def _bf(data, m, lvl):
    return sb.BlockFile(data, m, lvl)


@st.cache_data(show_spinner=False)
def _read(name, data):
    return sb.extract_text(name, data)


def open_docx(data, label, lvl_key=None, allow_level=False):
    lvl = 4
    if allow_level:
        auto = sb.detect_unit_level(data)
        choice = st.selectbox(f"In {label}, one argument is a:", ["Auto-detect", "Tag (H4)", "Block (H3)", "Hat (H2)"],
                              key=lvl_key)
        lvl = {"Tag (H4)": 4, "Block (H3)": 3, "Hat (H2)": 2}.get(choice, auto or 4)
        if choice == "Auto-detect" and auto is None:
            st.warning(f"{label} has no repeated headings, so the whole file can't be split into arguments. Use "
                       "Word's Heading styles (Heading 2/3/4) on each argument, or pick the level above.")
    b = _bf(data, mode, lvl)
    b.set_mode(mode)
    return b


st.subheader("Your files")
cols = st.columns(3)
if up:
    pools["B"] = open_docx(up.getvalue(), "your blocks")
    cols[0].success(f"Blocks: {len(pools['B'].units)} found, {len(pools['B'].strat_lines)} strategy rules")
else:
    cols[0].info("Blocks: upload in the sidebar")
docx_own = [f for f in own_files or [] if f.name.lower().endswith(".docx")]
for f in own_files or []:
    if f is not (docx_own[0] if docx_own else None):
        try:
            t, info = _read(f.name, f.getvalue())
            own_context_parts.append(t)
            cols[1].caption(f"Read {f.name} as context ({info['words']:,} words)")
        except ValueError as e:
            st.error(f"{f.name}: {e}")
        except Exception as e:
            st.error(f"{f.name}: couldn't open it ({type(e).__name__}). Try re-saving it as .docx or .txt.")
if docx_own:
    with cols[1]:
        try:
            pools["C"] = open_docx(docx_own[0].getvalue(), "your case", lvl_key="own_lvl", allow_level=True)
            st.success(f"My case: {len(pools['C'].units)} arguments found in {docx_own[0].name}")
        except Exception as e:
            st.error(f"Couldn't open {docx_own[0].name} ({type(e).__name__}). Try re-saving it as .docx.")
elif not own_context_parts:
    cols[1].info("My case: upload in the sidebar (any speech)")
if th_up:
    try:
        pools["T"] = open_docx(th_up.getvalue(), "your theory file")
        cols[2].success(f"Theory: {len(pools['T'].units)} found")
    except Exception as e:
        cols[2].error(f"Couldn't open the theory file ({type(e).__name__}).")
else:
    cols[2].info("Theory: optional, upload in the sidebar")
if pools["C"] is not None and not pools["C"].units:
    st.warning("No arguments were found in your case file, so it can't be picked from. Check its headings.")
own_context = "\n\n".join(own_context_parts)
strat_lines = pools["B"].strat_lines if pools["B"] else []

if (side == "Aff" and speech.startswith("1NC")) or (side == "Neg" and speech in ("1AR", "2AR")):
    st.warning(f"The {speech} isn't normally given by the {side}. Check the Side and Speech in the sidebar.")

# ----------------------------------------------------------------- the round
st.subheader("1. The round")
opp = st.text_input("Opponent / round", placeholder="e.g. Jane Doe, Rd 3")
paradigm = st.text_area("Judge paradigm (paste it; the AI adapts to it)", key="paradigm", height=110,
                        placeholder="Paste the judge's paradigm from Tabroom here. Leave blank if you don't have one.")
st.markdown("**Their case** (the other side's case): attach it, paste it, or both.")
their_files = st.file_uploader("Attach their case (.docx, .pdf, .txt)", type=["docx", "pdf", "txt", "md"],
                               accept_multiple_files=True, key="their_files")
their_paste = st.text_area("Or paste their case", key="their_paste", height=100)


def read_files(files):
    texts, infos, errs = [], [], []
    for f in files or []:
        try:
            t, info = _read(f.name, f.getvalue())
            texts.append(t)
            infos.append((f.name, info, t))
        except ValueError as e:
            errs.append(f"{f.name}: {e}")
        except Exception as e:
            errs.append(f"{f.name}: couldn't open it ({type(e).__name__}). Try re-saving it as .docx or .txt.")
    return "\n\n".join(texts), infos, errs


their_att, their_infos, their_errs = read_files(their_files)
for e in their_errs:
    st.error(e)
for name, info, t in their_infos:
    extra = f", {info['pages']} pages" if info.get("pages") else ""
    st.success(f"Opened their case: {name} - {info['words']:,} words{extra}.")
    for w in info["warnings"]:
        st.warning(f"{name}: {w}")
    with st.expander(f"Start of {name}"):
        st.text(t[:700] + (" ..." if len(t) > 700 else ""))
st.markdown("**Your flow** (messy is fine: typos, abbreviations, half sentences). The AI decodes it.")
st.text_area("Your flow", key="flow_text", height=170, label_visibility="collapsed",
             placeholder="Costs DA - dropped\nmilitirization contested\nozne ext\nost cp")
_flow_raw = st.session_state.get("flow_text", "")
_flow_is_case = sb.is_case(_flow_raw)           # a long paste in the flow box is their case
their_text = "\n\n".join(x for x in (their_att, their_paste.strip(), _flow_raw if _flow_is_case else "") if x).strip()
flow_text = "" if _flow_is_case else _flow_raw.strip()

# ----------------------------------------------------------------- build
prompt, prompt_notes, _listed = ai.build_prompt(side, speech, limit, weigh_sec, n_weigh, wpm, overhead, level,
                                                paradigm, their_text, flow_text, pools, own_context, strat_lines,
                                                max_chars)


def load_result(res):
    st.session_state["ai_res"] = res
    cols_ = ["Include", "Order", "Move", "Item", "Section", "Tag", "Say", "Why", "Where", "kind", "src", "unit"]
    rows = [dict(r, Include=True) for r in res["items"]]
    st.session_state["items_df"] = pd.DataFrame(rows, columns=cols_) if rows else pd.DataFrame(columns=cols_)
    st.session_state["iver"] = st.session_state.get("iver", 0) + 1
    st.session_state["weigh_df"] = pd.DataFrame(res["weighing"], columns=["Tag", "Say"])
    st.session_state["wver"] = st.session_state.get("wver", 0) + 1


anti_ai_warning()
st.subheader("2. Get the speech from an AI")
have_input = bool(their_text or flow_text)
if speech.startswith("1NC") and not (pools["C"] and pools["C"].units):
    st.warning("No case file with arguments is loaded, so the AI can't pick which of your arguments to run in the NC. "
               "Upload your case as a Word file in the sidebar (My case), with each position under its own heading.")
if not have_input:
    st.caption("Attach or paste their case, or type your flow, above first.")
tab_chat, tab_key = st.tabs(["Paste into Claude or ChatGPT (no key)", "Build with a Gemini key"])

with tab_chat:
    chat_chars = st.slider("Prompt length for the chat (characters)", 5000, 150000, 70000, step=5000,
                           help="If the chat says the message is too long, lower this or attach the .txt file instead.")
    chat_prompt, chat_notes, _l = ai.build_prompt(side, speech, limit, weigh_sec, n_weigh, wpm, overhead, level,
                                                  paradigm, their_text, flow_text, pools, own_context, strat_lines,
                                                  chat_chars, fmt="text")
    st.markdown("**Step 1.** Copy this message (click the copy icon in the box), or download it as a file.")
    st.caption(f"{len(chat_prompt):,} characters.")
    for n_ in chat_notes:
        (st.warning if n_.startswith("Only the") else st.caption)(
            ("Some of your blocks were left out of the message, so the chat can't pick them. " if n_.startswith("Only the") else "Shortened: ") + n_)
    st.download_button("Download as a .txt file (attach it to the chat instead of pasting)", chat_prompt,
                       file_name="speech_prompt.txt", mime="text/plain")
    with st.expander("Show the message to copy", expanded=True):
        st.code(chat_prompt, language=None)
    st.markdown("**Step 2.** Open a NEW chat at claude.ai or chatgpt.com, paste it (or attach the file) and send. "
                "Copy the chat's whole reply.")
    pasted = st.text_area("**Step 3.** Paste the chat's whole reply here", key="pasted_reply", height=150)
    if st.button("Read the reply", type="primary", key="apply_pasted"):
        try:
            res = ai.parse_reply(pasted, pools, wpm, overhead)
            res["time_problem"] = ai.time_problem(res, pools, wpm, overhead, limit, weigh_sec)
            load_result(res)
            n_b = sum(1 for r in res["items"] if r["kind"] == "block")
            msgs = [f"Read it: {n_b} blocks, {len(res['items']) - n_b} analytics, {len(res['weighing'])} weighing items."]
            if limit > 0 and not res["items"]:
                msgs.append("WARNING: no SPEECH items were found. Ask the chat to resend it with the SPEECH: section.")
            if weigh_sec > 0 and not res["weighing"]:
                msgs.append("WARNING: no WEIGHING items were found. Ask the chat to add the WEIGHING: section.")
            st.session_state["ai_log"] = msgs
            st.session_state["ai_err"] = ""
            st.session_state["chat_fail"] = ""
        except ValueError as e:
            st.session_state["chat_fail"] = str(e)
            st.session_state["chat_raw"] = getattr(e, "raw", "")
    if st.session_state.get("chat_fail"):
        st.error(st.session_state["chat_fail"])
        st.markdown("**Fix:** paste this into the SAME chat, then copy its new reply into the box above.")
        st.code(ai.FORMAT_FIX, language=None)
        if st.session_state.get("chat_raw"):
            with st.expander("What you pasted"):
                st.text(st.session_state["chat_raw"][:3000])
    elif st.session_state.get("ai_log") and "ai_res" in st.session_state:
        for line in st.session_state["ai_log"][:3]:
            (st.warning if line.startswith("WARNING") else st.success)(line)

with tab_key:
    if not api_key:
        st.info("Paste your free Gemini API key in the sidebar (Google AI Studio, made by a parent or guardian if you "
                "are under 18).")
    st.error("STOP AND THINK: I AM AGAINST GENERATIVE AI IN DEBATE. THIS AI CAN INTERPRET YOUR FLOW, SELECT ARGUMENTS, AND HELP ASSEMBLE A SPEECH. USE ONLY FOR MOCK-ROUND EXPERIMENTATION — NEVER AS A SUBSTITUTE FOR YOUR OWN WORK IN A COMPETITIVE ROUND!!!")
    go = st.button("Build my speech", type="primary", disabled=not (have_input and api_key))
    if go:
        try:
            t0 = time.time()
            with st.spinner("The AI is reading the round and choosing between blocks and analytics. This can take a minute..."):
                res, log = ai.build_speech(prompt, api_key, model, pools, wpm, overhead, limit, weigh_sec)
            log = [f"Built in {time.time() - t0:.0f} seconds."] + log
            load_result(res)
            if ai.LAST_MODEL[0] and ai.LAST_MODEL[0] != model:
                log = [f"{model} wasn't available, so the speech was built with {ai.LAST_MODEL[0]}."] + log
            st.session_state["ai_log"] = log
            st.session_state["ai_err"] = ""
        except ai.AIError as e:
            st.session_state["ai_err"], st.session_state["ai_raw"] = str(e), ""
        except ValueError as e:
            st.session_state["ai_err"], st.session_state["ai_raw"] = str(e), getattr(e, "raw", "")
    if st.session_state.get("ai_err"):
        st.error(st.session_state["ai_err"] + "  You can use the paste-into-chat tab instead.")
        if st.session_state.get("ai_raw"):
            with st.expander("What the AI actually sent (send this to Claude if it keeps happening)"):
                st.text(st.session_state["ai_raw"][:4000])

# ----------------------------------------------------------------- the result
res = st.session_state.get("ai_res")
inc_items, main_total = [], 0.0
if res:
    anti_ai_warning()
    st.subheader("3. What the AI chose")
    if res["summary"]:
        st.info(res["summary"])
    for line in st.session_state.get("ai_log", []):
        if not line.startswith(("Read it", "WARNING")):
            st.caption(line)
    for w in res["warnings"]:
        st.warning(w)
    if pools["C"] and pools["C"].units and "items_df" in st.session_state:
        groups = ai.position_groups(pools["C"])
        shown = st.session_state["items_df"]
        run = {w for w, sr, inc_ in zip(shown["Where"], shown["src"], shown["Include"]) if sr == "C" and inc_}
        said = {x.lower(): x for x in res.get("pos_not_said", [])}
        st.markdown("##### Your own arguments")
        if run:
            st.success(f"**Running {len(run & set(groups))} of {len(groups)} positions:** "
                       + "; ".join(p for p in groups if p in run))
        elif speech.startswith("1NC") and limit > 0:
            st.error("The AI didn't run any of your positions, but the NC should run at least one. Check them in "
                     "'Add other items' below, or build again.")
        else:
            st.info("No arguments from your own case are in this speech.")
        notrun = [p for p in groups if p not in run]
        if notrun:
            why = res.get("pos_not_said") or []
            st.info("**Not running:** " + "; ".join(notrun) + (("  \n(The AI said: " + " | ".join(why) + ")") if why else ""))
    if res["flow"]:
        with st.expander("How the AI read the round"):
            st.write(res["flow"])
            if res["unclear"]:
                st.warning("Couldn't decode: " + "; ".join(res["unclear"]))

    df = st.session_state["items_df"]
    ekey = f"items_{st.session_state['iver']}"
    if len(df) == 0 and limit > 0:
        st.warning("The AI didn't put anything in the speech. See the lists below for why.")
    if len(df):
        edited = st.data_editor(
            df, key=ekey, hide_index=True,
            disabled=["Move", "Item", "Where", "Why", "kind", "src", "unit"],
            column_order=["Include", "Order", "Move", "Item", "Section", "Tag", "Say", "Why"],
            column_config={"Include": st.column_config.CheckboxColumn(width="small"),
                           "Order": st.column_config.NumberColumn(width="small", help="Lower numbers go first"),
                           "Move": st.column_config.TextColumn(width="small",
                                                               help="PROVE = carded block, FRAME = short analytic"),
                           "Item": st.column_config.TextColumn(width="small", help="B=blocks, C=my case, T=theory"),
                           "Section": st.column_config.TextColumn(help="Rows with the same Section are grouped"),
                           "Tag": st.column_config.TextColumn(help="Editing a Tag only changes analytics"),
                           "Say": st.column_config.TextColumn(width="large", help="Analytics: edit what you'll say")})
        chosen = edited[edited["Include"].astype(bool)].copy()
        for c in ("Tag", "Say", "Section"):
            chosen[c] = chosen[c].fillna("").astype(str)
        inc_items = chosen.to_dict("records")
        for r in inc_items:
            r["Order"], r["unit"] = float(r["Order"]), int(r["unit"])
        main_total = sum(sb.item_seconds(pools, r, wpm, overhead) for r in inc_items)
        diff = main_total - limit
        m1, m2, m3 = st.columns(3)
        m1.metric("Blocks + analytics read time", sb.fmt_time(main_total))
        m2.metric("Time for them", sb.fmt_time(limit))
        m3.metric("Over / under", ("+" if diff > 0 else "-") + sb.fmt_time(abs(diff)),
                  delta="over time" if diff > 0 else "fits", delta_color="inverse" if diff > 0 else "normal")
        if limit > 0:
            st.progress(min(main_total / max(limit, 1), 1.0))
        if diff > 5:
            st.error(f"Over time by {sb.fmt_time(diff)}. Uncheck something before you read this; the tool never trims "
                     "your speech for you.")
        elif -diff > 15 and limit > 0:
            st.error(f"UNDER TIME by {sb.fmt_time(-diff)}. The speech has to use the whole time. Use the message below "
                     "to make the chat add real analysis, or add items yourself.")
        n_an = sum(1 for r in inc_items if r["kind"] == "analytic")
        st.caption(f"{len(inc_items) - n_an} carded blocks and {n_an} spoken analytics. Analytics are AI-written: "
                   "read them over and cut anything you wouldn't say.")
        issues = ai.balance_issues(inc_items, pools, speech, level, limit, wpm, overhead)
        t_own = sum(sb.item_seconds(pools, r, wpm, overhead) for r in inc_items if r["kind"] == "block" and r["src"] == "C")
        t_blk = sum(sb.item_seconds(pools, r, wpm, overhead) for r in inc_items if r["kind"] == "block" and r["src"] != "C")
        t_an = sum(sb.item_seconds(pools, r, wpm, overhead) for r in inc_items if r["kind"] == "analytic")
        st.caption(f"Mix: my positions {sb.fmt_time(t_own)}  |  carded blocks {sb.fmt_time(t_blk)}  |  "
                   f"spoken analytics {sb.fmt_time(t_an)}")
        for iss in issues:
            st.warning("Balance: " + iss)
        if limit > 0 and (diff > 5 or -diff > 15 or issues):
            with st.expander("Something's off? Copy this message into the SAME chat and it will fix it", expanded=bool(issues) or -diff > 15 or diff > 5):
                st.code(ai.followup_prompt(inc_items, pools, wpm, overhead, limit, weigh_sec,
                                           sb.weigh_seconds(res["weighing"], wpm), issues), language=None)
                st.caption("Then paste the chat's new reply into step 3 and click 'Read the reply'.")

    with st.expander("Add other items from your files"):
        opts = {}
        for letter, label in (("B", "block"), ("C", "my case"), ("T", "theory")):
            for i, u in enumerate((pools[letter].units if pools[letter] else []), 1):
                opts[f"{letter}{i}"] = f"{letter}{i}  {label}: {u.path or u.pocket} > {u.tag[:70]}"
        extra = st.multiselect("Items", list(opts), format_func=opts.get, key="extra_items")

        def add_extra():
            d = st.session_state["items_df"].copy()
            top = int(d["Order"].max()) if len(d) else 0
            have = set(d["Item"])
            new = []
            for k in st.session_state.get("extra_items", []):
                if k in have:
                    continue
                u = pools[k[0]].units[int(k[1:]) - 1]
                top += 1
                new.append({"Include": True, "Order": top, "Move": "ADDED", "Item": k, "Section": "Added manually",
                            "Tag": u.tag[:150], "Say": "", "Why": "", "Where": u.path, "kind": "block",
                            "src": k[0], "unit": int(k[1:]) - 1})
            if new:
                st.session_state["items_df"] = pd.concat([d, pd.DataFrame(new)], ignore_index=True)
                st.session_state["iver"] += 1
        st.button("Add selected", on_click=add_extra)

    st.markdown("##### Honesty check")
    if res.get("time_problem"):
        st.warning("Time: " + res["time_problem"])
    for lab, key, fn in (("You have no block for", "not_covered", st.error),
                         ("Not enough time to answer", "no_time", st.warning),
                         ("Left out on purpose (strategy)", "dropped", st.info),
                         ("Build or find before your next round", "needs_blocks", st.warning)):
        if res[key]:
            fn(f"**{lab}:** " + "; ".join(res[key]))
    if not (res["not_covered"] or res["no_time"] or res["needs_blocks"]):
        st.success("The AI says every argument has an answer and there's time for all of it.")
    loose = [r for r in res["items"] if r["Why"].upper().startswith("LOOSE FIT")]
    if loose:
        st.warning("**Loose fits (only a weak match):** " + "; ".join(f"{r['Item']} {r['Tag'][:50]}" for r in loose))
    if res["paradigm"]:
        st.markdown("**How the judge paradigm changed things:**")
        st.write(res["paradigm"])
    with st.expander("Why each item was picked"):
        for r in res["items"]:
            st.markdown(f"- **{r['Item']}** ({r['Move']}) {r['Tag'][:80]} — {r['Why']}")
    if res["time_check"]:
        st.caption("The AI's own time check: " + res["time_check"])

# ----------------------------------------------------------------- weighing
weighing, weigh_time, show_say = [], 0.0, True
if weigh_sec > 0:
    st.subheader("4. Weighing")
    if "weigh_df" not in st.session_state:
        st.session_state["weigh_df"] = pd.DataFrame(columns=["Tag", "Say"])
    wedit = st.data_editor(st.session_state["weigh_df"], key=f"weigh_{st.session_state.get('wver', 0)}",
                           num_rows="dynamic", hide_index=True,
                           column_config={"Tag": st.column_config.TextColumn(width="medium"),
                                          "Say": st.column_config.TextColumn(width="large")})
    weighing = [{"Tag": str(r["Tag"] or ""), "Say": str(r["Say"] or "")} for _, r in wedit.iterrows()
                if str(r["Tag"] or "").strip()]
    weigh_time = sb.weigh_seconds(weighing, wpm)
    wd = weigh_time - weigh_sec
    w1, w2, w3 = st.columns(3)
    w1.metric("Weighing spoken time", sb.fmt_time(weigh_time))
    w2.metric("Weighing time", sb.fmt_time(weigh_sec))
    w3.metric("Over / under", ("+" if wd > 0 else "-") + sb.fmt_time(abs(wd)),
              delta="over time" if wd > 0 else "fits", delta_color="inverse" if wd > 0 else "normal")
    if weighing and wd > 15:
        st.error(f"Your weighing runs {sb.fmt_time(wd)} over. Shorten the Say text.")
    elif weighing and wd < -15:
        st.warning(f"Your weighing only fills {sb.fmt_time(weigh_time)} of {sb.fmt_time(weigh_sec)}.")
    show_say = st.checkbox("Put the spoken text under each weighing tag in the doc", value=True)

# ----------------------------------------------------------------- export
anti_ai_warning()
st.subheader("Export")
st.error("FINAL REMINDER: I OPPOSE GENERATIVE AI IN COMPETITIVE DEBATE. DO NOT READ AI-GENERATED SPEECHES IN TOURNAMENT ROUNDS. DO YOUR OWN RESEARCH, FLOWING, ANALYSIS, AND WRITING!!!")
whole = main_total + weigh_time
d = whole - total_len
st.caption(f"Whole speech: {sb.fmt_time(whole)} of {sb.fmt_time(total_len)} "
           f"({sb.fmt_time(abs(d))} {'OVER' if d > 0 else 'under'})")
if inc_items or weighing:
    title = f"{speech} - {side}" + (f" - {opp}" if opp else "")
    doc = sb.export_items(pools, inc_items, title, f"{side} {speech} ({level})", total_len, wpm, overhead,
                          weighing=weighing, show_say=show_say)
    st.download_button("Download speech doc (.docx)", doc, file_name=f"{speech.split()[0]}_{side}_speech.docx",
                       mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document", type="primary")
else:
    st.caption("Build the speech first, then export.")
