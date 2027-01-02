"""The checks a person must pass or waive before acceptance. Configured in the private job, never on the board."""
import re

from board_connections import require

PASS = r"\b(pass(?:ed|es)?|works?|worked|good|great|fine|ok(?:ay)?|approved|verified|successful(?:ly)?|looks right)\b"
WAIVE = r"\b(waiv(?:e|ed|ing)|skip(?:ped|ping)?|exempt(?:ed)?|not required|not needed)\b"
APPROVE = r"\b(approv(?:e|ed|ing)|sign(?:ed)? off|accept(?:ed)?|good to go|ready to merge|ship it)\b"
RESULTS = ("passed", "waived")


class AcceptanceChecks:
    """Every listed check needs its own explicit result. There is no default and no partial acceptance."""

    def __init__(self, rows, nested=True):
        self.rows, self.nested = rows, nested
        self.ids = [row["id"] for row in rows]

    def words(self, row):
        return r"\b(" + "|".join(re.escape(word) for word in row["words"]) + r")\b"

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
                        and not re.search("|".join((PASS, WAIVE, APPROVE)), w, re.I) for w in row["words"]),
                "Invalid acceptance check")
    words = [w for row in rows for w in row["words"]]
    # One comment about one check must never count for another check.
    require(len({r["id"] for r in rows}) == len(rows) and len(set(words)) == len(words)
            and not any(a != b and re.search(r"\b" + re.escape(a) + r"\b", b) for a in words for b in words),
            "Acceptance checks need distinct IDs and words")
    return [dict(row, description=row.get("description", row["label"]), question="Did " + row["label"] + " pass",
                 waive="explicitly waive " + row["label"] + " for this revision") for row in rows]


def of(policy):
    if "acceptance" in policy:
        return AcceptanceChecks(configured(policy["acceptance"]))
    import project_checks
    defaults = project_checks.kind(policy).acceptance
    require(defaults, "List the acceptance checks for this job")
    return AcceptanceChecks(defaults, nested=False)


def parse(values, checks):
    """Read repeated ID=RESULT command line values."""
    pairs = [value.partition("=")[::2] for value in values]
    require(len({k for k, _ in pairs}) == len(pairs), "Repeated acceptance check")
    results = dict(pairs)
    checks.complete(checks.pack(results))
    return results
