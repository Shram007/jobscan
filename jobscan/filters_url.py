"""filters_url -- extracted from filters.py (TD-02).

Import via `filters`; this module is an implementation detail of that facade.
"""
import re


def normalize_url(u):
    """Canonical URL form for dedup.

    Lowercase, strip scheme, strip www., strip a trailing /apply or
    /application, strip trailing slash. The Simplify feed hands back
    /apply-suffixed Lever URLs that do not string-match the stored bare form,
    which is why this exists.

    IMPORTANT: query params are stripped by default, with one exception.
    Some ATS hosts (notably Greenhouse-hosted employer career pages like
    Databricks) encode the job ID *only* in the query string (gh_jid=<id>).
    Stripping it collapses every posting from that employer to the same
    normalized string, so the first one ever seen permanently blocks all
    future postings via the seen-urls dedup. We preserve gh_jid when present.
    """
    if not u:
        return ""
    s = u.strip().lower()
    s = re.sub(r"^https?://", "", s)
    s = re.sub(r"^www\.", "", s)
    s = s.split("#")[0]

    # Preserve gh_jid before stripping the rest of the query string.
    # gh_jid is the Greenhouse job ID embedded in employer career-page URLs
    # (e.g. databricks.com/company/careers/open-positions/job?gh_jid=12345).
    gh_jid_match = re.search(r"[?&]gh_jid=(\d+)", s)
    gh_jid = gh_jid_match.group(1) if gh_jid_match else None

    s = re.sub(r"\?.*$", "", s)
    s = re.sub(r"/(apply|application)/?$", "", s)
    s = s.rstrip("/")

    if gh_jid:
        s = s + "?gh_jid=" + gh_jid

    return s
def load_seen(path):
    """Return a set of normalized URLs from seen-urls.txt."""
    seen = set()
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    seen.add(normalize_url(line))
    except FileNotFoundError:
        return None
    return seen
