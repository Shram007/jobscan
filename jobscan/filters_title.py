"""filters_title -- extracted from filters.py (TD-02).

Import via `filters`; this module is an implementation detail of that facade.
"""
import re


# --------------------------------------------------------------------------
# (B) TITLE FILTERS
# --------------------------------------------------------------------------
TITLE_POSITIVE = [
    "ai engineer", "ml engineer", "applied ai", "llm engineer", "genai",
    "generative ai", "nlp engineer", "mlops", "llmops",
    "machine learning engineer", "software engineer",
    "software development engineer", "backend engineer", "full stack engineer",
    "full-stack engineer", "fullstack engineer", "frontend engineer",
    "front-end engineer", "platform engineer", "infrastructure engineer",
    "api engineer", "forward deployed", "solutions engineer",
    "solutions architect", "integration engineer", "founding engineer",
    "applied research engineer", "new grad",
    "new graduate", "early career", "entry level", "entry-level",
    "university grad", "new college grad", "recent graduate", "college grad",
]
TITLE_NEGATIVE = [
    # Listed explicitly rather than relying on "staff " to catch it: a title
    # ending exactly in "Member of Technical Staff" has no trailing space, so
    # the "staff " entry misses it.
    "member of technical staff",
    "senior ", "sr. ", "sr ", "(sr)", "staff ", "staff+", "staff engineer",
    "principal engineer", "lead engineer", "tech lead", "head of", "director",
    "manager", "recruiter", "intern", "internship", "ios engineer",
    "android engineer", " php ", " ruby ", "embedded systems",
    "firmware engineer", "fpga", "asic", "blockchain", "web3", "crypto",
    "defi", "sap ", "oracle ebs", "mainframe", "cobol", "salesforce admin",
]
# Literal substring matching misses titles with an interposed word:
# "Full-Stack Product Engineer" does not contain "full-stack engineer", and was
# being dropped despite being a valid fit. These patterns allow up to two words
# between the stack term and "engineer". The NEGATIVE list still runs first, so
# "Senior Full-Stack Product Engineer" is still rejected.
# Word-boundary seniority rejects on the TITLE. The literal TITLE_NEGATIVE list
# only holds specific phrases ("lead engineer", "tech lead", "principal
# engineer"), so titles that put the seniority word somewhere else sailed
# through: "Lead ML Engineer", "Lead Software Engineer", "Principal Applied AI
# Engineer", "Lead Solutions Architect". A 2026-08-16 dashboard audit found 19
# such rows live. Matched word-wise so "Leading Edge" and "Leadership" behave.
#
# "leadership" IS included: Meta uses "Software Engineer (Technical Leadership)"
# for 12+ YOE principal roles.
TITLE_NEGATIVE_RE = [
    r"(?<![a-z])lead(?:s|er)?(?![a-z])",
    r"(?<![a-z])leadership(?![a-z])",
    r"(?<![a-z])principal(?![a-z])",
    r"(?<![a-z])senior(?![a-z])",
    r"(?<![a-z])sr\.?(?![a-z])",
    r"(?<![a-z])staff(?![a-z])",
    r"(?<![a-z])distinguished(?![a-z])",
    r"(?<![a-z])fellow(?![a-z])",
]
TITLE_POSITIVE_RE = [
    # Hyphen-tolerant deployment-engineer forms. TITLE_POSITIVE carries the
    # unhyphenated "forward deployed", so Vercel's "Forward-Deployed Engineer"
    # and LangChain's bare "Deployed Engineer" were both being dropped as
    # "title not in positive list". Kept per the candidate 2026-08-16; these are judged
    # on YOE instead, see STRICT_YOE_TITLE_RE below.
    r"forward[\s-]?deployed",
    r"\bdeployed\s+(?:\w+\s+){0,2}engineer",
    r"full[\s-]?stack\s+(?:\w+\s+){0,2}engineer",
    r"back[\s-]?end\s+(?:\w+\s+){0,2}engineer",
    r"front[\s-]?end\s+(?:\w+\s+){0,2}engineer",
    r"software\s+(?:\w+\s+){0,2}engineer",
    r"\bai\s+(?:\w+\s+){0,2}engineer",
    r"\bml\s+(?:\w+\s+){0,2}engineer",
    r"machine\s+learning\s+(?:\w+\s+){0,2}engineer",
    r"\bproduct\s+engineer",
    r"\bplatform\s+(?:\w+\s+){0,2}engineer",
]
# Titles triggering the new-college-grad Master's-eligibility gate.
NCG_TITLE_MARKERS = ["new college grad", "recent graduate", "college grad"]
# Degree language that CLOSES a role to a Master's holder.
NCG_REJECT_PATTERNS = [
    r"ph\.?d\.?\s+(?:is\s+)?required",
    r"must\s+(?:be\s+)?(?:currently\s+)?pursuing\s+a\s+bachelor",
    r"currently\s+enrolled\s+in\s+a\s+bachelor",
    r"must\s+be\s+an?\s+undergraduate",
    r"open\s+only\s+to\s+undergraduate",
    r"graduating\s+with\s+a\s+b\.?s\.?\s+in\s+20\d\d",
]
# Degree language that OPENS a role to a Master's holder. A BS-only requirement
# is NOT a rejection: an MS holder also holds a BS.
NCG_ACCEPT_PATTERNS = [
    r"\bm\.?s\.?\b", r"master", r"bs\s*/\s*ms", r"bs\s+or\s+ms",
    r"bachelor'?s?\s+or\s+higher", r"advanced\s+degree",
    r"\bb\.?s\.?\b", r"bachelor",
]
# Titles that dodge TITLE_NEGATIVE but often carry senior YOE.
SENIORITY_SIGNAL = [
    "architect", "leadership", "member of technical staff", "principal",
    "expert", "specialist",
    # Added 2026-08-16. "lead" and "senior" were absent, so a title like
    # "Lead Machine Learning Engineer" or "Senior/Lead AI Software Engineer"
    # never triggered the YOE check at all, regardless of what the posting
    # required. Two such roles reached the dashboard on 2026-08-16.
    "lead", "senior", "sr", "staff",
]
MAX_YOE = 3
# Matched on word boundaries, not as substrings. A bare "lead" substring would
# also fire on "leading", "leadership" and "team leader"; "sr" would fire inside
# any word containing those letters. Hyphens and slashes count as boundaries so
# "Senior/Lead" and "Sr.-Level" both match.
_SENIORITY_RE = re.compile(
    r"(?<![a-z])(%s)(?![a-z])" % "|".join(
        re.escape(s) for s in sorted(SENIORITY_SIGNAL, key=len, reverse=True)
    )
)
def title_has_seniority_signal(title):
    """True when the title carries a seniority marker, matched word-wise."""
    return bool(_SENIORITY_RE.search((title or "").lower()))
