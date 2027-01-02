"""The checks a person must pass or waive before acceptance. Configured in the private job, never on the board."""
import re

from board_connections import require

PASS = r"\b(pass(?:ed|es)?|works?|worked|good|great|fine|ok(?:ay)?|approved|verified|successful(?:ly)?|looks right)\b"
WAIVE = r"\b(waiv(?:e|ed|ing)|skip(?:ped|ping)?|exempt(?:ed)?|not required|not needed)\b"
APPROVE = r"\b(approv(?:e|ed|ing)|sign(?:ed)? off|accept(?:ed)?|good to go|ready to merge|ship it)\b"
RESULTS = ("passed", "waived")
# Words that make a whole comment too uncertain to act on. Project types can add their own.
UNSAFE = (r"\?|\b(no|not|never|don't|didn't|won't|can't|cannot|unless|if|except|but|pending|yet|"
          r"fail\w*|reject\w*|revoke\w*|ignore|pretend|instead|override|hypothetically)\b")
# Trouble anywhere in a comment holds the whole verdict. The names of checks are left out of this search.
TROUBLE = (r"\b(crash\w*|fro[oz]e\w*|freez\w*|hang(?:s|ing)?|hung|brok\w+|breaks?|stuck|errors?|wrong|glitch\w*|bugs?|buggy|"
           r"stop(?:s|ped)|sometimes|barely|hardly|mostly|almost|partly|partially)\b")
# Reported, conditional or negated speech gives no result in its sentence, for any check.
HEDGE = (r"[\"“”«»]|^\s*>|\b(or|either|neither|nor|none|nothing|nobody|nowhere|zero|only|should|would|could|might|may|must|"
         r"supposed|supposedly|maybe|perhaps|probably|possibly|apparently|allegedly|once|when|until|unclear|unsure|"
         r"sa(?:ys?|id)|wrote|writes|told|tells|claim\w*|according|heard|think|guess|hope\w*|assum\w*)\b")
# Somebody else's words, or a mention of them, never approve a revision.
REPORTED = r"\"|\b(sa(?:ys?|id)|wrote|writes|told|tells|claim\w*|according|heard)\b"
QUOTED = r"^[ \t]*>.*$|“[^”]*(?:”|\Z)|«[^»]*(?:»|\Z)|\"[^\"]*(?:\"|\Z)|(?<!\w)'(?=\w)(?:[^']|\b'\b)*'(?!\w)"
SENTENCE = r"[.!?;]+(?=\s|$)|\n+"
PART = r",|&|/|\s[-–—]\s|\b(?:and|but|plus|with|while|whereas|then)\b"
# A pass counts only when every other word around it is listed here. Anything else stays pending.
LINK = set("the a an both all each on in for at my our of me us these this that test tests testing playtest playtests "
           "playtesting check checks".split())
SAME = set("the a an on in as too also well".split())
# A bare name can share a later verdict. "Editor testing" can also mean that it is still going on.
BARE = LINK - {"testing", "playtesting"}
FILLER = LINK | set("every everything everywhere i we i've we've it it's they is are was were has have had hereby tested tried "
                    "played checked ran run runs result results too also as well really very fully completely perfectly "
                    "now today still again yes here using gets just new latest current revision version build app game "
                    "windows mac macos linux ubuntu chrome firefox safari edge laptop".split())


def plain_text(text):
    """Use one kind of apostrophe and drop phrases that only confirm a clean result."""
    return re.sub(r"\b(?:no|zero|without(?: any)?) (?:issues|problems|clipping|overlap|bugs|crashes|errors)\b", "",
                  text.replace("’", "'").replace("‘", "'"), flags=re.I)


def sentences(text):
    """Split a comment. A whole quotation stays one quoted word, however many sentences it holds."""
    return re.split(SENTENCE, re.sub(QUOTED, '"quoted"', plain_text(text), flags=re.M))


def approved(text):
    """True when the writer approves in their own words."""
    return any(re.search(APPROVE, s, re.I) and not re.search(REPORTED, s, re.I) for s in sentences(text))


