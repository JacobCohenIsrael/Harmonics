"""Evidence delivery and revision-scoped Trello feedback for the standalone station."""
import base64
from datetime import datetime
import re
import time

from board_connections import codex_apps, require, TemporaryReadError
import development as dev
from development_accept import verified_head
from development_shift import consume, grant_key
from stage_flow import utc

SIGN = "[Harmonics / Coordinator]"
USER = re.compile("ari:cloud:trello::user/[a-f0-9]{24}")


def identity():
    with codex_apps("trello.trelloReadMember","get_me") as read:
        actor = read({})["id"]
    require(USER.fullmatch(actor), "Unknown Trello account")
    return actor


def message(job, number="PR_NUMBER", images="SCREENSHOT_COMMIT", head="TESTED_HEAD"):
    repo = "https://github.com/" + job.pr.repo
    link = repo + "/blob/" + images + "/" + job.pr.dir
    instructions = job.info.get("play", "Check the acceptance criteria on this card in the Editor and on device.")
    review = ("\n\n**Merge review**\nAfter playtesting, use Review changes then Approve on the linked "
              "GitHub PR to authorize merging this revision. A Trello comment only covers playtesting."
              if job.info.get("github_review") else "")
    return (SIGN + " **Playtest materials**\n\n" + job.info["summary"] +
            "\n\n[Draft PR #" + str(number) + "](" + repo + "/pull/" + str(number) + ")"
            " · [Before](" + link + "/before.png) · [After](" + link + "/after.png)\n"
            "The links require access to the private GitHub repository.\n\n" + job.p["capture"] +
            "\n\n**What to check**\n" + instructions +
            "\n\nPlease comment here in your own words. Include the device or Editor, what you tested, "
            "and anything that needs changing.\n\nTest revision `" + head[:12] + "` · " +
            str(job.s["verified"]["tests"]["count"]) + " Editor tests passed." + review)


def verify_draft(job, report, *, verified_release=None, require_draft=True):
    job.allowed()
    require(report.get("confirmed") and report == job.s["draft"] and
            re.fullmatch("[a-f0-9]{40}",report["images"]) and
            report["url"] == f'https://github.com/{job.pr.repo}/pull/{report["number"]}' and
            job.s["reviewed"]["evidence"] == dev.evidence(job.folder, job.p), "Unexpected draft or evidence")
    pr = job.pr.api("/pulls/"+str(report["number"]))
    require((not require_draft or pr["draft"] is True) and pr["number"] == report["number"] and pr["html_url"] == report["url"]
            and pr["base"]["repo"]["full_name"] == job.pr.repo
            and pr["body"].replace("\r\n","\n").strip() == job.pr.body(report["images"]).strip()
            and verified_head(job.checkout.p,job.s,pr,job.pr.target,verified_release=verified_release) == report["head"],
            "Draft changed. Inspect the PR before handoff")
    for label in ("before","after"):
        blob = job.pr.api("/contents/"+job.pr.dir+"/"+label+".png?ref="+report["images"])
        require(dev.digest(base64.b64decode(blob["content"])) ==
                job.s["reviewed"]["evidence"][label]["sha256"], "Remote evidence mismatch")


def post(job, text):
    with codex_apps("trello.trelloWriteCard","add_comment") as send:
        job.allowed()
        send({"cardId":job.ari("card",job.p["card"]), "text":text})


def find(card, note):
    require(not card.get("commentsHasMore"), "Incomplete comment history. Inspect this handoff")
    matches = [c for c in card["comments"] if (c.get("author") or {}).get("id")==note["author"]
               and c["text"]==note["text"]]
    require(len(matches)<=1, "Ambiguous evidence comment")
    return matches[0] if matches else None


def confirm(job, card):
    note = job.s["delivery"]
    c = find(card,note)
    d = job.s["draft"]
    require(c and c["id"]==note.get("id") and c["date"]==note.get("date")
            and message(job,d["number"],d["images"],d["head"]) == note["text"],
            "Evidence comment changed or missing")


