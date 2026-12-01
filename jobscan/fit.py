#!/usr/bin/env python3
"""Job-description fit score: how well a posting's text matches the candidate's skills.

The match grade (Strong / Good / Partial) used to come from the title alone, so
"Software Engineer" at a Go/Kubernetes shop and at a Python/LLM shop graded the
same. This scores the description against the skills in the candidate's own
profile files, so the grade can say "apply today" rather than "title looks fine".

  fit (0-100) = skill coverage  (JD skills the candidate has, out of JD skills found)  60
              + experience       (minimum years the posting asks for)                   25
              + level signals    (new grad / entry level vs senior language)           15

Stdlib only, deterministic, no network in score(). Skills come from a fixed
vocabulary below (tech terms with aliases), so nothing personal lives in code: the
candidate side is read at run time from the files in profile.json > "skills_files"
(default profile/CV.md). If none exist, fit is disabled and every caller carries on
exactly as before (score() returns None).

Never a screening rule. Fit only grades and ranks roles the canonical filters have
already kept; it never drops a posting.

  python fit.py --job-url URL               fetch one JD and print its fit
  python fit.py --backfill --data ../job-dashboard-data.json [--limit N] [--dry-run]
  python fit.py --selftest
"""
import argparse
import datetime as dt
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

# canonical name -> aliases (lowercase regex fragments, matched on word boundaries)
VOCAB = {
    "Python": ["python"], "TypeScript": ["typescript", "ts"], "JavaScript": ["javascript", "js", "ecmascript"],
    "Java": ["java"], "Go": ["golang", "go"], "Rust": ["rust"], "C++": [r"c\+\+", "cpp"], "C#": [r"c#", r"\.net", "dotnet"],
    "C": ["c"], "Scala": ["scala"], "Kotlin": ["kotlin"], "Swift": ["swift"], "Ruby": ["ruby", "rails"],
    "PHP": ["php"], "Elixir": ["elixir"], "SQL": ["sql"], "Bash": ["bash", "shell scripting"],
    "React": ["react", "react\\.js", "reactjs"], "Next.js": [r"next\.js", "nextjs"], "Vue": ["vue", r"vue\.js"],
    "Angular": ["angular"], "Svelte": ["svelte"], "Node.js": [r"node\.js", "nodejs", "node"],
    "Tailwind": ["tailwind"], "GraphQL": ["graphql"], "REST": ["rest", "restful", "rest apis?"], "gRPC": ["grpc"],
    "FastAPI": ["fastapi"], "Django": ["django"], "Flask": ["flask"], "Spring": ["spring boot", "spring"],
    "Express": ["express", r"express\.js"],
    "PostgreSQL": ["postgres", "postgresql"], "MySQL": ["mysql", "mariadb"], "Redis": ["redis"],
    "MongoDB": ["mongodb", "mongo"], "DynamoDB": ["dynamodb"], "Cassandra": ["cassandra"],
    "Elasticsearch": ["elasticsearch", "opensearch"], "Snowflake": ["snowflake"], "BigQuery": ["bigquery"],
    "Kafka": ["kafka"], "Spark": ["spark", "pyspark"], "Airflow": ["airflow"], "dbt": ["dbt"],
    "AWS": ["aws", "amazon web services"], "GCP": ["gcp", "google cloud"], "Azure": ["azure"],
    "Docker": ["docker", "containers?"], "Kubernetes": ["kubernetes", "k8s"], "Terraform": ["terraform"],
    "CI/CD": ["ci/cd", "ci cd", "continuous integration", "github actions"], "Linux": ["linux", "unix"],
    "Git": ["git"],
    "Machine Learning": ["machine learning", "ml"], "Deep Learning": ["deep learning"],
    "PyTorch": ["pytorch", "torch"], "TensorFlow": ["tensorflow"], "scikit-learn": ["scikit-learn", "sklearn"],
    "LLM": ["llms?", "large language models?"], "RAG": ["rag", "retrieval[- ]augmented"],
    "LangChain": ["langchain"], "Vector databases": ["vector (databases?|stores?|search)", "faiss", "pinecone", "weaviate", "pgvector"],
    "Prompt engineering": ["prompt engineering", "prompting"], "Agents": ["ai agents?", "agentic", "agents?"],
    "Evaluation": ["evals?", "llm evaluation", "model evaluation"], "NLP": ["nlp", "natural language processing"],
    "Computer vision": ["computer vision"], "MLOps": ["mlops", "model serving", "model deployment"],
    "MCP": ["mcp", "model context protocol"], "Fine-tuning": ["fine[- ]tuning", "finetuning", "rlhf", "lora"],
    "Distributed systems": ["distributed systems?"], "Microservices": ["microservices?"],
    "System design": ["system design", "systems design"], "Data structures": ["data structures", "algorithms"],
    "Concurrency": ["concurrency", "multithreading", "multi-threading"], "Observability": ["observability", "monitoring", "prometheus", "grafana", "datadog"],
    "Security": ["application security", "appsec", "oauth", "authentication"],
    "iOS": ["ios"], "Android": ["android"], "Embedded": ["embedded (systems?|software|linux|c)", "firmware", "rtos"],
    "Salesforce": ["salesforce", "apex"], "SAP": ["sap"], "Blockchain": ["blockchain", "solidity", "web3"],
}

