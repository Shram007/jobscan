#!/usr/bin/env python3
"""Score a job description against the base resume that would be sent for it.

Pure scoring, no network. score_matches.py does the fetching, caching and storage.

  score = 60% skills coverage + 20% title fit + 20% experience fit   (0-100)

Skills coverage: the share of the skills the JD names (weighted: required lines
count 1.0, "preferred / nice to have" lines 0.5, generic tools 0.4) that the
base resume also names. Title fit: how close the title is to the roles being
targeted (AI/ML, backend, full stack, SWE). Experience fit: the smallest
"N+ years" in the JD's requirement lines, against an MS May 2025 grad.

The base resume is the one apply_pack.pick_resume would hand over: bigtech.json
for referral/big-tech companies, startup.json for everything else (both in
resume-tailor/base/). A company-specific tailored PDF is not used for scoring.

When there is no usable JD text (JS-only career sites such as Meta, Salesforce,
Oracle, ByteDance), the score is an estimate from title alone with skills held
at a neutral value. Estimates are marked est=True and are capped below 70 by
construction, so they never pass as a confirmed high match.

  python resume_match.py --selftest
"""
import hashlib
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
BASE_DIR = os.path.join(ROOT, "resume-tailor", "base")

W_SKILLS, W_TITLE, W_EXP = 0.60, 0.20, 0.20
NEUTRAL_SKILLS = 0.45      # used when there is no JD text: keeps estimates under 70
MIN_JD_SKILL_WEIGHT = 2.0  # below this the JD names too few skills to judge coverage
PRIOR_WEIGHT = 2.0         # coverage is shrunk toward 0.5 by this much pseudo-weight, so
                           # "3 of 3 skills" is not scored like "12 of 12"
ALT_LINE = re.compile(r"one of|such as|e\.g\.|\bor\b|and/or|any (?:modern |major )?(?:programming )?language|equivalent|similar")
HEADINGS = re.compile(r"(?i)(basic qualifications|minimum qualifications|preferred qualifications|"
                      r"nice[- ]to[- ]haves?|bonus points|requirements:|qualifications:|what you(?:'|\u2019)?ll need|"
                      r"what we(?:'|\u2019)?re looking for|about the role|responsibilities:|what you(?:'|\u2019)?ll do)")