def deliver(job, report):
    verify_draft(job,report)
    stage = job.publication_stage()
    text = message(job,report["number"],report["images"],report["head"])
    actor = identity()
    tester = job.info.get("tester_ari",actor)
    require(USER.fullmatch(tester), "Missing trusted tester identity")
    card = job.validate(stage)
    note = job.s.get("delivery")
    if not note:
        note = job.s["delivery"] = dict(author=actor,tester=tester,text=text,started=utc())
        require(not find(card,note), "Unexpected pre-existing handoff")
        job.j.save()
        job.ui.event("Posting verified draft and both image links to Trello")
        # A lost reply can be reconciled by reading this exact comment. Never send twice.
        try:
            post(job,text)
        except TemporaryReadError:
            pass
        card = job.validate(stage)
    require((note["text"],note["author"],note["tester"]) == (text,actor,tester), "Delivery scope changed")
    c = find(card,note)
    require(c, "Evidence comment unconfirmed. Inspect Trello before resuming")
    if "id" not in note:
        note.update(id=c["id"],date=c["date"])
        job.j.save()
    confirm(job,card)
    job.ui.event("Trello confirmed the playtest materials")
    if not job.flow.complete:
        key = grant_key(job.p,job.s,"handoff",note)
        consume(job.j,"handoff",key,key)
        job.transition()
        job.s["running"]=None
        job.j.save()


def responses(job, entry):
    return eligible(job, entry, job.validate(job.route["gate"]))


def eligible(job, entry, card):
    confirm(job,card)
    note = job.s["delivery"]
    since = max(datetime.fromisoformat(note["date"]),datetime.fromisoformat(entry["date"]))
    return sorted([dict(id=c["id"],date=c["date"],text=c["text"]) for c in card["comments"]
                   if (c.get("author") or {}).get("id")==note["tester"] and c["id"]!=note["id"]
                   and datetime.fromisoformat(c["date"])>since and c["text"].strip()
                   and not c["text"].strip().startswith(SIGN)],key=lambda c:(c["date"],c["id"]))


def collect(job, preview, unchanged):
    """Trello is the tester surface. Only an operator can record platform verdicts."""
    ui, entry = job.ui, preview["entry"]
    delay = 60
    while True:
        try:
            items = responses(job,entry)
        except TemporaryReadError:
            ui.event("Trello feedback temporarily unavailable · retrying")
            ui.stop.wait(min(delay,max(0,ui.deadline-time.time())))
            ui.check()
            delay = min(300, delay*2)
            continue
        delay = 60
        key = dev.digest([preview,items])
        ui.update(can_playtest=not job.s.get("playtest_pid"),checked=utc())
        if items:
            job.s["feedback"] = dict(head=preview["head"],ids=[i["id"] for i in items],digest=key)
            job.j.save()
            title, action, kind = "Review the tester’s Trello feedback", "Confirm playtest results", "play"
            detail = ("Only confirm a clear pass or explicit waiver for both platforms. If changes are requested, "
                      "leave this draft open. Latest feedback from the designated tester\n\n" +
                      "\n\n".join(i["text"] for i in items[-5:]))
        else:
            title, action, kind = "Waiting for feedback on Trello", "", "feedback"
            detail = "The draft and both screenshots are linked on the card. The tester can reply there."
        answer = ui.ask(title,action,detail,key,kind,refresh=delay)
        if answer is None:
            continue
        ui.update(can_playtest=False)
        job.allowed()
        require(unchanged(), "Playtest revision changed")
        if answer.get("open_editor"):
            require(not job.s.get("playtest_pid"), "Editor already requested")
            job.s["playtest_pid"]=job.host.playtest()
            job.j.save()
            continue
        require(items and responses(job,entry)==items,"Feedback changed. Review the latest comments")
        return answer