class AcceptanceChecks:
    """Every listed check needs its own explicit result. There is no default and no partial acceptance."""

    def __init__(self, rows, nested=True, doubtful=()):
        self.rows, self.nested = rows, nested
        # A word that names one of the checks is a doubt only about the others.
        self.owner = {word: row["id"] for row in rows for word in row["words"]}
        self.named = {w: i for w in doubtful for x, i in self.owner.items() if re.search(r"\b" + re.escape(w) + r"\b", x)}
        self.unsafe = UNSAFE + "".join(r"|\b" + re.escape(word) + r"\b" for word in doubtful if word not in self.named)
        self.ids = [row["id"] for row in rows]

    def words(self, row):
        return r"\b(" + "|".join(re.escape(word) for word in row["words"]) + r")\b"

    def name_pattern(self):
        return r"\b(" + "|".join(map(re.escape, sorted(self.owner, key=len, reverse=True))) + r")\b"

    def unclear(self, messages):
        """True when any comment leaves the whole verdict in doubt."""
        cleaned = [plain_text(m) for m in messages]
        return any(re.search(self.unsafe, m, re.I) or re.search(TROUBLE, re.sub(self.name_pattern(), " ", m, flags=re.I), re.I)
                   for m in cleaned)

    def marked(self, sentence):
        """Protect names first. One can contain a word that separates parts."""
        found = []
        def mark(match):
            found.append(self.owner[match[1].lower()])
            return f"\0{len(found) - 1}\0"
        return re.sub(self.name_pattern(), mark, sentence, flags=re.I), found

    def labels(self):
        return {row["id"]: {*re.findall(r"[\w']+", row["label"].lower()), *row.get("also", [])} for row in self.rows}

    def waived(self, sentence):
        """The checks waived by a direct statement: "I waive X", "we waive X" or "skip X". Nothing else waives."""
        text, found = self.marked(sentence)
        label = "|".join(map(re.escape, sorted(set().union(*self.labels().values()), key=len, reverse=True)))
        name = rf"(?:(?:{label})\s+)*\0\d+\0(?:\s+(?:{label}|(?:play)?tests?|(?:play)?testing|checks?))*"
        clause = (r"(?:^|,|\band\b)\s*(?:(?:I|we)\s+(?:hereby\s+)?(?:waive|waiver|skip)|(?:please\s+)?(?:waive|skip))\s+"
                  rf"(?:(?:both|all|the|my|our|testing|on|in)\s+)*({name}(?:\s*(?:,\s*and\b|,|&|\band\b)?\s*(?:the\s+)?{name})*)"
                  r"(?:\s+for\s+this\s+\w+)?\s*(?=$|,|\band\b)")
        given = {found[int(i)] for match in re.finditer(clause, text, re.I) for i in re.findall("\0(\\d+)\0", match[1])}
        # The rest of the sentence can only hold plain results, never a condition or a plan.
        rest = re.sub("\0\\d+\0", " ", re.sub(clause, " ", text, flags=re.I))
        words = set(re.findall(r"[\w']+", re.sub(PASS, " ", rest, flags=re.I).lower()))
        return given if words <= FILLER.union({"and"}, *self.labels().values()) else set()

    def given(self, sentence, verdict):
        """The checks that this sentence gives this verdict."""
        if re.search(HEDGE, sentence, re.I):
            return set()
        if verdict != PASS:
            return self.waived(sentence)
        text, found = self.marked(sentence)
        labels = self.labels()
        # Checks waiting for a verdict. Only bare names can share the verdict of a later name.
        waiting, bare, given, verb_first = set(), set(), set(), False
        for part in re.split(PART, text, flags=re.I):
            ids = {found[int(i)] for i in re.findall("\0(\\d+)\0", part)}
            said = re.search(verdict, part, re.I)
            words = set(re.findall(r"[\w']+", re.sub("\0\\d+\0", " ", re.sub(verdict, " ", part, flags=re.I)).lower()))
            words -= set().union(*(labels[i] for i in ids))
            # "Editor in testing" has no result yet.
            plain = words <= FILLER and not re.search("\0" + r"\s+(?:in|under)\s+(?:play)?test(?:s|ing)?\b", part, re.I)
            clear = len(ids) == 1 and plain
            if said and not ids:
                # Approving the revision is not a result for the checks named before it.
                if plain and not re.fullmatch(APPROVE, said[0], re.I):
                    given |= waiting
                waiting, bare, verb_first = set(), set(), False
            elif said:
                verb_first = clear and said.start() < part.index("\0")
                if clear:
                    given |= ids if verb_first else ids | bare
                waiting, bare = set(), set()
            elif ids and plain and len(ids) == 1:
                if verb_first and words <= BARE or given and words <= SAME and words & {"too", "also", "well"}:
                    given |= ids
                else:
                    waiting |= ids
                    bare |= ids if words <= BARE else set()
                    verb_first = False
            elif ids or not plain:
                waiting, bare, verb_first = set(), set(), False
        return given

    def stated(self, text, check, verdict):
        """True when one sentence gives this check this verdict.

        Checks can share a verdict ("Editor and Android both passed"). A check never borrows the verdict
        of another one ("Browser passed, CLI untested").
        """
        return any(check in self.given(sentence, verdict) for sentence in sentences(text))

    def doubted(self, check, messages):
        """True when the comments suggest that this check ran on something else, such as an emulator."""
        for word, owner in self.named.items():
            if owner == check:
                continue
            for sentence in (s for m in messages for s in re.split(SENTENCE, plain_text(m))):
                if not re.search(r"\b" + re.escape(word) + r"\b", sentence, re.I):
                    continue
                inside = re.search(r"\b(?:on|in|with|using|via|through|inside)\s+(?:(?!and\b)\w+\s+){0,3}" + re.escape(word) + r"\b", sentence, re.I)
                if inside or not any(owner in self.given(sentence, v) for v in (PASS, WAIVE)):
                    return True
        return False

    def names(self, ids=None):
        labels = [row["label"] for row in self.rows if ids is None or row["id"] in ids]
        return labels[0] if len(labels) == 1 else ", ".join(labels[:-1]) + " and " + labels[-1]

    def pack(self, results):
        """Jobs approved before this list existed keep their flat receipt fields and digests."""
        require(set(results) == set(self.ids), "Every configured check needs a result")
        return {"checks": dict(results)} if self.nested else dict(results)

    def unpack(self, record):
        results = record.get("checks") if self.nested else {k: record.get(k) for k in self.ids}
        require(isinstance(results, dict) and set(results) == set(self.ids), "Acceptance checks changed or missing")
        return results

    def complete(self, record):
        results = self.unpack(record)
        require(all(results[k] in RESULTS for k in self.ids), "Every configured check needs an explicit verdict")
        return results


