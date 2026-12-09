"""Step 5 (links from the raw files) and step 6 (which paid result counts)."""
import re
import threading
import urllib.parse

from .names import norm, words
from .people import dicts_in, strings_in

LINK = re.compile(r"https?://(?:[a-z]{2,3}\.)?linkedin\.com/in/([^/?#\s\"'\\<>)\]]+)", re.I)
NEAR = 300               # the full name must be within about 300 characters of the link
ORG_KEYS = {"company", "companyname", "school", "schoolname", "organization", "organizationname",
            "institution", "institutionname", "employer", "university"}


def _slug(match):
    """The slug of a matched link, without the full stop or comma of the sentence it ends."""
    return urllib.parse.unquote(match.group(1)).rstrip(".,;:")


def canonical(slug):
    return "https://www.linkedin.com/in/" + slug


def canonical_of(text):
    """The canonical form of the LinkedIn profile link in a text, or None."""
    m = LINK.search(text or "")
    return canonical(_slug(m)) if m else None


def links_in(text):
    """Every LinkedIn profile link in a text, canonical and lower case."""
    return {canonical(_slug(m)).lower() for m in LINK.finditer(text or "")}


# ---- step 5 ------------------------------------------------------------------------------

class LinkIndex:
    """Every LinkedIn link in the saved replies, with the text around it."""

    def __init__(self):
        self.entries = []            # (slug, slug without accents, text within NEAR, reply key)
        self.lock = threading.Lock()

    def add(self, reply_text, key=""):
        found = []
        for m in LINK.finditer(reply_text):
            slug = _slug(m)
            around = reply_text[max(0, m.start() - NEAR):m.end() + NEAR]
            found.append((slug, norm(slug), " ".join(norm(around).split()), key))
        with self.lock:
            self.entries += found

    def links_for(self, name):
        """The links that count for this person."""
        return [link for link, _ in self.links_with_reply(name)]

    def links_with_reply(self, name):
        """(link, the key of the first reply it was read in) for the links that count for this
        person: the slug contains the first and last name, and the full name is within about
        300 characters of the link in the same reply."""
        parts = [re.sub(r"[^a-z]", "", w) for w in words(name)]
        first, last, full = parts[0], parts[-1], " ".join(norm(name).split())
        if not first or not last:
            return []                # a name with no a-z letters cannot be matched to a slug
        with self.lock:
            entries = list(self.entries)
        found = {}                   # the same link in two replies is one link
        for slug, bare, around, key in entries:
            if first in bare and last in bare and full in around:
                found.setdefault(slug.lower(), (canonical(slug), key))
        return sorted(found.values())

    def one_link(self, name):
        """Exactly one such link means it is accepted; zero, or two or more, means None."""
        return self.one_link_with_reply(name)[0]

    def one_link_with_reply(self, name):
        """(the one link, the key of the reply it was read in), or (None, None)."""
        found = self.links_with_reply(name)
        return found[0] if len(found) == 1 else (None, None)


# ---- step 6 ------------------------------------------------------------------------------

def results(output):
    """The profiles in a paid reply: name, link, employers and schools."""
    found = []
    for d in dicts_in(output):
        link = next((d[k] for k in ("linkedinUrl", "linkedin_url", "url")
                     if isinstance(d.get(k), str) and LINK.search(d[k])), None)
        name = d.get("name") if isinstance(d.get("name"), str) else " ".join(
            str(d[k]) for k in ("firstName", "first_name", "lastName", "last_name")
            if isinstance(d.get(k), str))
        if link and name:
            slug = _slug(LINK.search(link))
            found.append({"name": name, "link": canonical(slug), "orgs": _orgs(d)})
    return found


def _orgs(profile):
    """Employer and school names anywhere in one profile."""
    orgs = set()
    for d in dicts_in(profile):
        for key, value in d.items():
            if re.sub(r"[^a-z]", "", key.lower()) not in ORG_KEYS:
                continue
            for text in strings_in(value if not isinstance(value, dict) else value.get("name")):
                if "http" not in text and re.search(r"[^\W\d_]{3}", text):
                    orgs.add(text.strip())
    return sorted(orgs)


def counted_link(person_name, evidence, output):
    """A result counts only if the name matches exactly and the profile's employer or school
    appears in the person's source evidence. Exactly one such link, or None."""
    proof = " ".join(norm(evidence).split())
    good = {}                        # the same link in two results is one link
    for r in results(output):
        if words(r["name"]) != words(person_name):
            continue
        if any(_appears(org, proof) for org in r["orgs"]):
            good.setdefault(r["link"].lower(), r["link"])
    return list(good.values())[0] if len(good) == 1 else None


# ---- the check of a step 6 link ----------------------------------------------------------

FIELD_KEYS = {"industry", "field", "fieldofstudy", "headline"}


def same_person(evidence, profile_output):
    """Does the profile behind a found link fit the person's source evidence? True when an
    employer, school or field of the profile appears in the evidence; False means a namesake."""
    proof = " ".join(norm(evidence).split())
    facts = set(_orgs(profile_output))
    for d in dicts_in(profile_output):
        for key, value in d.items():
            if re.sub(r"[^a-z]", "", key.lower()) in FIELD_KEYS and isinstance(value, str):
                facts.add(value.strip())
    return any(_appears(fact, proof) for fact in facts)


def _appears(fact, proof):
    phrase = " ".join(norm(fact).split())
    return len(phrase) >= 3 and re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", proof) is not None
