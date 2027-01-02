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
SENTENCE = r"[.!?;]+(?=\s|$)|\n+"
PART = r",|&|/|\s[-–—]\s|\b(?:and|but|plus|with|while|whereas|then|or)\b"
INCOMPLETE = r"\b(un\w+ed|incomplete|broken|crash\w*|wrong|partly|partially|later)\b"
# Words that add nothing of their own, so "the Editor and Android both passed" stays one shared statement.
FILLER = set("the a an both all each every on in for at my i we it is are was were has have hereby tested tried "
             "played checked test tests testing playtest playtests playtesting check checks run runs result results "
             "too also as well".split())


class AcceptanceChecks:
    """Every listed check needs its own explicit result. There is no default and no partial acceptance."""

    def __init__(self, rows, nested=True, doubtful=()):
        self.rows, self.nested = rows, nested
        # A word that names one of the checks is not a doubt about it.
        extra = [w for w in doubtful if not any(re.search(r"\b" + re.escape(w) + r"\b", x) for r in rows for x in r["words"])]
        self.unsafe = UNSAFE + "".join(r"|\b" + re.escape(word) + r"\b" for word in extra)
        self.ids = [row["id"] for row in rows]

    def words(self, row):
        return r"\b(" + "|".join(re.escape(word) for word in row["words"]) + r")\b"

    def stated(self, text, check, verdict):
        """True when one sentence gives this check this verdict.

        Checks can share a verdict ("Editor and Android both passed"). A check never borrows the verdict
        of another one ("Browser passed, CLI untested").
        """
        owner = {word: row["id"] for row in self.rows for word in row["words"]}
        name = r"\b(" + "|".join(map(re.escape, sorted(owner, key=len, reverse=True))) + r")\b"
        extra = {word for row in self.rows for word in row.get("also", [])}
        for sentence in re.split(SENTENCE, text):
            # Protect names first. One can contain a word that separates parts.
            found = []
            def mark(match):
                found.append(owner[match[1].lower()])
                return f"\0{len(found) - 1}\0"
            waiting, given, verb_first = set(), set(), False
            for part in re.split(PART, re.sub(name, mark, sentence, flags=re.I), flags=re.I):
                ids = {found[int(i)] for i in re.findall("\0(\\d+)\0", part)}
                said = re.search(verdict, part, re.I)
                rest = re.sub("\0\\d+\0", " ", re.sub(verdict, " ", part, flags=re.I))
                plain = all(word in FILLER | extra for word in re.findall(r"[\w']+", rest.lower()))
                if said and not ids:
                    # Approving the revision is not a result for the checks named before it.
                    if plain and not re.fullmatch(APPROVE, said[0], re.I):
                        given |= waiting
                    waiting, verb_first = set(), False
                elif said and not re.search(INCOMPLETE, rest, re.I) and (plain or len(ids) == 1):
                    verb_first = said.start() < part.index("\0")
                    given |= ids if verb_first else ids | waiting
                    waiting = set()
                elif ids and plain and not said:
                    if verb_first or given and re.search(r"\b(too|also|as well)\b", rest, re.I):
                        given |= ids
                    else:
                        waiting |= ids
                elif not plain or said:
                    waiting, verb_first = set(), False
            if check in given:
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