# canonical skill -> (weight, regex). Regexes run on lowercased text.
_B = r"(?<![a-z0-9+#])"
_E = r"(?![a-z0-9+#])"
SKILLS = {
    # languages
    "python": (1.0, r"python"),
    "typescript": (1.0, r"typescript|\bts\b(?= |,|/)"),
    "javascript": (1.0, r"javascript|\bjs\b|node\.?js|nodejs"),
    "java": (1.0, r"java(?!script)"),
    "go": (1.0, r"golang|\bgo\b(?= ?(?:,|/|and|or|\)|lang))"),
    "rust": (1.0, r"rust"),
    "c++": (1.0, r"c\+\+|cpp"),
    "c#": (1.0, r"c#|\.net"),
    "scala": (1.0, r"scala"),
    "kotlin": (1.0, r"kotlin"),
    "ruby": (1.0, r"ruby|rails"),
    "php": (1.0, r"php"),
    "swift": (1.0, r"swift(?!ui)"),
    "sql": (1.0, r"sql|postgres(?:ql)?|mysql|mariadb|sqlite"),
    # backend / web
    "fastapi": (1.0, r"fastapi"),
    "django": (1.0, r"django"),
    "flask": (1.0, r"flask"),
    "node.js": (1.0, r"node\.?js|nodejs|express\.?js"),
    "react": (1.0, r"react(?:\.?js)?(?! native)"),
    "next.js": (0.8, r"next\.?js"),
    "vue": (1.0, r"vue(?:\.?js)?"),
    "angular": (1.0, r"angular"),
    "graphql": (0.8, r"graphql"),
    "rest apis": (0.8, r"rest(?:ful)?(?: ?apis?| services| endpoints)|apis?(?: design| development)"),
    "microservices": (0.8, r"micro-?services"),
    "distributed systems": (1.0, r"distributed systems?"),
    "postgresql": (0.8, r"postgres(?:ql)?"),
    "redis": (0.8, r"redis"),
    "mongodb": (0.8, r"mongo(?:db)?"),
    "kafka": (0.8, r"kafka"),
    "elasticsearch": (0.6, r"elastic ?search|opensearch"),
    # cloud / infra
    "aws": (1.0, r"aws|amazon web services"),
    "gcp": (1.0, r"gcp|google cloud"),
    "azure": (1.0, r"azure"),
    "docker": (0.8, r"docker|containeri[sz]ation|containerized"),
    "kubernetes": (0.8, r"kubernetes|k8s"),
    "terraform": (0.8, r"terraform|infrastructure as code"),
    "ci/cd": (0.6, r"ci ?/ ?cd|continuous (?:integration|delivery|deployment)|github actions"),
    "linux": (0.4, r"linux|unix"),
    "git": (0.4, r"git(?!hub actions)"),
    "observability": (0.6, r"observability|monitoring|tracing|prometheus|grafana|datadog|opentelemetry"),
    # ai / ml
    "llm": (1.0, r"llms?|large language models?|gpt|claude|gemini|foundation models?"),
    "rag": (1.0, r"rag|retrieval[- ]augmented|retrieval"),
    "agents": (1.0, r"agentic|multi-agent|(?:ai|llm|autonomous|coding) agents?|agents? (?:framework|workflows?|systems?|orchestration)|tool[- ]?(?:use|calling)|function calling"),
    "langchain": (0.8, r"langchain|llamaindex|langgraph"),
    "vector db": (0.8, r"vector (?:db|database|store|search)|faiss|pinecone|weaviate|pgvector|embeddings?"),
    "prompt engineering": (0.6, r"prompt(?:ing| engineering| design)"),
    "evals": (0.8, r"evals?|evaluation (?:harness|framework|pipelines?)|llm evaluation"),
    "mcp": (0.8, r"mcp|model context protocol"),
    "machine learning": (1.0, r"machine learning|\bml\b"),
    "deep learning": (0.8, r"deep learning|neural networks?"),
    "pytorch": (0.8, r"pytorch|torch"),
    "tensorflow": (0.8, r"tensorflow|keras"),
    "nlp": (0.8, r"nlp|natural language processing"),
    "computer vision": (0.8, r"computer vision|\bcv\b|image (?:recognition|processing)"),
    "fine-tuning": (0.8, r"fine-?tun(?:e|ing)|rlhf|lora"),
    "mlops": (0.8, r"mlops|model (?:serving|deployment)|inference (?:serving|optimization)"),
    "data pipelines": (0.6, r"data pipelines?|etl|airflow|spark|dbt"),
    "voice ai": (0.6, r"speech recognition|speech-to-text|text-to-speech|voice (?:ai|agents?|assistants?|ordering)|\basr\b|\btts\b"),
    # practice
    "testing": (0.4, r"unit tests?|testing|pytest|jest|test-driven"),
    "system design": (0.6, r"system design|high[- ]availability|large[- ]scale (?:systems|services|distributed)"),
}
_SKILL_RX = {k: re.compile(_B + "(?:" + rx + ")" + _E) for k, (_, rx) in SKILLS.items()}

PREFERRED_HEAD = re.compile(r"\b(preferred|nice[- ]to[- ]have|bonus|plus if|is a plus|extra credit|desired|preferred qualifications)\b")
REQUIRED_HEAD = re.compile(r"\b(requirements?|required|qualifications|what you(?:'|’)?ll need|what we(?:'|’)?re looking for|"
                           r"you have|you bring|must have|minimum qualifications|basic qualifications|about you|who you are)\b")

TITLE_TIERS = [
    (1.0, r"ai engineer|applied ai|ml engineer|machine learning engineer|llm|genai|generative ai|forward[- ]deployed|"
          r"full[- ]?stack|back[- ]?end|founding engineer|software (?:development )?engineer|software developer|product engineer|"
          r"new grad|university grad|college grad|early career|entry[- ]level|\bsde\b|\bswe\b|amts|member of technical staff|\bmts\b"),
    (0.75, r"platform|infrastructure|data engineer|site reliability|\bsre\b|api engineer|integration engineer|"
           r"solutions engineer|front[- ]?end|production engineer|nlp engineer|mlops|research engineer"),
    (0.5, r"engineer|developer"),
]
TITLE_PENALTY = re.compile(r"research scientist|scientist|phd|\bii\b|\biii\b|level 3|\bl5\b|\be5\b")
NEW_GRAD = re.compile(r"new grad|new graduate|recent grad|university grad|college grad|early career|entry[- ]level|graduate \(|20(?:26|27) start")
YOE_RX = re.compile(r"(\d{1,2})\s*\+?\s*(?:-|to|–)?\s*(?:\d{1,2}\s*)?\+?\s*(?:years?|yrs?)")


def strip_md(s):
    return re.sub(r"\*\*|__", "", s or "")


def _flatten(o, out):
    if isinstance(o, str):
        out.append(strip_md(o))
    elif isinstance(o, list):
        for x in o:
            _flatten(x, out)
    elif isinstance(o, dict):
        for k, v in o.items():
            if k.startswith("_") or k in ("contact", "links", "url", "name", "dates"):
                continue
            _flatten(v, out)


