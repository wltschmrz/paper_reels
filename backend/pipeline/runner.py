import json
import re
import sys
import time
import os
import hashlib
import threading
from concurrent.futures import ThreadPoolExecutor
from filelock import FileLock
from pathlib import Path
from pydantic import BaseModel

from . import prompting
from .contracts import (
    Check,
    FactSheet,
    JobState,
    Preset,
    QAIssue,
    Storyboard,
    UsageRecord,
    ValidationReport,
    PaperDoc,
    ClaimVerdict,
)
from .providers.base import get_llm
from .stages import compose, lint, narration, render
from .validators import autofix_storyboard, salvage_storyboard, validate_storyboard

STAGES = [
    ("ingest", 0.03),
    ("understand", 0.10),
    ("storyboard", 0.10),
    ("narration", 0.17),
    ("visual_code", 0.15),
    ("preview_qa", 0.20),
    ("final_render", 0.15),
    ("compose", 0.05),
    ("validate", 0.05),
]
PRICING = Path(__file__).resolve().parents[1] / "pricing.json"
GOLDEN_SCENE = (
    Path(__file__).resolve().parents[1]
    / "golden"
    / "flowmap_2610.20674"
    / "scenes"
    / "S4.py"
)


class Ctx:
    def __init__(self, job: Path, keys: dict, on_progress):
        self.job, self.keys, self.on_progress = job, keys, on_progress
        self.preset = Preset.model_validate_json((job / "preset.json").read_text())
        self.state = (
            JobState.model_validate_json((job / "job.json").read_text())
            if (job / "job.json").exists()
            else JobState(
                job_id=job.name,
                paper_id="",
                user_id=self.preset.creator_id,
                preset_id=self.preset.preset_id,
            )
        )
        self.prices = json.loads(PRICING.read_text()) if PRICING.exists() else {}
        self.lock = threading.RLock()  # scenes are written and reviewed in parallel threads

    def save(self):
        with self.lock:
            temp = self.job / "job.tmp"
            temp.write_text(self.state.model_dump_json(indent=1))
            temp.replace(self.job / "job.json")

    def llm(self, stage, choice):
        key = self.keys.get(choice.provider)
        if not key:
            raise PermissionError(
                f"no API key for provider {choice.provider} (stage {stage})"
            )
        return get_llm(choice, key)

    def charge(self, stage, choice, usage: dict):
        p = self.prices.get(choice.provider, {}).get(choice.model, {})
        ip, op = p.get("input_per_mtok", 0) / 1e6, p.get("output_per_mtok", 0) / 1e6
        u = {k: usage.get(k, 0) for k in ("input_tokens", "output_tokens", "cache_write_tokens", "cache_read_tokens")}
        cost = (u["input_tokens"] + u["cache_write_tokens"] * p.get("cache_write_multiplier", 1.25)
                + u["cache_read_tokens"] * p.get("cache_read_multiplier", 0.1)) * ip + u["output_tokens"] * op
        with self.lock:
            self.state.usage.append(UsageRecord(stage=stage, provider=choice.provider, model=choice.model,
                                               est_cost_usd=round(cost, 6), **u))
            self.save()
        if usage.get("incomplete"):
            raise RuntimeError("Model response incomplete; usage saved; stopping without automatic retry")


SCENE_WORKERS = int(os.getenv("SS_SCENE_WORKERS", "4"))  # scenes written / reviewed at once (LLM calls)
RENDER_WORKERS = int(os.getenv("SS_RENDER_WORKERS", "3"))  # sandboxed renders at once (2 CPUs, 3 GB each)


def parallel(fn, items, workers=None):
    """fn over items in threads, results in order; the first exception is raised after every call ended."""
    items = list(items)
    if len(items) <= 1 or (workers or SCENE_WORKERS) <= 1:
        return [fn(i) for i in items]
    with ThreadPoolExecutor(min(workers or SCENE_WORKERS, len(items))) as ex:
        futures = [ex.submit(fn, i) for i in items]
    return [f.result() for f in futures]


def first_json(text):
    i, j = text.find("{"), text.rfind("}")
    return json.loads(text[i : j + 1])


def code_block(text):
    m = re.search(r"```(?:python)?\n(.*?)```", text, re.S)
    return m.group(1) if m else text


class QAReply(BaseModel):
    issues: list[QAIssue] = []


class OnscreenIssue(BaseModel):
    scene_id: str
    text: str = ""
    note: str = ""


