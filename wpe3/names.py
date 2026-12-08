"""Step 1 (clean the input) and step 4 (name rules). Code never guesses: unsure means dropped."""
import re
import unicodedata

TITLES = {"dr", "prof", "professor", "mr", "mrs", "ms", "miss", "sir", "dame", "md", "phd", "mba",
          "jd", "dds", "dvm", "cfa", "cpa", "esq", "msc", "bsc", "meng"}

DROP_WORDS = {
    "inc", "ltd", "llc", "llp", "plc", "gmbh", "corp", "corporation", "company", "co", "sa", "ag",
    "university", "universite", "universidad", "universitat", "college", "school", "institute",
    "academy", "hospital", "clinic", "journal", "review", "proceedings", "press", "magazine",
    "fund", "funds", "capital", "biocapital", "ventures", "venture", "partners", "holdings",
    "group", "team", "foundation", "association", "society", "committee", "council", "board",
    "department", "laboratory", "lab", "labs", "center", "centre", "bank", "trust", "agency",
    "properties", "therapeutics", "pharma", "pharmaceuticals", "biosciences", "technologies",
    "authors", "co-authors", "coauthors", "inventors", "co-inventors", "collaborators",
    "editor", "co-editor", "editors", "contributors", "members", "founders", "co-founders",
    "chief", "officer", "president", "director", "manager", "professor", "context", "key",
    "acknowledged", "science", "research", "medicine", "nature", "cell", "discovery", "imaging",
    "road", "street", "avenue", "boulevard", "square",
}

PLACES = {
    "africa", "asia", "europe", "america", "australia", "antarctica",
    "argentina", "austria", "belgium", "brazil", "canada", "chile", "china", "colombia",
    "denmark", "egypt", "england", "finland", "france", "germany", "greece", "india",
    "indonesia", "ireland", "israel", "italy", "japan", "jordan", "kenya", "korea", "mexico",
    "netherlands", "nigeria", "norway", "pakistan", "peru", "poland", "portugal", "russia",
    "scotland", "singapore", "spain", "sweden", "switzerland", "taiwan", "thailand", "turkey",
    "ukraine", "vietnam", "wales", "chad", "georgia",
    "alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut",
    "delaware", "florida", "hawaii", "idaho", "illinois", "indiana", "iowa", "kansas",
    "kentucky", "louisiana", "maine", "maryland", "massachusetts", "michigan", "minnesota",
    "mississippi", "missouri", "montana", "nebraska", "nevada", "ohio", "oklahoma", "oregon",
    "pennsylvania", "tennessee", "texas", "utah", "vermont", "virginia", "washington",
    "wisconsin", "wyoming", "ontario", "quebec",
    "amsterdam", "athens", "atlanta", "austin", "baltimore", "bangalore", "barcelona", "basel",
    "beijing", "berlin", "boston", "brussels", "cambridge", "charlotte", "chicago",
    "copenhagen", "dallas", "delhi", "denver", "detroit", "dubai", "dublin", "edinburgh",
    "florence", "frankfurt", "geneva", "hamburg", "helsinki", "houston", "istanbul", "lausanne",
    "lisbon", "london", "madrid", "manchester", "melbourne", "miami", "milan", "montreal",
    "moscow", "mumbai", "munich", "oslo", "oxford", "paris", "philadelphia", "phoenix",
    "pittsburgh", "prague", "rome", "seattle", "seoul", "shanghai", "stockholm", "sydney",
    "tokyo", "toronto", "vancouver", "vienna", "warsaw", "zurich",
    "new york", "new jersey", "new mexico", "new hampshire", "new zealand", "north carolina",
    "south carolina", "north dakota", "south dakota", "rhode island", "west virginia",
    "san francisco", "san diego", "san jose", "los angeles", "las vegas", "hong kong",
    "tel aviv", "cape town", "sao paulo", "buenos aires", "united states", "united kingdom",
    "south africa", "saudi arabia", "silicon valley", "palo alto", "menlo park",
}

LINKEDIN_PROFILE = re.compile(r"https?://([a-z]{2,3}\.)?linkedin\.com/in/[^/\s?#]+/?", re.I)
INITIALS = re.compile(r"([A-Z](?:\.?\s?[A-Z]){0,2}\.?)\s+([A-Z][^\s]+)")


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


# ---- step 4: name rules ------------------------------------------------------------------

def valid_name(name):
    """2 to 4 words, each starting with a capital letter; no firm words, no place names."""
    parts = name.split()
    if not 2 <= len(parts) <= 4:
        return False
    for part in parts:
        letters = part.rstrip(".")
        if not letters or not letters[0].isalpha() or not letters[0].isupper():
            return False
        if not all(c.isalpha() or c in "'’-" for c in letters):
            return False
        if 2 <= len(letters) <= 3 and letters.isupper():
            return False          # initials (RS, JD) that were not expanded
    low = words(name)
    if any(w in DROP_WORDS or w in PLACES or w in TITLES for w in low):
        return False
    return not any(" ".join(low[i:i + 2]) in PLACES for i in range(len(low) - 1))


def half_name(name):
    """True when the first or last word is one letter ("Hing W."): flagged for the user at the
    approval gate, never dropped or completed by code."""
    parts = name.split()
    return len(parts[0].rstrip(".")) < 2 or len(parts[-1].rstrip(".")) < 2


def is_investor(name, investor):
    """True when the name is the investor's own name."""
    mine = [w for w in words(name) if len(w) > 1]
    theirs = [w for w in words(investor) if len(w) > 1]
    if not mine or not theirs:
        return False
    if set(mine) <= set(theirs) or set(theirs) <= set(mine):
        return True               # the investor's name, with words left out or added
    return mine[-1] == theirs[-1] and mine[0] in theirs


def expand_initials(found, reply_text):
    """'RS McIntyre' -> 'Roger S. McIntyre', only if the same reply has exactly one full name
    with that surname and matching initials. Returns None when `found` is not initials,
    and '' when it is initials that cannot be expanded (dropped)."""
    m = INITIALS.fullmatch(found)
    if not m:
        return None
    initials = re.findall(r"[A-Z]", m.group(1))
    surname = m.group(2)
    if len(initials) < 2:
        return ""                 # one initial fits any capitalized word: never guessed
    full_names = set()
    for hit in re.finditer(r"(?<![\w'’-])" + re.escape(surname) + r"(?![\w'’-])", reply_text):
        before = reply_text[max(0, hit.start() - 80):hit.start()].split()
        given = [w.lstrip('"\'([{,;:') for w in before[-len(initials):]]
        if _matches(given, initials):
            full_names.add(" ".join(given + [surname]))
    return full_names.pop() if len(full_names) == 1 else ""


def _matches(given, initials):
    """One given word per initial, in order: a first name written out, then middle names
    written out or as a single initial. An all-capitals token is never a given name."""
    if len(given) != len(initials):
        return False
    for i, (word, letter) in enumerate(zip(given, initials)):
        bare = word.rstrip(".")
        written_out = len(bare) > 1 and bare.isalpha() and bare[0].isupper() and bare[1:].islower()
        initial = i > 0 and len(bare) == 1 and bare.isupper()
        if not (written_out or initial) or bare[0] != letter:
            return False
    return True


def clean(found, investor, reply_text=""):
    """A name as found in a reply -> the name that goes on, or None when it is dropped."""
    name = " ".join(str(found or "").split()).strip(",;:")
    expanded = expand_initials(name, reply_text)
    if expanded is not None:
        name = expanded
    if not name or not valid_name(name) or is_investor(name, investor):
        return None
    return name
