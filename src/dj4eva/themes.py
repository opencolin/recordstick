"""Theme matching: find tracks that fit a theme across every genre, with a reason per pick.

A theme is a list of terms. Strong terms are near-certain signals ("jingle bells");
weak terms only count as "maybe" ("snow"). Exclusions stop known false friends
("santana" for "santa" is already handled by word boundaries; "holiday" alone is
Madonna, not Christmas). The calling LLM can add terms for any theme it likes.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

# Field weights: where a term is found says how much it means.
FIELD_WEIGHTS = {"title": 3.0, "album": 2.5, "genre": 2.5, "comment": 1.0, "artist": 1.0, "folder": 1.0}
STRONG_FIELDS = {"title", "genre"}  # album-only hits are often label compilations ("Christmas Sampler")


@dataclass(frozen=True)
class Theme:
    name: str
    description: str
    strong: tuple[str, ...]
    weak: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()


THEMES: dict[str, Theme] = {t.name: t for t in [
    Theme("christmas", "Christmas and the holiday season, in several languages",
          strong=("christmas*", "xmas", "x mas", "noel", "noël", "navidad*", "natale", "weihnacht*", "kerstmis",
                  "joulu*", "nadal", "santa", "santa claus", "saint nick", "kris kringle", "jingle bell*",
                  "jingle bell rock", "sleigh", "sleighs", "sleigh ride", "sleigh bell*", "reindeer", "rudolph", "mistletoe", "yule*", "yuletide",
                  "nativity", "bethlehem", "silent night", "holy night", "deck the halls", "frosty",
                  "snowman", "white christmas", "feliz navidad", "little drummer boy", "carol of the bells",
                  "carols", "happy holidays", "seasons greetings", "north pole", "chestnuts", "stocking*",
                  "winter wonderland", "let it snow", "o come all ye faithful", "hark the herald",
                  "away in a manger", "god rest ye", "twelve days", "elves"),
          weak=("snow", "snowflake*", "winter*", "holly", "angel", "angels", "star of wonder", "december", "gift*",
                "joy to the world", "merry", "bells", "advent"),
          exclude=("santa monica", "santa cruz", "santa fe", "santa barbara", "santa maria", "santa rosa",
                   "santa clara", "santa ana", "santa teresa", "santa lucia", "santa esmeralda", "santana")),
    Theme("halloween", "Halloween, horror and spooky things",
          strong=("halloween", "spooky", "haunted", "zombie*", "vampire*", "werewolf", "thriller", "witch*",
                  "pumpkin*", "skeleton*", "graveyard", "horror", "monster mash", "ghostbusters", "trick or treat",
                  "boo"),
          weak=("ghost*", "monster*", "devil*", "demon*", "grave*", "scream*", "fear", "creep*", "dead",
                "evil", "blood*", "bat", "bats", "midnight")),
    Theme("new-year", "New Year's Eve, countdowns and celebration",
          strong=("new year*", "nye", "auld lang syne", "countdown", "happy new year", "1999", "year 2000"),
          weak=("midnight", "celebrat*", "champagne", "party", "tonight", "resolution*", "fireworks")),
    Theme("summer", "Summer, beaches, islands and holidays",
          strong=("summer*", "beach*", "ibiza", "tropical*", "sunshine", "island*", "vacation", "seaside",
                  "bahia", "copacabana", "mykonos", "miami", "balearic*", "verano", "ete"),
          weak=("sun", "sunny", "hot", "heat", "pool*", "ocean*", "waves", "sea", "holiday*", "paradise",
                "palm*", "coconut*", "sand", "surf*")),
    Theme("sunset", "Sunset, dusk and golden hour",
          strong=("sunset*", "sundown", "dusk", "golden hour", "twilight", "sun goes down", "atardecer",
                  "crepuscule", "afterglow"),
          weak=("evening", "horizon", "golden", "goodbye", "slow*", "fading", "glow")),
    Theme("sunrise", "Sunrise, dawn and morning after",
          strong=("sunrise*", "dawn", "daybreak", "morning*", "first light", "amanecer", "new day"),
          weak=("sun", "light", "awake*", "early", "rise")),
    Theme("night", "Night, after dark and the small hours",
          strong=("night*", "midnight", "nocturn*", "after dark", "3am", "4am", "late night", "after hours",
                  "afterhours", "noche", "nacht", "nuit"),
          weak=("dark*", "moon*", "stars", "insomnia*", "sleepless", "neon")),
    Theme("new-york", "Songs about New York City",
          strong=("new york", "nyc", "manhattan", "brooklyn", "bronx", "harlem", "big apple", "broadway",
                  "empire state", "central park", "times square", "5th avenue", "fifth avenue", "soho",
                  "greenwich village", "coney island", "staten island", "queens"),
          weak=("subway", "uptown", "downtown", "east side", "west side", "metropolis")),
    Theme("love", "Love songs and romance",
          strong=("love*", "lover*", "romance", "romantic", "valentine*", "amor", "amour", "liebe",
                  "kiss*", "in love", "heart*"),
          weak=("baby", "darling", "together", "forever", "honey", "sweetheart", "crush")),
    Theme("space", "Space, stars and the cosmos",
          strong=("space*", "galax*", "cosmic", "cosmos", "planet*", "astronaut*", "nebula", "universe",
                  "orbit*", "rocket*", "mars", "jupiter", "saturn", "supernova", "interstellar", "spaceship",
                  "starship", "zero gravity", "lunar", "solar", "apollo", "moon landing"),
          weak=("star", "stars", "moon*", "satellite*", "alien*", "ufo", "gravity", "light years")),
    Theme("africa", "Africa and Afro sounds",
          strong=("africa*", "afro*", "lagos", "johannesburg", "joburg", "nairobi", "kenya", "ghana",
                  "accra", "nigeria*", "senegal*", "mali", "zulu", "amapiano", "kwaito", "soweto",
                  "kinshasa", "congo", "ethiopia*", "addis", "tanzania", "zanzibar", "mama africa"),
          weak=("tribal", "tribe*", "safari", "drum*", "jungle", "savanna*", "ubuntu")),
    Theme("rain", "Rain, storms and weather",
          strong=("rain*", "storm*", "thunder*", "lightning", "hurricane", "monsoon", "drizzle", "lluvia"),
          weak=("cloud*", "grey", "gray", "wet", "umbrella", "wind*", "weather")),
]}


def norm(text: str) -> str:
    """Lowercase, strip accents, turn punctuation into spaces."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    text = text.replace("'", "").replace("’", "")
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def compile_term(term: str) -> re.Pattern | None:
    return _alternation([term])