# Short aliases that are also English words or letters: only counted when written
# in their usual technical casing, so "go to market" or "a C-suite" is not a skill.
CASE_SENSITIVE = {"go": r"\bGo\b", "c": r"(?<![A-Za-z+#])C(?![A-Za-z+#-])", "ts": r"\bTS\b", "js": r"\bJS\b",
                  "ml": r"\bML\b", "rag": r"\bRAG\b", "mcp": r"\bMCP\b", "rest": r"\bREST\b", "node": r"\bNode\b",
                  "express": r"\bExpress\b", "spring": r"\bSpring\b", "swift": r"\bSwift\b", "rust": r"\bRust\b",
                  "agents?": r"\b[Aa]gents?\b(?=[^.]{0,40}\b(LLM|AI|tool|autonomous|framework)s?\b)",
                  "containers?": r"\bcontainers?\b(?=[^.]{0,30}\b(docker|kubernetes|orchestration|ized)\b)",
                  "sap": r"\bSAP\b", "torch": r"\btorch\b(?=[^.]{0,20}\b(model|tensor|nn)\b)",
                  "prompting": r"\bprompting\b(?=[^.]{0,30}\b(LLM|model|AI)s?\b)",
                  "monitoring": r"\bmonitoring\b(?=[^.]{0,40}\b(metrics|alert|system|service|production)s?\b)",
                  "authentication": r"\bauthentication\b(?=[^.]{0,40}\b(oauth|sso|jwt|system|service)s?\b)"}

_PATTERNS = None


def _compiled():
    global _PATTERNS
    if _PATTERNS is None:
        pats = {}
        for name, aliases in VOCAB.items():
            parts = []
            for a in aliases:
                if a in CASE_SENSITIVE:
                    parts.append("(?-i:%s)" % CASE_SENSITIVE[a])
                else:
                    parts.append(r"(?<![A-Za-z0-9])(?:%s)(?![A-Za-z0-9])" % a)
            pats[name] = re.compile("|".join(parts), re.I)
        _PATTERNS = pats
    return _PATTERNS


def skills_in(text):
    """Set of canonical skill names mentioned in text."""
    text = text or ""
    return {name for name, p in _compiled().items() if p.search(text)}


YOE_RE = re.compile(r"(\d{1,2})\s*(?:\+|-\s*\d{1,2}|to\s*\d{1,2})?\s*\+?\s*(?:years?|yrs?)\b"
                    r"(?:\s+of)?(?:\s+\w+){0,4}?\s+(?:experience|industry|professional|software|engineering|development)", re.I)
PREFERRED_RE = re.compile(r"preferred|nice to have|bonus|plus if|ideally", re.I)


def min_years(text):
    """Smallest 'N years ... experience' in the required part of the posting, or None.
    Text after a 'preferred / nice to have' heading is ignored, same rule as the
    canonical seniority filter (preferred quals inflate the number)."""
    text = text or ""
    m = PREFERRED_RE.search(text)
    required = text[:m.start()] if m and m.start() > 200 else text
    vals = [int(x) for x in YOE_RE.findall(required) if 0 < int(x) <= 20]
    return min(vals) if vals else None


JUNIOR_RE = re.compile(r"new grad|new graduate|recent grad|entry[- ]level|early[- ]career|university grad|"
                       r"college grad|junior|0-2 years|0 to 2 years", re.I)
SENIOR_RE = re.compile(r"\bsenior\b|\bstaff\b|\bprincipal\b|\blead (?:engineer|developer)\b|tech lead|mentor (?:junior|other)", re.I)


