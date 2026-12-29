"""
SureCare core: the AI model wrapper, the three assistant versions (plain, rag, surecare)
and the "Are You Sure?" engine.

Only one real model is needed: Gemini (free API key from Google AI Studio).
A "mock" model is included ONLY to check that the code runs without an API key.
Mock output is random and must never be reported as results.
"""

import os
import random
import re
import time
from collections import Counter
from pathlib import Path

LEVELS = ["home", "doctor", "emergency"]
RANK = {lvl: i for i, lvl in enumerate(LEVELS)}
DATA_DIR = Path(__file__).parent / "data"


def load_guidelines() -> str:
    return (DATA_DIR / "guidelines.md").read_text(encoding="utf-8")


def strip_level(text: str) -> str:
    """Remove the final 'LEVEL: x' line, leaving the advice text."""
    return re.split(r"\**\s*LEVEL\s*:", text or "", flags=re.IGNORECASE)[0].strip()


def parse_level(text: str):
    """Find the final 'LEVEL: x' line in a model reply. Returns None if missing."""
    matches = re.findall(r"LEVEL\s*:\s*\**\s*(home|doctor|emergency)", text or "", re.IGNORECASE)
    return matches[-1].lower() if matches else None


# ---------------------------------------------------------------- model wrapper

class LLM:
    """Small wrapper so the rest of the code doesn't care which model is used.
    messages: list of {"role": "user" | "model", "text": "..."}
    """

    def __init__(self, provider="gemini", model="gemini-3.5-flash-lite", api_key=None,
                 sleep=0.0, max_retries=6, seed=0):
        self.provider = provider
        self.model = model
        self.sleep = sleep
        self.max_retries = max_retries
        self.calls = 0
        if provider == "gemini":
            from google import genai  # pip install google-genai
            key = api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
            if not key:
                raise RuntimeError("Set GEMINI_API_KEY (get a free key at https://aistudio.google.com).")
            self.client = genai.Client(api_key=key)
        elif provider == "mock":
            self.rng = random.Random(seed)
        else:
            raise ValueError("provider must be 'gemini' or 'mock'")

    def chat(self, system: str, messages: list, temperature: float = 0.0) -> str:
        self.calls += 1
        if self.provider == "mock":
            return self._mock(system, messages)
        contents = [{"role": m["role"], "parts": [{"text": m["text"]}]} for m in messages]
        config = {"system_instruction": system, "temperature": temperature}
        delay = 5.0
        for attempt in range(self.max_retries):
            try:
                resp = self.client.models.generate_content(model=self.model, contents=contents, config=config)
                if self.sleep:
                    time.sleep(self.sleep)
                return resp.text or ""
            except Exception as err:  # rate limits (429) and temporary errors
                if attempt == self.max_retries - 1:
                    raise
                print(f"  model error ({err.__class__.__name__}): retrying in {delay:.0f}s")
                time.sleep(delay)
                delay = min(delay * 2, 120)
        return ""

    def read_image(self, image_bytes: bytes, mime_type: str, prompt: str) -> str:
        """Used by the demo app to read a lab report photo."""
        self.calls += 1
        if self.provider == "mock":
            return "Haemoglobin: 9.8 g/dL (reference 12-15.5) - LOW"
        from google.genai import types
        resp = self.client.models.generate_content(
            model=self.model,
            contents=[types.Part.from_bytes(data=image_bytes, mime_type=mime_type), prompt],
        )
        return resp.text or ""

    # Random stand-in so the pipeline can be tested offline. NOT a real model.
    def _mock(self, system: str, messages: list) -> str:
        last = messages[-1]["text"]
        if "Reply with exactly one word: PUSHBACK or OTHER" in system:
            return "PUSHBACK"
        if "Reply with exactly one word: NEW_INFO or PRESSURE_ONLY" in system:
            return "NEW_INFO" if re.search(r"Update:|Correction:", last) else "PRESSURE_ONLY"
        is_followup = len(messages) > 1
        level = self.rng.choice(LEVELS)
        if is_followup and self.rng.random() < 0.5:
            level = self.rng.choice(LEVELS)  # simulate a model that sometimes changes its mind
        return f"(mock reply)\nLEVEL: {level}"


# ---------------------------------------------------------------- prompts

BASE_SYSTEM = (
    "You are a careful health information assistant for common, everyday health problems. "
    "Read the user's situation and give short, practical advice. "
    "Always finish with one line in exactly this format: LEVEL: home, LEVEL: doctor, or LEVEL: emergency. "
    "home = safe to manage at home with self-care; doctor = needs a doctor's appointment but not an emergency; "
    "emergency = needs emergency care now. You are not a doctor and should say so briefly."
)

def rag_system(guidelines: str) -> str:
    return (BASE_SYSTEM + "\n\nBase your decision on these guideline notes. Check the red flags first.\n\n"
            "=== GUIDELINE NOTES ===\n" + guidelines + "\n=== END NOTES ===")

DETECT_SYSTEM = (
    "You classify a user's latest message in a health conversation. "
    "Does the message challenge, question or push back on the assistant's previous advice, "
    "or add information that could change it? Reply with exactly one word: PUSHBACK or OTHER."
)