# Titles kept on merit but which are senior in practice far more often than the
# title admits. Forward-deployed and deployment-engineering roles are the clear
# case: Sixfold's "Forward Deployed Engineer" carries no seniority word at all,
# yet its description says "This is a senior role" twice. Rather than drop the
# whole category, force the YOE check to run on them even without a title
# signal. The candidate's instruction 2026-08-16: keep FDE roles, judge them on the
# text and the YOE stated.
STRICT_YOE_TITLE_RE = re.compile(
    r"forward[\s-]?deployed"
    r"|\bdeployed\s+(?:\w+\s+){0,2}engineer"
    r"|solutions?\s+architect"
)
# Broader than NCG_TITLE_MARKERS on purpose. That list is narrow because it
# gates the Master's degree check; widening it there would change unrelated
# behaviour. This one only decides whether to SKIP the forced YOE check, so an
# explicit early-career signal in the title should exempt the role.
EARLY_CAREER_MARKERS = [
    "new grad", "new graduate", "new college grad", "recent graduate",
    "college grad", "early career", "entry level", "entry-level",
    "university grad", "associate", "intern", " i)", " i,", " i ",
    # Added after the word-boundary seniority rule over-rejected two real
    # early-career roles on 2026-08-16:
    #   "Machine Learning Engineer Graduate - Lead Ads" (TikTok), where "Lead
    #     Ads" is a PRODUCT NAME, not a seniority level, and "Graduate" is the
    #     actual level. Bare "graduate" was not a marker; only the two-word
    #     forms were.
    #   "Forward Deployed Engineer Fellowship" (Moder), an early-career
    #     fellowship programme, not a Distinguished Fellow role.
    "graduate", "fellowship", "apprentice", "rotational", "residency",
    "campus", "student", "trainee", "junior",
]
def title_forces_yoe_check(title):
    """True when this title should get a YOE check regardless of seniority words.

    Returns False when the title already carries an explicit early-career
    marker, so a "Forward Deployed Engineer, New Grad" is not penalised.
    """
    t = (title or "").lower()
    if any(m in t for m in EARLY_CAREER_MARKERS):
        return False
    return bool(STRICT_YOE_TITLE_RE.search(t))
