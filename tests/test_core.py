from dj4eva.library import bpm_gap, camelot, keys_compatible
from dj4eva.themes import THEMES, build_matcher, norm


def christmas():
    t = THEMES["christmas"]
    return build_matcher(list(t.strong), list(t.weak), list(t.exclude))


def test_norm_strips_accents_and_punctuation():
    assert norm("Joyeux Noël!") == "joyeux noel"
    assert norm("Season's Greetings") == "seasons greetings"


def test_christmas_strong_on_title():
    m = christmas()({"title": "Jingle Bells (House Mix)", "album": "", "genre": ""})
    assert m and m.strength == "strong"


def test_false_friends_do_not_match():
    m = christmas()
    assert m({"title": "Santa Monica", "artist": "Everclear"}) is None
    assert m({"title": "Oye Como Va", "artist": "Santana"}) is None


def test_album_only_is_its_own_tier():
    m = christmas()({"title": "Into the Night", "album": "V.A Christmas Groove"})
    assert m and m.strength == "album"


def test_weak_word_is_maybe():
    m = christmas()({"title": "Snow Ball"})
    assert m and m.strength == "maybe"


def test_wildcard_needs_word_start():
    m = build_matcher(["christmas*"], [], [])
    assert m({"title": "Christmastime"}) and not m({"title": "Xchristmas"})


def test_camelot():
    assert camelot("Am") == "8A" and camelot("C") == "8B" and camelot("F#m") == "11A"
    assert camelot("C#m") == camelot("Dbm") == "12A" and camelot("8a") == "8A"


def test_key_and_tempo_compatibility():
    assert keys_compatible("Am", "Em") and keys_compatible("Am", "C") and not keys_compatible("Am", "Bbm")
    assert bpm_gap(124, 62) == 0 and round(bpm_gap(120, 126), 1) == 5.0


def test_angel_does_not_match_angelo():
    m = christmas()
    assert m({"title": "Fallen Angel"}) and m({"artist": "Steve Angello"}) is None


def test_terms_are_capped_and_star_only_at_end():
    from dj4eva.themes import clean_terms
    assert clean_terms(["a*b*", "  snow* ", "", "x" * 500]) == ["ab*", "snow*", "x" * 60]
    assert len(clean_terms(["t"] * 1000)) == 200


def test_hostile_pattern_is_fast():
    import time
    m = build_matcher(["a*" * 30 + "b"], [], [])
    t = time.time()
    m({"title": "a" * 5000})
    assert time.time() - t < 0.5


def test_playlist_lines_have_no_newlines():
    from dj4eva.library import _line
    assert _line("Song\n/etc/passwd\r\n#EXTINF") == "Song /etc/passwd #EXTINF"
