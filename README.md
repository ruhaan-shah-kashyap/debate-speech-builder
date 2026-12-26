# IMPORTANT: I AM AGAINST GENERATIVE AI IN DEBATE!

> **DO NOT USE THIS TOOL TO GENERATE OR ASSEMBLE SPEECHES DURING COMPETITIVE ROUNDS!**
>
> **I STRONGLY OPPOSE GENERATIVE AI IN COMPETITIVE DEBATE. DEBATE SHOULD DEVELOP YOUR OWN RESEARCH, CRITICAL THINKING, LISTENING, ARGUMENTATION, COMMUNICATION, AND REAL-TIME REASONING — NOT YOUR ABILITY TO PROMPT A MODEL!!!**

This project began as an experiment to make my **mock-round** workflow faster and easier to organize. Building it does **not** mean I support generative AI in debate. I believe debate should be AI-proof: the important thinking and decisions should come from the debater.

## A NOTE ON AI AND LEARNING TO CODE

AI should not be a shortcut around learning to code. It can help explain something unfamiliar, troubleshoot an error, or give you a starting point for a project. But you still need to understand the code, make your own decisions, and test what you build. The goal should be to get better at building things yourself, not just to get an app working.

## WHAT THIS TOOL ACTUALLY DOES — READ THIS BEFORE USING IT

This is an **AI-assisted speech-assembly tool**, not just a block searcher. Depending on the route selected, a generative AI model can interpret a debate flow, select arguments or blocks, propose spoken analytics, adapt choices to a judge paradigm, and organize a speech document. The Gemini route sends the uploaded/pasted round materials used in the prompt to Google's configured AI service. The external-chat route requires you to copy the generated prompt into another AI service yourself. **DO NOT UPLOAD PRIVATE, CONFIDENTIAL, OR PERSONALLY IDENTIFYING MATERIAL.**

## MY POSITION

I do not want debate to become a contest over who has the best AI tool or prompt. If AI reads the round, chooses arguments, generates analytics, and assembles the speech, it can replace the exact work debate is supposed to teach. That is the opposite of debate's purpose.

**PLEASE DO NOT USE THIS TO GENERATE OR ASSEMBLE A SPEECH DURING A COMPETITIVE ROUND.** Do your own research. Read your own evidence. Flow the round yourself. Make your own strategic decisions. Answer arguments yourself. Write your own speeches. **THE POINT IS TO BUILD THOSE SKILLS YOURSELF!!!**

## TOURNAMENT RULES

This project is not represented as legal for tournaments, and I do not claim that it complies with NSDA, Tabroom, school, league, or tournament rules. Rules vary by event. Check the rules that apply to your competition before using any part of this project. **A disclaimer does not make prohibited use permitted.** My stated intention is mock-round experimentation, not competitive-round use.

---

# Setup

## Requirements

- Python 3.10 or newer (tested in the author's local environment)
- macOS instructions below; other operating systems may require adapting the launcher

## Install

Keep `app.py`, `speech_builder.py`, `ai_mode.py`, and `requirements.txt` in the same folder.

```bash
python3 -m pip install -r requirements.txt
python3 -m streamlit run app.py
```

## Gemini setup (optional)

1. Obtain an API key from Google AI Studio.
2. Paste it into the app's AI connection sidebar.
3. The Gemini route sends prompt materials to Google's service. Review Google's current terms and privacy information before using it.

## Files you can provide

- Your blocks (`.docx`)
- Your case / NC / 1AC (`.docx`; `.pdf`, `.txt`, and `.md` are context only)
- Your theory file (`.docx`)
- Opponent's case, flow, and judge paradigm

## Important limitations

- AI-generated analytics are not your own original analysis. Review them critically; never assume they are accurate.
- The tool may omit or misinterpret context. Check every argument and every selected block yourself.
- Never assume generated evidence, claims, or citations are valid. Verify them against the original source.
- Do not enter sensitive or confidential information.
- The exported speech document repeats an anti-generative-AI warning in its page header and footer.

## License

No license is currently provided. All rights remain with the author unless a license is added.