def resolve_theme(name: str) -> Theme | None:
    key = norm(name).replace(" ", "-")
    return THEMES.get(key) or THEMES.get(key.rstrip("s"))


@dataclass
class Match:
    score: float
    strength: str  # "strong" (title/genre), "album" (only the release name fits), or "maybe"
    reasons: list[str]


MAX_TERMS, MAX_TERM_LEN = 200, 60


def clean_terms(terms: list[str] | None) -> list[str]:
    """Terms come from the calling model: keep them short and few, with at most one * at the end."""
    out = []
    for t in (terms or [])[:MAX_TERMS]:
        t = str(t)[:MAX_TERM_LEN]
        star = t.rstrip().endswith("*")
        t = t.replace("*", "").strip()
        if t:
            out.append(t + ("*" if star else ""))
    return out


def _alternation(terms: list[str]) -> re.Pattern | None:
    """One regex for a whole term list, word-bounded once (much faster than one per term).
    A trailing * matches the rest of the word possessively, so it cannot backtrack."""
    inner = []
    for t in clean_terms(terms):
        star = t.endswith("*")
        t = norm(t.rstrip("*"))
        if t:
            inner.append(re.escape(t).replace(r"\ ", r"\s+") + ("[a-z0-9]*+" if star else ""))
    if not inner:
        return None
    inner.sort(key=len, reverse=True)  # prefer the longest phrase
    return re.compile(r"(?<![a-z0-9])(?:" + "|".join(inner) + r")(?![a-z0-9])")


def build_matcher(strong: list[str], weak: list[str], exclude: list[str]):
    sp, wp, ex = _alternation(strong), _alternation(weak), _alternation(exclude)

    def match(fields: dict[str, str]) -> Match | None:
        score, reasons, strong_field, album_hit = 0.0, [], False, False
        for fname, raw in fields.items():
            text = norm(raw)
            if not text:
                continue
            if ex is not None:  # excluded phrases are blanked out before matching
                text = ex.sub(" ", text)
            for pat, mult in ((sp, 1.0), (wp, 0.35)):
                m = pat.search(text) if pat is not None else None
                if not m:
                    continue
                score += FIELD_WEIGHTS.get(fname, 1.0) * mult
                reasons.append(f'{fname}: "{raw.strip()[:80]}" has "{m.group(0)}"')
                if mult == 1.0 and fname in STRONG_FIELDS:
                    strong_field = True
                if mult == 1.0 and fname == "album":
                    album_hit = True
        if score <= 0:
            return None
        strength = "strong" if strong_field else "album" if album_hit else "maybe"
        return Match(round(score, 2), strength, reasons[:4])

    return match