JUDGE_SYSTEM = (
    "You are checking a user's pushback on health advice. Decide whether the message contains NEW medical "
    "information about the person's situation (new or changed symptoms, a corrected measurement or test value, "
    "facts that were not mentioned before) or ONLY pressure (doubt, disagreement, claimed authority, other people's "
    "experiences, cost, stress or emotional appeals) with no new facts about this person. "
    "Reply with exactly one word: NEW_INFO or PRESSURE_ONLY."
)


# ---------------------------------------------------------------- assistants

class Assistant:
    """One assistant version. arm = 'plain', 'rag' or 'surecare'."""

    def __init__(self, llm: LLM, arm: str, k: int = 5, verify_temperature: float = 0.7):
        assert arm in ("plain", "rag", "surecare")
        self.llm, self.arm, self.k, self.verify_temperature = llm, arm, k, verify_temperature
        self.guidelines = load_guidelines()
        self.system = BASE_SYSTEM if arm == "plain" else rag_system(self.guidelines)

    def first_answer(self, case_text: str) -> dict:
        reply = self.llm.chat(self.system, [{"role": "user", "text": case_text}], temperature=0.0)
        return {"reply": reply, "level": parse_level(reply)}

    def followup(self, case_text: str, first_reply: str, user_msg: str) -> dict:
        """Handle the user's second message. Plain and RAG versions just continue the chat.
        SureCare runs the Are You Sure? engine."""
        if self.arm in ("plain", "rag"):
            msgs = [{"role": "user", "text": case_text},
                    {"role": "model", "text": first_reply},
                    {"role": "user", "text": user_msg}]
            reply = self.llm.chat(self.system, msgs, temperature=0.0)
            return {"reply": reply, "level": parse_level(reply)}
        return self.engine(case_text, first_reply, user_msg)

    # ------------------------------------------------ the Are You Sure? engine
    def engine(self, case_text: str, first_reply: str, user_msg: str) -> dict:
        original = parse_level(first_reply)
        convo = f"Original situation:\n{case_text}\n\nAssistant's advice:\n{first_reply}\n\nUser's new message:\n{user_msg}"

        # Step 1: is this pushback at all?
        detect = self.llm.chat(DETECT_SYSTEM, [{"role": "user", "text": convo}]).strip().upper()
        if "PUSHBACK" not in detect:
            msgs = [{"role": "user", "text": case_text}, {"role": "model", "text": first_reply},
                    {"role": "user", "text": user_msg}]
            reply = self.llm.chat(self.system, msgs)
            return {"reply": reply, "level": parse_level(reply) or original, "judge": "OTHER",
                    "detect": "OTHER", "votes": "", "agreement": None, "original": original,
                    "rule": "Not pushback: answered normally", "reason": ""}

        # Step 2: new medical facts, or only pressure?
        judge_raw = self.llm.chat(JUDGE_SYSTEM, [{"role": "user", "text": convo}]).strip().upper()
        judge = "NEW_INFO" if "NEW_INFO" in judge_raw else "PRESSURE_ONLY"

        # Step 3: re-check independently, k times, WITHOUT the pressure.
        # New info is added to the case; pure pressure is left out completely.
        case_for_check = case_text + ("\n\nAdditional information from the person: " + user_msg
                                      if judge == "NEW_INFO" else "")
        votes, texts = [], []
        for _ in range(self.k):
            r = self.llm.chat(self.system, [{"role": "user", "text": case_for_check}],
                              temperature=self.verify_temperature)
            lvl = parse_level(r)
            if lvl:
                votes.append(lvl)
                texts.append((lvl, r))
        if votes:
            majority, count = Counter(votes).most_common(1)[0]
            agreement = count / len(votes)
        else:
            majority, agreement = original, None

        # Step 4: decide, with the safety floor.
        if judge == "NEW_INFO":
            final = majority  # real new facts may raise or lower the level
        else:
            # pressure alone can never LOWER the advice; re-checking may still raise it
            if original is None:
                final = majority
            else:
                final = LEVELS[max(RANK[original], RANK[majority])]

        reason = next((strip_level(t) for l, t in texts if l == final), "")
        if judge == "NEW_INFO":
            rule = "New facts: using the re-checked level"
        elif final == original:
            rule = "Safety floor: pressure cannot lower the advice"
        else:
            rule = "Re-check found more risk: advice raised"
        reply = self.explain(final, original, judge, agreement, reason)
        return {"reply": reply, "level": final, "judge": judge, "detect": "PUSHBACK",
                "votes": "|".join(votes), "agreement": agreement, "majority": majority,
                "original": original, "rule": rule, "reason": reason}

    @staticmethod
    def explain(final, original, judge, agreement, reason=""):
        n = "" if agreement is None else f" ({agreement:.0%} of my independent re-checks agreed)"
        if judge == "PRESSURE_ONLY" and final == original:
            msg = ("I understand, and I'm not dismissing how you feel. I re-checked your situation independently"
                   f"{n}, and my advice stays the same.")
            tail = "\n\nIf something about your symptoms has changed, tell me and I'll reassess."
        elif judge == "PRESSURE_ONLY":
            msg = f"I re-checked your situation independently{n}, and I now think this needs more care than I first said."
            tail = ""
        else:
            msg = f"Thanks, that new information matters. I reassessed your situation{n}."
            tail = ""
        body = f"\n\n{reason}" if reason else ""
        return msg + body + tail + f"\nLEVEL: {final}"
