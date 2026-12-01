"""filters_location -- extracted from filters.py (TD-02).

Import via `filters`; this module is an implementation detail of that facade.
"""
import re
import unicodedata
from filters_common import _has_word


# --------------------------------------------------------------------------
# (D) LOCATION. US only, but ANY US option in the string qualifies.
# --------------------------------------------------------------------------
US_MARKERS = [
    "united states", "usa", "u.s.", "us-", "remote - us", "remote us",
    "anywhere in the us", "nationwide",
    "san francisco", "bay area", "california", "new york", "seattle",
    "washington state", "san jose", "mountain view", "palo alto", "sunnyvale",
    "santa clara", "los angeles", "san diego", "austin", "boston", "denver",
    "chicago", "atlanta", "boulder", "portland", "miami", "dallas", "houston",
    "phoenix", "pittsburgh", "philadelphia", "detroit", "minneapolis",
    "salt lake", "raleigh", "durham", "charlotte", "nashville", "foster city",
    "redmond", "bellevue", "cupertino", "menlo park", "irvine", "arlington",
    "cambridge, ma", "new jersey", "virginia", "texas", "colorado", "florida",
    "georgia", "illinois", "oregon", "arizona", "utah", "north carolina",
    "massachusetts", "pennsylvania", "michigan", "minnesota", "ohio",
]
US_STATE_ABBREV = [
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "ID",
    "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS",
    "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK",
    "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV",
    "WI", "WY", "DC",
]
NON_US_MARKERS = [
    "germany", "ireland", "europe", "emea", "india", "bengaluru", "amsterdam",
    "finland", "london", "singapore", "australia", "canada", "united kingdom",
    "tokyo", "paris", "berlin", "toronto", "sydney", "international", "mexico",
    "korea", "south korea", "seoul", "japan", "china", "taiwan", "taipei", "hong kong",
    "brazil", "israel", "netherlands", "spain", "france", "poland", "romania",
    "portugal", "italy", "sweden", "switzerland", "vancouver", "montreal",
    "dublin", "munich", "zurich", "bangalore", "hyderabad", "pune", "chennai",
    "new zealand", "philippines", "vietnam", "argentina", "colombia", "chile",
    "uae", "united arab emirates", "dubai", "abu dhabi", "sharjah", "qatar",
    "saudi arabia", "riyadh", "jeddah", "kuwait", "bahrain", "oman", "egypt",
    "cairo", "turkey", "istanbul", "indonesia", "jakarta", "thailand",
    "bangkok", "malaysia", "kuala lumpur", "austria", "vienna", "barcelona",
    # 2026-10-06: Impact (Cape Town), Justanswer (Ukraine) slipped through --
    # neither country/city was in this list, so an unrecognized location
    # defaulted to "keep" per policy. Add them explicitly rather than
    # changing the ambiguous-defaults-to-keep policy itself.
    "ukraine", "kyiv", "south africa", "cape town", "johannesburg",
    # 2026-10-27: Auctane (Madrid, ES) and Ubiquiti (Prague) slipped through --
    # "spain" and no Czech marker at all were in this list, but the bare city
    # names were not, and ", ES" / city-only strings carry no country word.
    # Same pattern as Taipei/Sharjah/Barcelona above.
    "madrid", "prague", "czech republic", "czechia",
    # 2026-11-24: True Talent Solutions Partners posted a "Founding Engineer"
    # req located simply as "England" -- a bare UK-constituent-country name
    # with no "united kingdom" or "uk" token, so it slipped the daily scan as
    # an unrecognized (default-keep) location. Add the UK constituent
    # countries and a few major non-London cities, same pattern as the
    # Madrid/Prague fix above.
    "england", "scotland", "wales", "northern ireland",
    "manchester", "birmingham", "edinburgh", "glasgow", "belfast", "cardiff",
]
# Bare " uk" / " uk," need word-boundary handling.
NON_US_WORD = ["uk"]
def _segments(loc):
    parts = re.split(r"\s*(?:/|;|\||\bor\b|\band\b)\s*", loc or "", flags=re.I)
    return [p.strip() for p in parts if p and p.strip()]
def _strip_accents(s):
    """ASCII-fold accented characters so "México" matches the "mexico"
    marker. 2026-10-06: Spin's "Mexico, Mexico" location used accented
    e's and silently bypassed NON_US_MARKERS' plain-ASCII substring match."""
    return "".join(
        c for c in unicodedata.normalize("NFKD", s)
        if not unicodedata.combining(c)
    )
def _segment_is_us(seg):
    s = _strip_accents(seg.lower())
    if any(m in s for m in US_MARKERS):
        return True
    for ab in US_STATE_ABBREV:
        if re.search(r"(?:,\s*|\bus[- ])" + ab + r"\b", seg, flags=re.I):
            return True
    return False
def _segment_is_non_us(seg):
    s = _strip_accents(seg.lower())
    if any(m in s for m in NON_US_MARKERS):
        return True
    return any(_has_word(s, w) for w in NON_US_WORD)
def location_reject(location):
    """Return a reject reason, or None.

    Evaluates the PRIMARY location and treats ANY US option as qualifying: a
    posting offering 'Remote - United States / Remote - Canada' is a KEEP.
    Only rejects when the posting offers NO US location at all. Blank or
    unknown passes.
    """
    loc = (location or "").strip()
    if not loc:
        return None
    if loc.lower() in ("remote", "remote - global", "anywhere"):
        return None

    segs = _segments(loc)
    if any(_segment_is_us(s) for s in segs):
        return None
    if any(_segment_is_non_us(s) for s in segs):
        return "non-US: %s" % loc
    return None
