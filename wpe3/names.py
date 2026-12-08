"""Step 1: clean the input. (The step 4 name review is done by agents, not by code rules.)"""
import re
import unicodedata

TITLES = {"dr", "prof", "professor", "mr", "mrs", "ms", "miss", "sir", "dame", "md", "phd", "mba",
          "jd", "dds", "dvm", "cfa", "cpa", "esq", "msc", "bsc", "meng"}

LINKEDIN_PROFILE = re.compile(r"https?://([a-z]{2,3}\.)?linkedin\.com/in/[^/\s?#]+/?", re.I)


def norm(text):
    """Lower case, accents removed."""
    flat = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in flat if not unicodedata.combining(c)).lower()


def words(name):
    """The words of a name, lower case, without accents or dots."""
    return [w.strip(".,") for w in norm(name).split() if w.strip(".,")]


# ---- step 1: clean the input -------------------------------------------------------------

def input_problem(row):
    """Why an investor row is refused, or None when it is clean."""
    name, firm, link = (str(row.get(k) or "").strip() for k in ("name", "firm", "linkedin"))
    if not name or not firm or not link:
        return "empty field"
    if any(w in TITLES for w in words(name)) or re.search(r"[,()\d]", name):
        return "name has a title or extra characters"
    if "http" in name.lower() or "http" in firm.lower() or not LINKEDIN_PROFILE.fullmatch(link):
        return "extra links or not one LinkedIn profile link"
    return None
