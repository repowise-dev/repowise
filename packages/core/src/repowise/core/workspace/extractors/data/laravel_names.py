"""The table name Laravel gives a model that names none.

``Str::snake(Str::pluralStudly($class))``: the last word of the class name takes the plural
of Laravel's own inflector, whose rules are not those of Rails (``Campus`` -> ``campuses``).

Ceiling: rare words the inflector lists (``Moose``, ``Portuguese``) and the plurals an app
registers itself are not known, and get the regular plural.
"""

from __future__ import annotations

import re

_UNCOUNTABLE_RE = re.compile(
    r"\w+(?:media|ware)|media|people|advice|aircraft|art|audio|baggage|bison|buffalo|butter|"
    r"cattle|chassis|clothing|coal|cod|compensation|corps|cotton|data|debris|deer|diabetes|"
    r"education|emoji|equipment|evidence|feedback|fish|flour|food|furniture|gold|headquarters|"
    r"homework|information|innings|jeans|kin|knowledge|leather|love|luggage|management|metadata|"
    r"money|moose|music|news|nexus|nutrition|offspring|oil|patience|pokemon|police|polish|"
    r"proceedings|progress|rain|recommended|related|research|rice|salmon|sand|scissors|series|"
    r"sheep|silk|sms|soap|spam|species|staff|sugar|talent|traffic|travel|trivia|trousers|trout|"
    r"tuna|us|vinegar|weather|wheat|wood|wool"
)
#: Words the rules below would get wrong.
_IRREGULAR = {
    "alga": "algae",
    "atlas": "atlases",
    "axis": "axes",
    "blouse": "blouses",
    "cafe": "cafes",
    "canvas": "canvases",
    "chateau": "chateaux",
    "corpus": "corpuses",
    "curriculum": "curricula",
    "die": "dice",
    "domino": "dominoes",
    "echo": "echoes",
    "epoch": "epochs",
    "gas": "gases",
    "genus": "genera",
    "goose": "geese",
    "human": "humans",
    "iris": "irises",
    "larva": "larvae",
    "leaf": "leaves",
    "lens": "lenses",
    "loaf": "loaves",
    "memorandum": "memoranda",
    "motto": "mottoes",
    "plateau": "plateaux",
    "safe": "safes",
    "stadium": "stadiums",
    "thief": "thieves",
    "tooth": "teeth",
    "tornado": "tornadoes",
    "turf": "turfs",
}
#: An ending and its plural; the first that matches wins.
_ENDINGS = tuple(
    (re.compile(ending), plural)
    for ending, plural in (
        (r"status$", "statuses"),
        (r"quiz$", "quizzes"),
        (r"^ox$", "oxen"),
        (r"([ml])ouse$", r"\1ice"),
        (r"(matr|vert|ind)(?:ix|ex)$", r"\1ices"),
        (r"(x|ch|ss|sh)$", r"\1es"),
        (r"([^aeiouy]|qu)y$", r"\1ies"),
        (r"gulf$", "gulfs"),
        (r"([^f])fe$", r"\1ves"),
        (r"([lr])f$", r"\1ves"),
        (r"sis$", "ses"),
        (r"([ti])um$", r"\1a"),
        (r"taxon$", "taxa"),
        (r"criterion$", "criteria"),
        (r"person$", "people"),
        (r"man$", "men"),
        (r"child$", "children"),
        (r"foot$", "feet"),
        (r"(buffal|her|potat|tomat|volcan)o$", r"\1oes"),
        (r"(alumn|bacill|cact|foc|fung|nucle|radi|stimul|syllab|termin|vir)us$", r"\1i"),
        (r"us$", "uses"),
        (r"alias$", "aliases"),
        (r"(ax|test)is$", r"\1es"),
        (r"s$", "s"),
        (r"$", "s"),
    )
)
_LAST_WORD_RE = re.compile(r"(?<=.)[A-Z][^A-Z]*$")


def conventional_table(cls: str) -> str:
    """The table of the model class *cls*: ``GuestlistEntry`` -> ``guestlist_entries``."""
    last = _LAST_WORD_RE.search(cls)
    if last is None:
        return _plural(cls.lower())
    return f"{snake_studly(cls[: last.start()])}_{_plural(last.group().lower())}"


def snake_studly(cls: str) -> str:
    """Laravel's snake case: every capital starts a word (``APIKey`` -> ``a_p_i_key``)."""
    return re.sub(r"(.)(?=[A-Z])", r"\1_", cls).lower()


def _plural(word: str) -> str:
    if _UNCOUNTABLE_RE.fullmatch(word):
        return word
    if word in _IRREGULAR:
        return _IRREGULAR[word]
    ending, plural = next((e, p) for e, p in _ENDINGS if e.search(word))
    return ending.sub(plural, word, count=1)