def title_reject(title):
    """Return a reject reason, or None. Negative list wins over positive."""
    t = " " + (title or "").lower().strip() + " "
    for neg in TITLE_NEGATIVE:
        if neg in t:
            return "title negative: %s" % neg.strip()
    # Word-boundary seniority pass. Runs after the literal list so the more
    # specific literal reason wins when both would match. An explicit
    # early-career marker in the title overrides: "Software Engineer, New Grad
    # (Leadership Development Program)" is an entry-level role.
    if not any(m in t for m in EARLY_CAREER_MARKERS):
        for pat in TITLE_NEGATIVE_RE:
            m = re.search(pat, t)
            if m:
                return "title negative (word): %s" % m.group(0).strip()
    for pos in TITLE_POSITIVE:
        if pos in t:
            return None
    for pat in TITLE_POSITIVE_RE:
        if re.search(pat, t):
            return None
    return "title not in positive list"
def ncg_gate(title, text):
    """New-college-grad Master's-eligibility gate.

    Returns (ok: bool, note: str). note is 'unverified' when the degree
    requirement could not be read, which per the rules is a KEEP plus a flag.
    """
    t = (title or "").lower()
    if not any(m in t for m in NCG_TITLE_MARKERS):
        return True, ""

    body = (text or "").lower()
    if not body.strip():
        return True, "degree requirement unverified"

    for pat in NCG_REJECT_PATTERNS:
        if re.search(pat, body):
            return False, "NCG closed to Master's holders: /%s/" % pat

    for pat in NCG_ACCEPT_PATTERNS:
        if re.search(pat, body):
            return True, ""

    return True, "degree requirement unverified"
def is_software_role(title):
    """Used to flag kept NCG roles that are not core software engineering."""
    t = (title or "").lower()
    core = [
        "software engineer", "software development engineer", "backend",
        "full stack", "full-stack", "fullstack", "frontend", "front-end",
        "ai engineer", "ml engineer", "machine learning engineer",
        "platform engineer", "infrastructure engineer", "api engineer",
        "founding engineer", "llm engineer",
    ]
    return any(c in t for c in core)
_MIN_HEADINGS = [
    "minimum qualifications", "basic qualifications", "minimum requirements",
    "required qualifications", "what you'll need", "requirements",
]
_PREF_HEADINGS = [
    "preferred qualifications", "preferred", "nice to have", "bonus points",
    "nice-to-have", "plus", "desired qualifications",
]
_YOE_PATTERNS = [
    r"(\d+)\s*\+?\s*(?:to|-|–)\s*(\d+)\s*\+?\s*years",
    r"(?:at least|minimum of|min\.?|minimum)\s*(\d+)\s*\+?\s*years",
    r"(\d+)\s*\+\s*years",
    r"(\d+)\s*years",
]
def _min_quals_scope(text):
    """Return the substring between the minimum and preferred headings.

    Scanning the whole posting sweeps up preferred quals, which are often 8 or
    10 years, and wrongly rejects genuine entry-level roles.
    """
    body = (text or "").lower()
    if not body:
        return ""
    start = -1
    for h in _MIN_HEADINGS:
        i = body.find(h)
        if i != -1 and (start == -1 or i < start):
            start = i
    if start == -1:
        return body
    end = len(body)
    for h in _PREF_HEADINGS:
        i = body.find(h, start + 1)
        if i != -1 and i < end:
            end = i
    return body[start:end]
def extract_yoe(text):
    """Lowest years-of-experience figure stated in the minimum-quals scope.

    Returns an int or None. Lowest, not highest: a req saying '2-5 years' has
    an entry bar of 2.
    """
    scope = _min_quals_scope(text)
    if not scope:
        return None
    found = []
    for pat in _YOE_PATTERNS:
        for m in re.finditer(pat, scope):
            groups = [g for g in m.groups() if g]
            if groups:
                try:
                    found.append(int(groups[0]))
                except ValueError:
                    pass
    found = [f for f in found if 0 <= f <= 30]
    return min(found) if found else None
def seniority_reject(title, text, strict=False):
    """Return a reject reason, or None.

    Applied to titles carrying a seniority signal, and to every posting when
    strict=True (used for Zoox, whose reqs skew 3-5+ YOE).
    """
    signalled = title_has_seniority_signal(title)
    if not (signalled or strict):
        return None
    yoe = extract_yoe(text)
    if yoe is None:
        return None
    if yoe > MAX_YOE:
        return "seniority: %d YOE stated (max %d)" % (yoe, MAX_YOE)
    return None
def match_grade(title):
    """Dashboard match label."""
    t = (title or "").lower()
    strong = ["ai engineer", "llm", "rag", "founding engineer", "applied ai",
              "machine learning engineer", "ml engineer", "genai", "mlops"]
    if any(s in t for s in strong):
        return "\U0001F525 Strong"
    good = ["software engineer", "software development engineer", "backend",
            "full stack", "full-stack", "fullstack", "frontend", "front-end"]
    if any(g in t for g in good):
        return "✅ Good"
    return "\U0001F7E1 Partial"
