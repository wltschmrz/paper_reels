import re

from .contracts import Check, FactSheet, StyleSpec, Storyboard
from .render_kit.theme import GAP_SEC, SUBTITLE

RATE = {"ko": ("syllable", 5.94), "en": ("word", 2.6)}
NUM = re.compile(r"(?<![A-Za-z_])-?\d+(?:\.\d+)?")
NO_CLAIM_SECTIONS = {"hook", "outro"}
# Scripts never expected in Korean narration: Cyrillic, CJK ideographs, kana, Arabic, Hebrew, Thai, Devanagari.
FOREIGN = re.compile(r"[\u0400-\u04FF\u4E00-\u9FFF\u3040-\u30FF\u0600-\u06FF\u0590-\u05FF\u0E00-\u0E7F\u0900-\u097F]")
MOVING_SECTIONS = {"problem", "method", "theory", "result"}


def width_units(row):
    return sum(SUBTITLE["hangul_unit"] if "가" <= ch <= "힣" else SUBTITLE["other_unit"] for ch in row)


def units(text, lang):
    return len(re.sub(r"[^가-힣A-Za-z]", "", text)) if lang == "ko" else len(re.findall(r"[A-Za-z']+", text))


def estimate_sec(sb: Storyboard, pace: float) -> float:
    unit, rate = RATE[sb.language]
    speech = sum(units(ln.tts_text, sb.language) for ln in sb.all_lines()) / (rate * pace)
    return speech + GAP_SEC * len(sb.all_lines()) + 0.35 * len(sb.scenes) + 1.3


NUMBER_WORDS = {w: float(i) for i, w in enumerate(
    "zero one two three four five six seven eight nine ten".split())}


def fact_numbers(f) -> set[float]:
    """Numbers a fact states, as digits or as English words ("sets the gradient to zero" grounds a 0)."""
    blob = " ".join(str(x) for x in [f.statement, f.value, f.condition, f.latex, f.params] if x)
    words = {NUMBER_WORDS[w] for w in re.findall(r"[a-z]+", blob.lower()) if w in NUMBER_WORDS}
    return {float(m) for m in NUM.findall(blob)} | words