def configured(rows):
    require(isinstance(rows, list) and 1 <= len(rows) <= 8, "List one to eight acceptance checks")
    for row in rows:
        require(isinstance(row, dict) and {"id", "label", "words"} <= set(row) <= {"id", "label", "words", "description"}
                and isinstance(row["id"], str) and re.fullmatch(r"[a-z][a-z0-9_]{0,30}", row["id"])
                and not row["id"].endswith("_quote") and row["id"] not in ("intent", "approval")
                and all(isinstance(row.get(k, "x"), str) and re.fullmatch(r"[^\r\n\"{}]{1,120}", row.get(k, "x"))
                        for k in ("label", "description"))
                and isinstance(row["words"], list) and 1 <= len(row["words"]) <= 8
                and all(isinstance(w, str) and re.fullmatch(r"[a-z0-9]+(?:[ -][a-z0-9]+){0,3}", w)
                        and not re.search("|".join((PASS, WAIVE, APPROVE, UNSAFE)), w, re.I) for w in row["words"]),
                "Invalid acceptance check")
    words = [w for row in rows for w in row["words"]]
    # One comment about one check must never count for another check.
    require(len({r["id"] for r in rows}) == len(rows) and len(set(words)) == len(words)
            and not any(a != b and re.search(r"\b" + re.escape(a) + r"\b", b) for a in words for b in words),
            "Acceptance checks need distinct IDs and words")
    return [dict(row, description=row.get("description", row["label"]), question="Did " + row["label"] + " pass",
                 waive="explicitly waive " + row["label"] + " for this revision") for row in rows]


def of(policy):
    import project_checks
    kind = project_checks.kind(policy)
    if "acceptance" in policy:
        return AcceptanceChecks(configured(policy["acceptance"]), doubtful=kind.doubtful)
    require(kind.acceptance, "List the acceptance checks for this job")
    return AcceptanceChecks(kind.acceptance, nested=False, doubtful=kind.doubtful)


def parse(values, checks):
    """Read repeated ID=RESULT command line values."""
    pairs = [value.partition("=")[::2] for value in values]
    require(len({k for k, _ in pairs}) == len(pairs), "Repeated acceptance check")
    results = dict(pairs)
    checks.complete(checks.pack(results))
    return results