class JudgeReply(BaseModel):
    claim_verdicts: list[ClaimVerdict] = []
    onscreen_issues: list[OnscreenIssue] = []


def guided_kwargs(llm, model_cls, max_items=40):
    """json_schema for providers that support guided decoding (vLLM/Qwen); nothing for others."""
    return {"json_schema": bounded_schema(model_cls, max_items)} if getattr(llm, "guided_json", False) else {}


def bounded_schema(model_cls, max_items=40):
    """JSON schema for guided decoding with every list capped, so a model cannot loop on list items until the token limit."""
    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "array":
                node.setdefault("maxItems", max_items)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
        return node
    return walk(model_cls.model_json_schema())


def storyboard_schema(fs):
    """Guided-decoding schema for storyboards: claims and fact refs can only name real fact IDs and
    every scene names what moves. Content rules (wording, numbers, length) stay with the validators;
    forcing them in the grammar makes the model degenerate instead of rephrasing."""
    schema = bounded_schema(Storyboard, max_items=16)
    defs, ids = schema["$defs"], sorted(fs.ids())
    # Length: a 60 s short is ~20 narrated lines (~3 s each). Capping the item counts keeps
    # whole sentences; capping string lengths in the grammar would cut sentences mid-word.
    schema["properties"]["scenes"]["maxItems"] = 7
    defs["Scene"]["properties"]["lines"]["maxItems"] = 3
    defs["Line"]["properties"]["claims"]["items"] = {"type": "string", "enum": ids}
    visual = defs["VisualIntent"]
    visual["properties"]["fact_refs"]["items"] = {"type": "string", "enum": ids}
    visual["properties"]["moving"]["minLength"] = 3
    visual["required"] = sorted(set(visual.get("required", [])) | {"moving"})
    return schema


def ask_json(ctx, stage, choice, system, user, model_cls, extra_check=None, tries=3, schema=None):
    llm, note, last = ctx.llm(stage, choice), "", ""
    guided = {"json_schema": schema or bounded_schema(model_cls)} if getattr(llm, "guided_json", False) else {}
    # Our own GPU server costs nothing per call: allow more attempts, and let the model edit its
    # previous answer instead of regenerating it (smaller models fix one problem, add another).
    free = getattr(llm, "free_retry", False)
    n, last_text = (max(tries, 6) if free else tries), ""
    for attempt in range(n):
        # Free local retries sample more loosely after the first try: at low temperature an edit
        # request often returns the identical (still failing) answer.
        temp = {"temperature": min(0.3 + 0.2 * attempt, 0.9)} if free and attempt else {}
        text, usage = llm.complete(system, user + note, max_tokens=32000 if stage == "storyboard" else 8000, **guided, **temp)
        try:
            ctx.charge(stage, choice, usage)
            last_text = text
        except RuntimeError:
            if not free:
                raise  # paid providers: never retry a truncated reply automatically
            note = "\n\nYOUR PREVIOUS OUTPUT WAS CUT OFF AT THE TOKEN LIMIT. Be concise: fewer and shorter items."
            continue
        try:
            obj = model_cls.model_validate(first_json(text))
            problems = extra_check(obj) if extra_check else []
            if not problems:
                return obj
            last = "\n".join(problems)
            note = "\n\nYOUR PREVIOUS OUTPUT FAILED THESE CHECKS, FIX THEM:\n" + last
            if free:
                note = ("\n\nYOUR PREVIOUS OUTPUT:\n" + obj.model_dump_json() + "\n\nIT FAILED THESE CHECKS. Return the full "
                        "corrected JSON, keeping everything that is fine and changing only what fixes them:\n" + last)
        except Exception as e:
            last = f"invalid JSON: {e}"
            note = f"\n\nYOUR PREVIOUS OUTPUT WAS INVALID: {e}. Return valid JSON only."
    if last_text and getattr(ctx, "job", None):
        (ctx.job / f"{stage}_last_output.txt").write_text(last_text)  # for diagnosis; never used as a result
    raise RuntimeError(f"{stage}: no valid output after {n} tries; last problems: {(last or note).strip()[:1500]}")


