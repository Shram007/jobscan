"""filters_common -- extracted from filters.py (TD-02).

Import via `filters`; this module is an implementation detail of that facade.
"""
import re


def _has_word(text, word):
    return re.search(r"\b" + re.escape(word) + r"\b", text) is not None
def _blob(job):
    """All searchable text for a job, lowercased."""
    parts = [
        job.get("title", ""), job.get("company", ""), job.get("location", ""),
        job.get("text", ""), job.get("qualifications", ""),
    ]
    return " ".join(p for p in parts if p).lower()