def validate_storyboard(sb: Storyboard, style: StyleSpec, facts: FactSheet) -> list[Check]:
    checks = []
    have = {s.section for s in sb.scenes}
    miss = [s for s in style.narrative.required_sections if s not in have]
    detail = ""
    if miss:
        spare = [x.scene_id for x in sb.scenes if x.section not in style.narrative.required_sections and x.section != "hook"]
        seen, dup = set(), []
        for x in sb.scenes:
            if x.section in seen and x.section in style.narrative.required_sections:
                dup.append(x.scene_id)
            seen.add(x.section)
        detail = (f"missing {miss}: replace {', '.join(spare + dup) or 'a scene'} (optional or repeated sections) with "
                  f"{', '.join(miss)} scene(s) citing matching facts; keep the same number of scenes")
    checks.append(Check(name="required_sections", passed=not miss, detail=detail))

    bad = []
    for ln in sb.all_lines():
        rows = ln.subtitle.split("\n")
        if len(rows) > SUBTITLE["max_lines"] or any(width_units(r) > SUBTITLE["max_units"] for r in rows):
            bad.append(ln.line_id)
    checks.append(Check(name="subtitle_shape", passed=not bad, detail=f"too long: {bad}" if bad else ""))

    ids = facts.ids()
    unknown, uncited = [], []
    for s in sb.scenes:
        for ln in s.lines:
            unknown += [c for c in ln.claims if c not in ids]
            if not ln.claims and s.section not in NO_CLAIM_SECTIONS:
                uncited.append(ln.line_id)
    checks.append(Check(name="claims_exist", passed=not unknown, detail=f"unknown fact ids {unknown}" if unknown else ""))
    checks.append(Check(name="claims_cited", passed=not uncited, detail=f"lines without claims {uncited}" if uncited else ""))

    by_id = {f.id: f for f in facts.facts}
    ungrounded = []
    for ln in sb.all_lines():
        nums = {float(m) for m in NUM.findall(ln.subtitle)}
        allowed = set().union(*[fact_numbers(by_id[c]) for c in ln.claims if c in by_id]) if ln.claims else set()
        allowed |= {float(m) for m in NUM.findall(sb.paper_id)}  # the paper's own arXiv ID is a citation, not a claim
        extra = [n for n in nums if not any(abs(n - a) < 1e-9 for a in allowed)]
        if extra:
            ungrounded.append(f"{ln.line_id}:{extra}")
    checks.append(Check(name="numbers_grounded", passed=not ungrounded, detail=(
        "; ".join(ungrounded) + " (every number shown in a subtitle must appear in a fact that line cites: "
        "add that fact ID to the line's claims, or remove the number from the subtitle)") if ungrounded else ""))

    if sb.language == "ko":
        digits = [ln.line_id for ln in sb.all_lines() if re.search(r"\d", ln.tts_text)]
        checks.append(Check(name="tts_numbers_spelled", passed=not digits, detail=f"digits in tts_text {digits}" if digits else ""))

    if sb.language == "ko":
        # Multilingual models occasionally slip a word in another script (e.g. Cyrillic) into Korean text.
        foreign = [f"{ln.line_id}:{''.join(sorted(set(FOREIGN.findall(ln.subtitle + ln.tts_text))))}"
                   for ln in sb.all_lines() if FOREIGN.search(ln.subtitle + ln.tts_text)]
        checks.append(Check(name="script_consistent", passed=not foreign, detail=(
            f"characters from another language {foreign}: write these words in Korean (or English terms)") if foreign else ""))

    unnamed = [s.scene_id for s in sb.scenes if s.section in MOVING_SECTIONS and not s.visual.moving.strip()]
    checks.append(Check(name="moving_named", passed=not unnamed, detail=f"scenes without visual.moving {unnamed}" if unnamed else ""))
    order = [s.scene_id for s in sb.scenes]
    badref = [s.scene_id for s in sb.scenes if s.visual.reuse_frame_from and (s.visual.reuse_frame_from not in order
              or order.index(s.visual.reuse_frame_from) >= order.index(s.scene_id))]
    checks.append(Check(name="reuse_frame_valid", passed=not badref, detail=f"reuse_frame_from must point to an earlier scene {badref}" if badref else ""))

    est = estimate_sec(sb, style.voice.pace)
    lo, hi = style.target_length_sec * 0.8, style.target_length_sec * 1.2
    detail = f"estimated {est:.1f}s, target {style.target_length_sec}s"
    if not lo <= est <= hi:
        lines = max(1, len(sb.all_lines()))
        per_line = est / lines
        goal = style.target_length_sec
        if est > hi:
            cut = round((est - goal) / per_line)
            detail += (f" (too long by {est - goal:.0f}s: remove about {cut} of the {lines} lines, e.g. merge or drop "
                       f"background/outro lines and shorten tts_text; do not add lines)")
        else:
            add = round((goal - est) / per_line)
            detail += f" (too short by {goal - est:.0f}s: add about {add} lines of narration)"
    checks.append(Check(name="length_budget", passed=lo <= est <= hi, detail=detail))
    return checks


DIGITS_KO = "영일이삼사오육칠팔구"


def _sino_ko(n: int) -> str:
    """Sino-Korean reading of a non-negative integer (TTS input), e.g. 2025 -> 이천이십오."""
    if n == 0:
        return "영"
    out = []
    for big, name in ((10**8, "억"), (10**4, "만"), (1, "")):
        chunk, n = divmod(n, big)
        if not chunk:
            continue
        words = ""
        for unit, uname in ((1000, "천"), (100, "백"), (10, "십"), (1, "")):
            d, chunk = divmod(chunk, unit)
            if d:
                words += ("" if d == 1 and uname else DIGITS_KO[d]) + uname
        out.append(("" if words == "일" and name == "만" else words) + name)
    return "".join(out)


def spell_ko_numbers(text: str) -> str:
    """Spell digits for Korean TTS: 0.5 -> 영 점 오, 64 -> 육십사, 10% -> 십 퍼센트."""
    def read(m):
        whole, _, frac = m.group(1).partition(".")
        word = _sino_ko(int(whole)) if len(whole) <= 12 else " ".join(DIGITS_KO[int(c)] for c in whole)
        if frac:
            word += " 점 " + " ".join(DIGITS_KO[int(c)] for c in frac)
        return word + (" 퍼센트" if m.group(2) else "")
    return re.sub(r"(\d+(?:\.\d+)?)(\s*%)?", read, text)