def score(text, have, title=""):
    """Return {"fit": int 0-100, "missing": [...], "matched": [...], "yoe": int|None, "note": str}
    or None when there is no candidate profile or no usable text. Pure."""
    if not have or not text or len(text) < 200:
        return None
    jd = skills_in(text)
    matched = sorted(jd & have)
    missing = sorted(jd - have)
    # Smoothed so a JD naming only two tools the candidate has does not read as a
    # perfect match: (matched + 1.5) / (found + 3). No tools named at all -> 0.5.
    coverage = (len(matched) + 1.5) / (len(jd) + 3.0)
    pts = 60 * coverage

    yoe = min_years(text)
    if yoe is None or yoe <= 2:
        pts += 25
    elif yoe == 3:
        pts += 15
    elif yoe == 4:
        pts += 7

    level = 7.5
    if JUNIOR_RE.search(title or "") or JUNIOR_RE.search(text):
        level += 7.5
    if SENIOR_RE.search(title or ""):
        level -= 7.5
    pts += level

    fit = int(round(max(0, min(100, pts))))
    bits = []
    if missing:
        bits.append("missing: " + ", ".join(missing[:4]) + (" +%d" % (len(missing) - 4) if len(missing) > 4 else ""))
    if yoe is not None:
        bits.append("%d+ yrs" % yoe)
    return {"fit": fit, "missing": missing, "matched": matched, "yoe": yoe, "note": " · ".join(bits)}


GRADES = ("\U0001F7E1 Partial", "✅ Good", "\U0001F525 Strong")


def regrade(match, fit):
    """Title grade adjusted by fit. Strong needs fit >= 70 (or a Strong title with
    no fit known); a weak fit (< 40) drops one level. Unknown fit leaves it alone."""
    if fit is None:
        return match
    word = re.sub(r"[^a-z]", "", str(match or "").lower())
    idx = {"partial": 0, "good": 1, "strong": 2}.get(word, 0)
    if fit >= 70 and idx >= 1:
        idx = 2
    elif fit < 40:
        idx = max(0, idx - 1)
    elif idx == 2 and fit < 55:
        idx = 1
    return GRADES[idx]


def profile_skills(root=ROOT, profile=None):
    """Skill names found in the candidate's own files. Empty set if none exist."""
    try:
        import candidate
        p = candidate.load() if profile is None else profile
    except Exception:  # noqa: BLE001 -- fit is optional
        p = profile or {}
    files = p.get("skills_files") or ["profile/CV.md"]
    text = []
    for f in files:
        try:
            with open(os.path.join(root, f), encoding="utf-8", errors="replace") as fh:
                text.append(fh.read())
        except OSError:
            continue
    return skills_in("\n".join(text))


def annotate(job, text, have):
    """Stamp fit, fitNote and the regraded match onto a job dict in place. Returns the
    score dict, or None (job untouched) when fit cannot be computed."""
    s = score(text, have, job.get("title", ""))
    if s is None:
        return None
    job["fit"] = s["fit"]
    if s["note"]:
        job["fitNote"] = s["note"]
    if job.get("match"):
        job["match"] = regrade(job["match"], s["fit"])
    return s


# ── backfill: score roles already on the board ─────────────────────────────────

def backfill(data_path, limit=None, dry_run=False, max_age_days=45, workers=6, today=None, fetch=None, have=None):
    """Fetch the JD and stamp fit for board entries that have none. Only roles worth
    ranking: not applied, posted within max_age_days (or undated). Returns a report dict."""
    have = profile_skills() if have is None else have
    if not have:
        return {"scored": 0, "skipped": 0, "error": "no candidate skills found (profile.json > skills_files / profile/CV.md)"}
    if fetch is None:
        import apply_pack
        fetch = lambda u: apply_pack.fetch_jd(u)[0]  # noqa: E731
    today = today or dt.date.today()
    with open(data_path, encoding="utf-8") as f:
        entries = json.load(f)
    todo = []
    for e in entries:
        if "fit" in e or (e.get("status") or "pending") != "pending" or not e.get("url"):
            continue
        d = (e.get("postedDate") or "")[:10]
        if re.match(r"^\d{4}-\d{2}-\d{2}$", d) and (today - dt.date.fromisoformat(d)).days > max_age_days:
            continue
        todo.append(e)
    todo.sort(key=lambda e: (e.get("postedDate") or ""), reverse=True)
    if limit:
        todo = todo[:limit]

    def one(e):
        try:
            return e, fetch(e["url"])
        except Exception:  # noqa: BLE001
            return e, ""

    scored = skipped = 0
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for e, text in ex.map(one, todo):
            if annotate(e, text, have) is None:
                skipped += 1
            else:
                scored += 1
    if scored and not dry_run:
        import push
        push.save_data(data_path, entries)
    return {"scored": scored, "skipped": skipped, "candidates": len(todo)}