def done(ctx, name):
    j = ctx.job
    if name == "ingest":
        return (j / "paper.json").exists() or (j / "facts.json").exists()
    if name == "visual_code":
        sb = Storyboard.model_validate_json((j / "storyboard.json").read_text())
        return all((j / "scenes" / f"{s.scene_id}.py").exists() and not lint.lint_scene(j / "scenes" / f"{s.scene_id}.py", sb) for s in sb.scenes)
    marker = {
        "understand": "facts.json",
        "storyboard": "storyboard.json",
        "narration": "narration.json",
        "preview_qa": "render/preview/qa.json",
        "final_render": "render/final/render_report.json",
        "compose": "out/short.mp4",
        "validate": "out/validation.json",
    }[name]
    return (j / marker).exists()


def stage_ingest(ctx):
    from .stages.ingest import ingest, UPLOAD_ID
    from app.settings import DATA

    cache = DATA / "papers" / ctx.state.paper_id
    if UPLOAD_ID.fullmatch(ctx.state.paper_id):
        # Uploaded PDFs are ingested once at import time; there is no remote source to refetch.
        if not (cache / "paper.json").exists():
            raise FileNotFoundError(f"uploaded paper {ctx.state.paper_id} missing from {cache}; re-import the PDF")
        paper = PaperDoc.model_validate_json((cache / "paper.json").read_text())
    else:
        paper = ingest(ctx.state.paper_id, cache)
    (ctx.job / "paper.json").write_text(paper.model_dump_json(indent=2))