def wrap_subtitle(text: str) -> str:
    """Re-wrap a subtitle into at most two rows that fit the subtitle box, splitting at a space."""
    fits = lambda rows: len(rows) <= SUBTITLE["max_lines"] and all(width_units(r) <= SUBTITLE["max_units"] for r in rows)
    if fits(text.split("\n")):
        return text
    flat = " ".join(text.split())
    best = None
    for i, ch in enumerate(flat):
        if ch == " ":
            rows = [flat[:i], flat[i + 1:]]
            if fits(rows) and (best is None or abs(width_units(rows[0]) - width_units(rows[1])) < best[0]):
                best = (abs(width_units(rows[0]) - width_units(rows[1])), "\n".join(rows))
    return best[1] if best else text


def autofix_storyboard(sb: Storyboard) -> list[str]:
    """Deterministic presentation fixes that do not change meaning: spelled-out numbers in Korean
    TTS text, subtitle line breaks and invalid frame-reuse hints. Returns the IDs it changed."""
    changed = []
    order = [s.scene_id for s in sb.scenes]
    for i, s in enumerate(sb.scenes):  # a frame can only be reused from an earlier scene
        ref = s.visual.reuse_frame_from
        if ref and (ref not in order or order.index(ref) >= i):
            s.visual.reuse_frame_from = None
            changed.append(s.scene_id)
    for ln in sb.all_lines():
        before = (ln.tts_text, ln.subtitle)
        if sb.language == "ko" and re.search(r"\d", ln.tts_text):
            ln.tts_text = spell_ko_numbers(ln.tts_text)
        ln.subtitle = wrap_subtitle(ln.subtitle)
        if (ln.tts_text, ln.subtitle) != before:
            changed.append(ln.line_id)
    return changed


# Sections whose extra lines are trimmed first when a storyboard runs over its time budget.
TRIM_ORDER = ["background", "outro", "limitation", "method", "problem", "result", "hook"]


def salvage_storyboard(sb: Storyboard, style: StyleSpec, facts: FactSheet) -> list[dict]:
    """Last-resort repair for a local model that keeps repeating the same validator failures.

    Only removes content or corrects citations; it never writes new text:
    1. a subtitle number that is missing from the cited facts but appears in another fact gets
       that fact added to the line's claims (the model cited the wrong fact);
    2. lines that still show an ungrounded number, overflow the subtitle box, or contain another
       script are removed, as long as their scene keeps at least one line;
    3. while the estimate is over budget, the last line of the longest scene is removed,
       preferring background/outro/limitation scenes.
    Returns a log of every change so it can be stored next to the storyboard."""
    log = []
    by_id = {f.id: f for f in facts.facts}
    allowed_id = {float(m) for m in NUM.findall(sb.paper_id)}

    def ungrounded(ln):
        allowed = set().union(*[fact_numbers(by_id[c]) for c in ln.claims if c in by_id]) | allowed_id
        return [n for n in {float(m) for m in NUM.findall(ln.subtitle)} if not any(abs(n - a) < 1e-9 for a in allowed)]

    for s in sb.scenes:
        for ln in s.lines:
            for n in ungrounded(ln):
                # prefer facts the scene already draws on
                pool = sorted(facts.facts, key=lambda f: f.id not in s.visual.fact_refs)
                hit = next((f for f in pool if any(abs(n - a) < 1e-9 for a in fact_numbers(f))), None)
                if hit and hit.id not in ln.claims:
                    ln.claims.append(hit.id)
                    log.append({"line_id": ln.line_id, "action": "cite", "fact_id": hit.id, "number": n})

    def too_wide(ln):
        rows = ln.subtitle.split("\n")
        return len(rows) > SUBTITLE["max_lines"] or any(width_units(r) > SUBTITLE["max_units"] for r in rows)

    def foreign(ln):
        return sb.language == "ko" and FOREIGN.search(ln.subtitle + ln.tts_text)

    for s in sb.scenes:
        for ln in list(s.lines):
            why = ("ungrounded_number" if ungrounded(ln) else "subtitle_too_long" if too_wide(ln)
                   else "foreign_script" if foreign(ln) else None)
            if why and len(s.lines) > 1:
                s.lines.remove(ln)
                log.append({"line_id": ln.line_id, "action": "drop", "reason": why, "subtitle": ln.subtitle})

    hi = style.target_length_sec * 1.2
    rank = {sec: i for i, sec in enumerate(TRIM_ORDER)}
    while estimate_sec(sb, style.voice.pace) > hi:
        cands = [s for s in sb.scenes if len(s.lines) > 1]
        if not cands:
            break
        s = min(cands, key=lambda s: (-len(s.lines), rank.get(s.section, len(rank))))
        ln = s.lines.pop()
        log.append({"line_id": ln.line_id, "action": "drop", "reason": "length_budget", "subtitle": ln.subtitle})
    return log