def _selftest():
    fails, ran = [], [0]

    def check(name, got, want):
        ran[0] += 1
        if got != want:
            fails.append("%s: got %r want %r" % (name, got, want))

    have = skills_in("Python, TypeScript, React, FastAPI, PostgreSQL, Redis, AWS, Docker, LLM, RAG, LangChain")
    check("profile skills parsed", {"Python", "React", "RAG", "AWS"} <= have, True)
    check("go needs Go casing", "Go" in skills_in("we go to market fast"), False)
    check("Go detected", "Go" in skills_in("Backend services in Go and Rust"), True)
    check("C not from C-suite", "C" in skills_in("report to the C-suite"), False)
    check("embedded needs a systems context", "Embedded" in skills_in("analytics embedded in every team"), False)
    check("C++ detected", "C++" in skills_in("Strong C++ skills"), True)
    check("javascript not java", "Java" in skills_in("JavaScript and TypeScript"), False)
    check("ML acronym", "Machine Learning" in skills_in("Experience with ML systems"), True)
    check("ml inside html is not ML", "Machine Learning" in skills_in("write semantic html"), False)

    pad = " We build developer tools for teams around the world and care about craft." * 4
    good = ("New grad Software Engineer. You will build APIs in Python with FastAPI and PostgreSQL, "
            "deploy on AWS with Docker, and ship LLM features with RAG." + pad)
    bad = ("Senior engineer. Requirements: 7+ years of professional experience with Java, Spring, Kafka, "
           "Kubernetes and Terraform. Mentor junior engineers." + pad)
    g, b = score(good, have, "Software Engineer, New Grad"), score(bad, have, "Senior Software Engineer")
    check("strong JD scores high", g["fit"] >= 80, True)
    check("weak JD scores low", b["fit"] <= 25, True)
    check("missing skills listed", "Kafka" in b["missing"], True)
    check("yoe parsed", b["yoe"], 7)
    check("note mentions years", "7+ yrs" in b["note"], True)
    check("no profile -> None", score(good, set()), None)
    check("short text -> None", score("Python", have), None)
    check("min_years ignores preferred", min_years("Requirements: 2+ years of experience in Python." + pad +
                                                   " Preferred: 8+ years of experience leading teams."), 2)
    check("min_years range takes low end", min_years("3-5 years of software experience required"), 3)
    check("min_years none", min_years("no numbers here"), None)
    check("score deterministic", score(good, have, "x"), score(good, have, "x"))

    S, G, P = GRADES[2], GRADES[1], GRADES[0]
    check("good + high fit -> strong", regrade(G, 80), S)
    check("strong + weak fit -> good", regrade(S, 30), G)
    check("strong + middling fit -> good", regrade(S, 50), G)
    check("strong + ok fit stays", regrade(S, 60), S)
    check("partial + high fit stays partial", regrade(P, 90), P)
    check("unknown fit unchanged", regrade(G, None), G)
    check("plain label handled", regrade("Good", 75), S)

    j = {"title": "Software Engineer", "match": G}
    annotate(j, good, have)
    check("annotate stamps fit", isinstance(j.get("fit"), int), True)
    check("annotate regrades", j["match"], S)
    j2 = {"title": "x", "match": G}
    check("annotate without text leaves job alone", (annotate(j2, "", have), j2), (None, {"title": "x", "match": G}))

    import tempfile
    d = tempfile.mkdtemp()
    path = os.path.join(d, "data.json")
    rows = [{"url": "https://a/1", "title": "SWE", "match": G, "postedDate": "2026-09-19"},
            {"url": "https://a/2", "title": "SWE", "match": G, "postedDate": "2026-06-01"},
            {"url": "https://a/3", "title": "SWE", "match": G, "fit": 50},
            {"url": "https://a/4", "title": "SWE", "match": G, "status": "applied"}]
    with open(path, "w", encoding="utf-8") as f:
        json.dump(rows, f)
    r = backfill(path, today=dt.date(2026, 9, 20), fetch=lambda u: good, have=have)
    check("backfill scores only eligible rows", (r["scored"], r["candidates"]), (1, 1))
    with open(path, encoding="utf-8") as f:
        out = json.load(f)
    check("backfill wrote fit", "fit" in out[0] and "fit" not in out[1], True)
    check("backfill without profile refuses", "error" in backfill(path, have=set()), True)

    if fails:
        print("SELFTEST FAILED (%d):" % len(fails))
        for f in fails:
            print("  " + f)
        return 1
    print("SELFTEST PASSED (all %d checks)" % ran[0])
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--job-url")
    ap.add_argument("--backfill", action="store_true")
    ap.add_argument("--data", default=os.path.join(ROOT, "job-dashboard-data.json"))
    ap.add_argument("--limit", type=int)
    ap.add_argument("--max-age-days", type=int, default=45)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return _selftest()
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError:
        pass
    if a.job_url:
        import apply_pack
        text, src, warns = apply_pack.fetch_jd(a.job_url)
        print(json.dumps(score(text, profile_skills()), indent=1) if text else "no JD text (%s)" % "; ".join(warns))
        return 0
    if a.backfill:
        import candidate
        r = backfill(a.data, a.limit, a.dry_run, a.max_age_days, today=candidate.local_today())
        print(json.dumps(r))
        return 1 if r.get("error") else 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