def load_base(variant, base_dir=BASE_DIR):
    """(text, sha1) of resume-tailor/base/<variant>.json."""
    with open(os.path.join(base_dir, variant + ".json"), encoding="utf-8") as f:
        raw = f.read()
    parts = []
    _flatten(json.loads(raw), parts)
    return "\n".join(parts), hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def skills_in(text):
    t = (text or "").lower()
    return {k for k, rx in _SKILL_RX.items() if rx.search(t)}


def _lines(jd):
    """JD lines with known headings forced onto their own line. Page-text scrapes
    often run a whole posting together, which would hide section boundaries."""
    return HEADINGS.sub(lambda m: "\n" + m.group(1) + "\n", jd or "").lower().splitlines()


def jd_requirements(jd):
    """List of (skills frozenset, weight) requirements. A line that offers
    alternatives ("Java, C++ or Python", "one of ...") is ONE requirement met by any
    of its skills, so a resume with Python is not marked down for lacking Java and C#."""
    reqs, mode = [], "body"
    for line in _lines(jd):
        s = line.strip()
        if not s:
            continue
        short = len(s) < 70
        if short and PREFERRED_HEAD.search(s):
            mode = "preferred"
        elif short and REQUIRED_HEAD.search(s):
            mode = "required"
        lw = 0.5 if (mode == "preferred" or PREFERRED_HEAD.search(s)) else 1.0
        found = [k for k, rx in _SKILL_RX.items() if rx.search(s)]
        if not found:
            continue
        if len(found) > 1 and ALT_LINE.search(s):
            reqs.append((frozenset(found), max(SKILLS[k][0] for k in found) * lw))
        else:
            reqs.extend((frozenset([k]), SKILLS[k][0] * lw) for k in found)
    # one entry per distinct requirement, strongest weight wins
    best = {}
    for ks, w in reqs:
        if w > best.get(ks, 0):
            best[ks] = w
    # a single skill already required on its own makes groups containing it redundant
    singles = {next(iter(k)) for k in best if len(k) == 1}
    return [(k, w) for k, w in best.items() if len(k) == 1 or not (k & singles)]


def jd_skill_weights(jd):
    """{skill: weight} for the JD, preferred-section lines count half."""
    out, mode = {}, "body"
    for line in _lines(jd):
        s = line.strip()
        if not s:
            continue
        short = len(s) < 70
        if short and PREFERRED_HEAD.search(s):
            mode = "preferred"
        elif short and REQUIRED_HEAD.search(s):
            mode = "required"
        lw = 0.5 if (mode == "preferred" or PREFERRED_HEAD.search(s)) else 1.0
        for k, rx in _SKILL_RX.items():
            if rx.search(s):
                w = SKILLS[k][0] * lw
                if w > out.get(k, 0):
                    out[k] = w
    return out


def min_yoe(jd):
    """Smallest 'N years' figure on an experience line outside preferred sections, or None."""
    best, mode = None, "body"
    for line in _lines(jd):
        s = line.strip()
        if len(s) < 70 and PREFERRED_HEAD.search(s):
            mode = "preferred"
        elif len(s) < 70 and REQUIRED_HEAD.search(s):
            mode = "required"
        if mode == "preferred" or PREFERRED_HEAD.search(s) or "experience" not in s:
            continue
        for m in YOE_RX.finditer(s):
            n = int(m.group(1))
            if 0 < n <= 15 and (best is None or n < best):
                best = n
    return best


def title_fit(title):
    t = (title or "").lower()
    fit = 0.3
    for v, rx in TITLE_TIERS:
        if re.search(rx, t):
            fit = v
            break
    if TITLE_PENALTY.search(t):
        fit = max(0.2, fit - 0.25)
    return fit


def exp_fit(yoe, newgrad):
    if newgrad:
        return 1.0
    if yoe is None:
        return 0.8
    return {0: 1.0, 1: 1.0, 2: 0.95, 3: 0.8, 4: 0.55, 5: 0.35}.get(yoe, 0.1)


def score(title, jd, resume_text, resume_skills=None):
    """Return dict(score, est, matched, missing, yoe, skills_cov). Pure."""
    have = resume_skills if resume_skills is not None else skills_in(resume_text)
    jd = jd or ""
    reqs = jd_requirements(jd)
    total = sum(w for _k, w in reqs)
    est = total < MIN_JD_SKILL_WEIGHT
    reqs.sort(key=lambda r: -r[1])
    matched, missing = [], []
    for ks, _w in reqs:
        hit = sorted(ks & have)
        if hit:
            matched.extend(x for x in hit if x not in matched)
        else:
            label = " / ".join(sorted(ks)) if len(ks) > 1 else next(iter(ks))
            if label not in missing:
                missing.append(label)
    if est:
        cov = NEUTRAL_SKILLS
    else:
        got = sum(w for ks, w in reqs if ks & have)
        cov = (got + 0.5 * PRIOR_WEIGHT) / (total + PRIOR_WEIGHT)
    yoe = None if est else min_yoe(jd)
    newgrad = bool(NEW_GRAD.search((title or "").lower()) or (not est and NEW_GRAD.search(jd.lower()[:4000])))
    tf, ef = title_fit(title), exp_fit(yoe, newgrad)
    s = round(100 * (W_SKILLS * cov + W_TITLE * tf + W_EXP * ef))
    return {"score": s, "est": est, "matched": matched, "missing": missing, "yoe": yoe,
            "skillsCov": round(cov, 2), "titleFit": tf, "expFit": ef}