def stage_understand(ctx):
    from .stages.ingest import quote_errors, snap_quotes, unverified_quotes
    from app.settings import DATA

    snapped, dropped = [], []

    def check(f):
        # Quotes must stay verbatim: near-verbatim ones are snapped to the exact source text, and a
        # few facts whose quote still cannot be found are removed rather than kept unverified.
        snapped.extend(snap_quotes(f, paper))
        bad = unverified_quotes(f, paper)
        # Up to a third of the facts (at least 3) may be dropped, as long as 8 verified facts remain
        # (PDF tables in particular cannot always be quoted as one contiguous span).
        if bad and len(bad) <= max(3, len(f.facts) // 3) and len(f.facts) - len(bad) >= 8:
            ids = {x.id for x in bad}
            dropped[:] = [{"fact_id": x.id, "model_quote": x.source.quote, "dropped": True} for x in bad]
            f.facts = [x for x in f.facts if x.id not in ids]
        else:
            dropped.clear()
        return quote_errors(f, paper)

    paper = PaperDoc.model_validate_json((ctx.job / "paper.json").read_text())
    choice = ctx.preset.models.understand
    digest = hashlib.sha256(
        (paper.model_dump_json() + choice.model_dump_json() + "facts-v3-tension").encode()
    ).hexdigest()
    cache = DATA / "facts"
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / (digest + ".json")
    with FileLock(str(path) + ".lock", timeout=600):
        if path.exists():
            fs = FactSheet.model_validate_json(path.read_text())
        else:
            s, u = prompting.understand(paper.model_dump())
            fs = ask_json(
                ctx,
                "understand",
                choice,
                s,
                u,
                FactSheet,
                check,
            )
            kept = {f.id: f.source.quote for f in fs.facts}
            log = [{"fact_id": i, "model_quote": old, "source_quote": new} for i, old, new in snapped if kept.get(i) == new] + dropped
            if log:
                (ctx.job / "quote_snaps.json").write_text(json.dumps(log, ensure_ascii=False, indent=1))
            fs.extractor = choice
            temp = path.with_suffix(".tmp")
            temp.write_text(fs.model_dump_json(indent=2))
            temp.replace(path)
        (ctx.job / "facts.json").write_text(fs.model_dump_json(indent=2))


def stage_storyboard(ctx):
    fs = FactSheet.model_validate_json((ctx.job / "facts.json").read_text())
    s, u = prompting.storyboard(fs, ctx.preset.style)
    if getattr(ctx.llm("storyboard", ctx.preset.models.storyboard), "guided_json", False):
        # The guided schema caps scenes/lines (storyboard_schema); say so up front, or the model
        # plans more scenes and the grammar cuts off the last ones (often result/outro).
        req = ", ".join(ctx.preset.style.narrative.required_sections)
        u = u + (f"BUDGET: at most 7 scenes with at most 3 lines each. These sections are required: {req}. "
                 "Plan them first; use one scene per section and spend leftover scenes only after all required ones.")

    free = getattr(ctx.llm("storyboard", ctx.preset.models.storyboard), "free_retry", False)
    calls, salvage_log = [0], []

    def check(sb):
        autofix_storyboard(sb)  # spelled-out TTS numbers and subtitle line breaks only
        problems = [f"{c.name}: {c.detail}" for c in validate_storyboard(sb, ctx.preset.style, fs) if not c.passed]
        calls[0] += 1
        if problems and free and calls[0] >= 3:
            # Local model keeps failing: try removing the offending lines / fixing citations.
            trial = sb.model_copy(deep=True)
            log = salvage_storyboard(trial, ctx.preset.style, fs)
            if log and not [c for c in validate_storyboard(trial, ctx.preset.style, fs) if not c.passed]:
                for i, scene in enumerate(trial.scenes):
                    sb.scenes[i] = scene
                salvage_log[:] = log
                return []
        return problems

    sb = ask_json(
        ctx, "storyboard", ctx.preset.models.storyboard, s, u, Storyboard, check, schema=storyboard_schema(fs)
    )
    v = ctx.preset.style.visual
    sb.preset_id = ctx.preset.preset_id
    (
        sb.render.subtitles,
        sb.render.term_header,
        sb.render.source_line,
        sb.render.theme,
    ) = v.subtitles, v.term_header, v.source_line, v.theme
    (ctx.job / "storyboard.json").write_text(sb.model_dump_json(indent=1))
    if salvage_log:
        (ctx.job / "storyboard_salvage.json").write_text(json.dumps(salvage_log, ensure_ascii=False, indent=1))


def stage_narration(ctx):
    _, usage = narration.run(ctx.job)
    ctx.state.usage.append(usage)


def write_scene(ctx, scene, repair=""):
    sb = json.loads((ctx.job / "storyboard.json").read_text())
    nar = json.loads((ctx.job / "narration.json").read_text())
    facts = {
        f["id"]: f for f in json.loads((ctx.job / "facts.json").read_text())["facts"]
    }
    durs = {
        ln["line_id"]: nar["lines"][ln["line_id"]]["duration_sec"]
        for ln in scene["lines"]
    }
    used = [
        facts[i]
        for i in set(
            scene["visual"]["fact_refs"]
            + [c for ln in scene["lines"] for c in ln["claims"]]
        )
        if i in facts
    ]
    choice = ctx.preset.models.visual_code
    llm = ctx.llm("visual_code", choice)
    s, u = prompting.visual_code(
        scene, durs, used, ctx.preset.style, prompting.reference_scene(scene["visual"]["type"]), repair,
        cache_example=sum(s["visual"]["type"] == scene["visual"]["type"] for s in sb["scenes"]) > 1 or bool(repair)
    )
    path = ctx.job / "scenes" / f"{scene['scene_id']}.py"
    free = getattr(llm, "free_retry", False)
    for _ in range(5 if free else 3):
        text, usage = llm.complete(s, u, max_tokens=12000)
        try:
            ctx.charge("visual_code", choice, usage)
        except RuntimeError:
            if not free:
                raise  # paid providers: never retry a truncated reply automatically
            u += "\n\nYOUR PREVIOUS FILE WAS CUT OFF AT THE TOKEN LIMIT. Write a shorter scene: no repeated blocks, use loops."
            continue
        path.write_text(code_block(text))
        issues = lint.lint_scene(path, Storyboard.model_validate(sb))
        if not issues:
            return
        u += "\n\nLINT ERRORS, FIX THEM:\n" + "\n".join(issues)
    raise RuntimeError(f"visual_code {scene['scene_id']}: lint failed")


def stage_visual_code(ctx):
    (ctx.job / "scenes").mkdir(exist_ok=True)
    shared = ctx.job / "scenes" / "_shared.py"
    if not shared.exists():
        shared.write_text(
            "from render_kit import C\n\n\ndef pal():\n    return C['FG'], C['GRAY'], C['MGRAY'], C['DGRAY'], C['YEL'], C['TEAL'], C['RED']\n"
        )
    sb = json.loads((ctx.job / "storyboard.json").read_text())
    model = Storyboard.model_validate(sb)
    todo = [scene for scene in sb["scenes"]
            if not (p := ctx.job / "scenes" / f"{scene['scene_id']}.py").exists() or lint.lint_scene(p, model)]
    parallel(lambda scene: write_scene(ctx, scene), todo)


def qa_scene(ctx, scene) -> list[QAIssue]:
    choice = ctx.preset.models.visual_qa
    if not ctx.keys.get(choice.provider):
        return []
    s, u = prompting.visual_qa(scene)
    img = (
        ctx.job / "render" / "preview" / f"sheet_{scene['scene_id']}.png"
    ).read_bytes()
    llm = ctx.llm("preview_qa", choice)
    text, usage = llm.complete(s, u, images=[img], max_tokens=2000, **guided_kwargs(llm, QAReply, 12))
    ctx.charge("preview_qa", choice, usage)
    return [QAIssue.model_validate(i) for i in first_json(text).get("issues", [])]


SECTION_KO = {"hook": "질문", "background": "배경", "problem": "문제", "method": "방법", "theory": "이론",
              "result": "결과", "limitation": "한계", "takeaway": "핵심", "outro": "정리"}


def fallback_scene_code(scene) -> str:
    """Plain scene with the same narration and subtitles, used only when generated code never rendered.
    Section label plus one progress dot per line, inside the visual zone; passes lint like any scene."""
    sid, ids = scene["scene_id"], [ln["line_id"] for ln in scene["lines"]]
    label = SECTION_KO.get(scene["section"], scene["section"])
    code = ["from render_kit import *", "from _shared import *", "", "",
            f"class {sid}(Reel):",
            "    # Fallback: the generated scene failed to render after every repair round.",
            "    def construct(self):",
            "        FG, GRAY, MGRAY, DGRAY, YEL, TEAL, RED = pal()",
            "        h = self.scene_header()",
            f"        tag = T({label!r}, 40, YEL, MEDIUM).move_to([0, 1.2, 0])",
            f"        dots = VGroup(*[Dot(radius=0.07, color=DGRAY) for _ in range({len(ids)})]).arrange(RIGHT, buff=0.28).move_to([0, 0.1, 0])"]
    for i, lid in enumerate(ids):
        code.append(f"        self.say({lid!r})")
        if i == 0:
            code.append("        self.play(FadeIn(h), FadeIn(tag, shift=DOWN * 0.1), FadeIn(dots), run_time=0.4)")
        code.append(f"        self.play(dots[{i}].animate.set_color(TEAL).scale(1.4), run_time=0.3)")
    code.append("        self.finish()")
    return "\n".join(code) + "\n"


def short_error(err: str, limit=2500) -> str:
    """Traceback tail without Rich box drawing, so a repair prompt shows the actual error.
    For LaTeX failures Manim only names a log file; append that log's error lines."""
    lines = [re.sub(r"[│╭╮╰╯─❱]+", " ", ln).rstrip() for ln in err.splitlines()]
    out = "\n".join(ln for ln in lines if ln.strip())[-limit:]
    m = re.search(r"(/\S+?\.log)", re.sub(r"\s*\n\s*", "", err)) if "latex error" in err.lower() else None
    if m and Path(m.group(1)).is_file():
        log = Path(m.group(1)).read_text(errors="replace").splitlines()
        bad = [ln for i, ln in enumerate(log) if ln.startswith("!") or (i and log[i - 1].startswith("!"))]
        tex = next((ln for ln in log if "\\begin{align" in ln or "\\(" in ln), "")
        out += "\nLATEX ERROR:\n" + "\n".join(bad[:8]) + (f"\nin: {tex[:300]}" if tex else "")
    return out


def stage_preview_qa(ctx, max_repairs=2, vision_budget=2):
    sb = json.loads((ctx.job / "storyboard.json").read_text())
    by_id = {s["scene_id"]: s for s in sb["scenes"]}
    # Our own GPU server costs nothing per call: more repair rounds before giving up on a scene.
    free = getattr(ctx.llm("visual_code", ctx.preset.models.visual_code), "free_retry", False)
    if free:
        max_repairs = max(max_repairs, 5)
    todo, log, vision_used, bad = list(by_id), {}, {k: 0 for k in by_id}, {}
    fallback = []
    for attempt in range(max_repairs + 1):
        reports, errors = render.run(ctx.job, "preview", workers=RENDER_WORKERS, only=todo)
        bad = {sid: f"RENDER ERROR:\n{short_error(err)}" for sid, err in errors.items()}

        def review(r):
            rep = json.loads((ctx.job / "render" / f"report_{r.scene_id}.json").read_text())
            issues = [QAIssue(scene_id=r.scene_id, line_id=i["line_id"], severity="major", problem=i["problem"]) for i in rep.get("layout_issues", [])]
            if r.overrun_sec > 0.3:
                issues.append(QAIssue(scene_id=r.scene_id, severity="major", problem=f"animations overrun narration by {r.overrun_sec:.2f}s"))
            if not issues and vision_used[r.scene_id] < vision_budget:
                vision_used[r.scene_id] += 1
                issues = [i for i in qa_scene(ctx, by_id[r.scene_id]) if i.severity in ("blocker", "major")]
            return r.scene_id, issues

        for sid, issues in parallel(review, reports):
            log[sid] = [i.model_dump() for i in issues]
            if issues:
                bad[sid] = "REVIEW ISSUES:\n" + "\n".join(f"- [{i.severity}] {i.problem} -> {i.fix_hint}" for i in issues)
        with open(ctx.job / "render" / "preview" / "repair_log.jsonl", "a") as f:
            f.write(json.dumps({"attempt": attempt, "bad": {k: v[:1500] for k, v in bad.items()}}, ensure_ascii=False) + "\n")
        if not bad or attempt == max_repairs:
            break
        def repair(item):
            sid, msg = item
            prev = (ctx.job / "scenes" / f"{sid}.py").read_text()
            write_scene(ctx, by_id[sid], repair=f"PREVIOUS CODE:\n{prev}\n\n{msg}")

        parallel(repair, bad.items())
        todo = list(bad)
    broken = [sid for sid, msg in bad.items() if msg.startswith("RENDER ERROR")]
    if free and broken:
        for sid in broken:
            (ctx.job / "scenes" / f"{sid}.py").write_text(fallback_scene_code(by_id[sid]))
        reports, errors = render.run(ctx.job, "preview", workers=RENDER_WORKERS, only=broken)
        fallback = [r.scene_id for r in reports]
        for sid in fallback:
            bad.pop(sid, None)
            log[sid] = [{"scene_id": sid, "severity": "minor", "problem": "generated scene never rendered; replaced by fallback scene"}]
    (ctx.job / "render" / "preview" / "qa.json").write_text(json.dumps(
        {"issues": log, "vision_calls": vision_used, "unresolved": list(bad), "fallback_scenes": fallback},
        ensure_ascii=False, indent=1))


def stage_final_render(ctx):
    _, errors = render.run(ctx.job, "final", workers=RENDER_WORKERS)
    if errors:
        sid, err = next(iter(errors.items()))
        tail = "\n".join(err.strip().splitlines()[-12:])
        raise RuntimeError(
            f"final render failed for scenes {list(errors)} "
            f"(full stderr in render/final/render_report.json); {sid} stderr tail:\n{tail}"
        )


def stage_compose(ctx):
    compose.run(ctx.job)


def stage_validate(ctx):
    sb = Storyboard.model_validate_json((ctx.job / "storyboard.json").read_text())
    fs = FactSheet.model_validate_json((ctx.job / "facts.json").read_text())
    nar = json.loads((ctx.job / "narration.json").read_text())
    checks = validate_storyboard(sb, ctx.preset.style, fs)
    numeric = {ln.line_id for ln in sb.all_lines() if re.search(r"\d", ln.subtitle)}
    weak = [
        k
        for k, v in nar["lines"].items()
        if v["asr_similarity"] < (0.65 if k in numeric else 0.85)
    ]
    checks.append(
        Check(
            name="narration_intelligible",
            passed=not weak,
            detail=f"low ASR similarity {weak}" if weak else "",
        )
    )
    rr = json.loads((ctx.job / "render" / "final" / "render_report.json").read_text())
    over = [s["scene_id"] for s in rr["scenes"] if s["overrun_sec"] > 0.3]
    checks.append(
        Check(name="no_overrun", passed=not over, detail=str(over) if over else "")
    )
    qa = ctx.job / "render" / "preview" / "qa.json"
    qa_log = json.loads(qa.read_text()) if qa.exists() else {}
    unresolved = qa_log.get("unresolved", [])
    checks.append(
        Check(
            name="layout_qa",
            passed=not unresolved,
            detail=str(unresolved) if unresolved else "",
        )
    )
    if qa_log.get("fallback_scenes"):
        # Informational: narration, subtitles and claims are unchanged; only the visual is plain.
        checks.append(Check(name="fallback_scenes", passed=True,
                            detail=f"plain fallback visual (generated code never rendered): {qa_log['fallback_scenes']}"))
    if not ctx.keys.get(ctx.preset.models.visual_qa.provider):
        checks.append(
            Check(
                name="visual_review_executed",
                passed=os.getenv("SS_RENDER_MODE") == "trusted_golden",
                detail="skipped: no visual QA key",
            )
        )
    report = ValidationReport(checks=checks)
    choice = ctx.preset.models.judge
    if ctx.keys.get(choice.provider):
        timeline = json.loads((ctx.job / "out" / "claims_timeline.json").read_text())
        onscreen = {
            s.scene_id: json.loads(
                (ctx.job / "render" / f"report_{s.scene_id}.json").read_text()
            )["onscreen_text"]
            for s in sb.scenes
        }
        s, u = prompting.judge(timeline, onscreen, fs)
        llm = ctx.llm("validate", choice)
        text, usage = llm.complete(s, u, max_tokens=6000, **guided_kwargs(llm, JudgeReply, 60))
        ctx.charge("validate", choice, usage)
        out = first_json(text)
        report.claim_verdicts = [
            ClaimVerdict.model_validate(v) for v in out.get("claim_verdicts", [])
        ]
        bad = [
            v.line_id
            for v in report.claim_verdicts
            if v.verdict in ("unsupported", "contradicted", "overgeneralized")
        ]
        report.checks.append(
            Check(
                name="claims_judged",
                passed=not bad
                and {v.line_id for v in report.claim_verdicts}
                == {ln.line_id for ln in sb.all_lines()}
                and not out.get("onscreen_issues"),
                detail=f"lines {bad}; onscreen {out.get('onscreen_issues')}",
            )
        )
    else:
        report.checks.append(
            Check(
                name="claims_judged",
                passed=os.getenv("SS_RENDER_MODE") == "trusted_golden",
                detail="skipped: no judge key; golden regression only, not scientific validation",
            )
        )
    (ctx.job / "out" / "validation.json").write_text(report.model_dump_json(indent=1))
    ctx.state.status = "published" if report.passed else "needs_review"


def run(job: Path, keys: dict | None = None, on_progress=print, until: str | None = None):
    """Run stages in order. `until` stops after the named stage (used for cheap partial probes)."""
    from .diagnostics import failure_report, write_failure, clear_failure

    if until is not None and until not in dict(STAGES):
        raise ValueError(f"unknown stage {until}")
    ctx = Ctx(job, keys or {}, on_progress)
    ctx.state.status, progress = "running", 0.0
    ctx.state.error = None
    clear_failure(job)
    stopped_early = False
    try:
        for name, weight in STAGES:
            if stopped_early:
                break
            stopped_early = name == until
            if (job / "cancel.requested").exists():
                ctx.state.status = "cancelled"
                break
            if done(ctx, name):
                progress += weight
                continue
            ctx.state.stage = name
            ctx.save()
            on_progress(
                {
                    "job_id": ctx.state.job_id,
                    "stage": name,
                    "progress": round(progress, 2),
                    "status": "running",
                }
            )
            t0 = time.time()
            globals()[f"stage_{name}"](ctx)
            progress += weight
            ctx.state.progress = round(progress, 2)
            on_progress(
                {
                    "job_id": ctx.state.job_id,
                    "stage": name,
                    "progress": ctx.state.progress,
                    "sec": round(time.time() - t0, 1),
                }
            )
        if ctx.state.status == "running" and until is not None and until != STAGES[-1][0]:
            # Partial probe: artifacts kept for inspection; no validation.json, so it can never be published.
            ctx.state.status = "needs_review"
        elif ctx.state.status == "running":
            report_path = job / "out/validation.json"
            report = (
                ValidationReport.model_validate_json(report_path.read_text())
                if report_path.exists()
                else None
            )
            ctx.state.status = (
                "published" if report and report.passed else "needs_review"
            )
    except Exception as e:
        report = failure_report(ctx.state.stage, e, secrets=ctx.keys.values())
        write_failure(job, report)
        message = f"{ctx.state.stage}: {report['message']}"
        if report["hint"]:
            message += f" [{report['category']}] {report['hint']}"
        ctx.state.status, ctx.state.error = "failed", message
    ctx.state.progress = round(progress, 2)
    ctx.save()
    on_progress(
        {
            "job_id": ctx.state.job_id,
            "status": ctx.state.status,
            "error": ctx.state.error,
            "est_cost_usd": round(sum(u.est_cost_usd for u in ctx.state.usage), 4),
        }
    )
    return ctx.state


if __name__ == "__main__":
    run(Path(sys.argv[1]))