def _selftest():
    fails, ran = [], [0]

    def check(name, got, want):
        ran[0] += 1
        if got != want:
            fails.append("%s: got %r want %r" % (name, got, want))

    resume = "Python FastAPI React TypeScript PostgreSQL AWS Docker LangChain RAG LLM agents"
    have = skills_in(resume)
    check("resume skills found", {"python", "fastapi", "react", "typescript", "sql", "aws", "docker", "rag", "llm"} <= have, True)
    check("java is not javascript", "java" in skills_in("we use javascript"), False)
    check("go needs context", "go" in skills_in("ready to go above"), False)
    check("go with list context", "go" in skills_in("python, go, rust"), True)
    good = "Requirements\n- 1+ years of experience with Python and FastAPI\n- React, TypeScript\n- AWS, Docker, PostgreSQL\n- LLMs and RAG"
    bad = "Requirements\n- 8+ years of experience in Java and Scala\n- Kafka, Spark, Kubernetes\n- C++ and Go, gRPC"
    g = score("Software Engineer", good, resume, have)
    b = score("Software Engineer", bad, resume, have)
    check("good jd scores high", g["score"] >= 85, True)
    check("bad jd scores low", b["score"] <= 40, True)
    check("good not estimate", g["est"], False)
    check("yoe parsed", g["yoe"], 1)
    check("yoe min across lines", min_yoe("Qualifications\n- 5+ years of experience\n- 3 years experience with Python"), 3)
    check("preferred yoe ignored", min_yoe("Requirements\n- experience with Python\nPreferred qualifications\n- 7+ years of experience"), None)
    w = jd_skill_weights("Requirements\n- Python\nNice to have\n- Rust")
    check("preferred half weight", (w.get("python"), w.get("rust")), (1.0, 0.5))
    alt = score("Software Engineer", "Basic qualifications\n- Experience with at least one of Java, C++, C# or Python\n- AWS and Docker\n- React", resume, have)
    check("alternatives met by any one", "java / c# / c++ / python" in " ".join(alt["missing"]) or "java" in alt["missing"], False)
    run_on = score("SDE", "Basic qualifications - 3+ years of professional software development experience - Python, React, AWS, Docker Preferred qualifications - 8+ years of experience - Scala", resume, have)
    check("run-on page text split at headings", run_on["yoe"], 3)
    few = score("Software Engineer", "Requirements\n- Python\n- React\n- AWS", resume, have)
    check("three of three is not a perfect score", few["score"] < g["score"], True)
    check("voice is not voice ai", "voice ai" in skills_in("you will have a voice in decisions"), False)
    check("real estate agents are not ai agents", "agents" in skills_in("support real estate agents"), False)
    e = score("Software Engineer", "", resume, have)
    check("no jd is estimate", e["est"], True)
    check("estimate stays under 70", e["score"] < 70, True)
    check("estimate under 70 even for new grad", score("Software Engineer, New Grad", "", resume, have)["score"] < 70, True)
    check("new grad title full exp", score("New Grad Software Engineer", bad, resume, have)["expFit"], 1.0)
    check("title tiers", (title_fit("AI Engineer"), title_fit("Platform Engineer"), title_fit("Sales Manager")), (1.0, 0.75, 0.3))
    check("scientist penalised", title_fit("Research Scientist") < title_fit("Research Engineer"), True)
    check("deterministic", score("AI Engineer", good, resume, have), score("AI Engineer", good, resume, have))
    check("matched ordered by weight", g["matched"][0] in ("python", "fastapi", "react", "typescript", "aws", "sql", "llm", "rag"), True)
    for v in ("startup", "bigtech"):
        try:
            txt, h = load_base(v)
            check("base %s loads with skills" % v, len(skills_in(txt)) >= 10, True)
        except OSError:
            pass  # tests run without the private base resumes
    if fails:
        print("SELFTEST FAILED (%d):" % len(fails))
        for f in fails:
            print("  " + f)
        return 1
    print("SELFTEST PASSED (all %d checks)" % ran[0])
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(_selftest())
    print(__doc__)
