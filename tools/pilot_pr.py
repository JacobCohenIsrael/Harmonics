"""Private draft publisher. No path to mark ready, merge or modify the base ref."""
import base64
import json
import os
import re
import subprocess
import sys

import development as dev
import github_app
import github_review
import project_checks
import worker_roles
from board_connections import ReadError, require
from stage_flow import utc
from ticket_board import field


class BaseAdvanced(ReadError):
    def __init__(self, head):
        self.head = head
        super().__init__("Release changed. A fresh verification and draft decision are required")


class Draft:
    def __init__(self, shift, config):
        self.job = shift
        self.repo, self.target = config["repo"], config["base_branch"]
        self.root = shift.checkout.root
        self.source = shift.p["branch"]
        self.base = shift.checkout.p["base"]
        self.slug = "repos/" + self.repo
        require(re.fullmatch(r"[\w-]+/[\w.-]+", self.repo) and
                self.source != self.target and all(re.fullmatch(r"[\w][\w./-]*", x)
                for x in (self.source, self.target)), "Invalid publication target")
        self.origin = "https://github.com/" + self.repo + ".git"
        self.dir = project_checks.kind(shift.p).evidence_dir + shift.name
        self.config = config
        self.review_rule = github_review.policy(config)
        self.installation = None
        if self.review_rule:
            if "github_app" in config:
                settings = config["github_app"]
                self.installation = github_app.Installation(settings, self.repo)
                require(settings["repository_id"] == self.review_rule["repository_id"],
                        "App and review repository differ")
            else:
                self.installation = github_app.BrokerToken(self.review_rule["repository_id"], self.repo)

    def run(self, *args, data=None, timeout=90):
        self.job.allowed()
        if args[0] == "gh" and self.installation:
            return self.installation.run(args, data, timeout)
        return subprocess.run(args, input=data, cwd=self.root, check=True, timeout=timeout, env=dict(os.environ),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout

    def git(self, *args):
        return self.run("git", *args).decode().strip()

    def api(self, route="", body=None):
        args = ["gh", "api", "--hostname", "github.com", self.slug + route]
        if body is not None:
            args.extend(["--method", "POST", "--input", "-"])
        result = json.loads(self.run(*args, data=json.dumps(body).encode() if body is not None else None))
        if self.review_rule and re.fullmatch(r"/pulls(?:/\d+)?", route):
            github_review.verify_author(self.review_rule, result)
        return result

    def release_head(self):
        require(self.git("remote", "get-url", "--push", "--all", "origin") == self.origin and
                self.git("remote", "get-url", "origin") == self.origin and self.api()["private"] is True,
                "Expected a private GitHub repository and matching remote")
        refs = self.git("ls-remote", "origin", "refs/heads/"+self.target, "refs/heads/"+self.source)
        rows = [row.split("\t") for row in refs.splitlines()]
        require(all(len(row) == 2 for row in rows), "Invalid remote response")
        require(not any(ref == "refs/heads/"+self.source for _,ref in rows),
                "Remote task branch already exists. Inspect it before publishing")
        require(len(rows) == 1 and rows[0][1] == "refs/heads/"+self.target and
                re.fullmatch("[0-9a-f]{40}",rows[0][0]), "Missing or ambiguous release branch")
        return rows[0][0]

    def remote(self):
        head = self.release_head()
        if head != self.base:
            raise BaseAdvanced(head)

    def preview(self):
        j = self.job
        j.validate(j.publication_stage())
        require((j.flow.complete or len(j.flow.events)==2) and not j.s.get("running") and not j.s.get("draft") and
                j.s["reviewed"]["source"] == dev.hashes(j.checkout.snapshot()) and
                j.s["reviewed"]["evidence"] == j.checks.evidence(j.s) and
                j.s["reviewed"]["patch"] == j.s["patch"] and j.s["reports"][-1]["result"] == "pass" and
                not self.git("ls-files", "--", self.dir), "Publication scope no longer matches review")
        j.checks.independent(worker_roles.saved_review(j.s))
        self.remote()
        return dict(repo=self.repo, target=self.target, base=self.base, branch=self.source,
                    patch=j.s["patch"], review=j.s["reviewed"], card=j.ticket, title=self.config["title"],
                    body=self.body("EVIDENCE_COMMIT"), config=dev.digest(self.config),
                    handoff=j.handoff_preview())

    def body(self, commit):
        url = "https://github.com/" + self.repo + "/blob/" + commit + "/" + self.dir
        evidence = self.job.s["reviewed"]["evidence"]
        checks = self.job.checks
        # Receipts from before this label keep the text of their published draft.
        relation = self.job.s["reports"][-1].get("independence")
        relation = f" ({relation})" if relation else ""
        return (checks.intro +
                self.config["summary"] + "\n\n[Board task](" + field(self.config,"ticket_url") + ")\n\n"
                "## Before and after\n\n" + checks.section(url) + "\n\n## Verification\n\n"
                "- " + checks.result(evidence["tests"]["count"]) + "\n"
                "- Independent source review passed" + relation + ".\n"
                f"- Base `{self.base[:12]}` · reviewed patch `{self.job.s['patch'][:12]}`.\n"
                "- Human playtest results are recorded separately in the station journal.")

    def publish(self, expected):
        j = self.job
        require(self.preview() == expected, "Draft changed after approval")
        if self.config.get("check"):
            check = j.folder/"check.py"
            require(dev.digest(check.read_bytes()) == self.config["check"], "Repository check changed")
            result = self.run(sys.executable, "-X", "utf8", "-B", str(check), timeout=360)
            dev.atomic(j.folder/"checks.log", result)
        require(self.preview() == expected, "Changed during repository checks")
        files = j.p["files"]
        report = j.s["draft"] = dict(started=utc(), approval=dev.digest(expected))
        j.j.save()
        self.git("diff", "--check")
        self.git("add", "--", *files)
        require(set(self.git("diff", "--cached", "--name-only").splitlines()) <= set(files) and
                set(self.git("diff", "--name-only").splitlines()) == dev.permitted_background(self.root,j.p), "Unexpected staged files")
        for name in files:
            require(self.git("rev-parse", ":"+name) == self.git("hash-object", "--", name) and
                    dev.digest(dev.read_sources(self.root, j.p)[name]) == expected["review"]["source"][name],
                    "Staged code changed")
        code = self.git("write-tree")
        self.git("commit", "-m", self.config["title"])
        require(self.git("rev-parse", "HEAD^{tree}") == code and
                self.git("rev-parse", "HEAD^") == self.base, "Unexpected task commit")
        require(j.checks.evidence(j.s) == expected["review"]["evidence"], "Evidence changed")
        artifacts = j.checks.artifacts(j.s)
        for name, raw in artifacts.items():
            blob = self.run("git", "hash-object", "-w", "--stdin", data=raw).decode().strip()
            self.git("update-index", "--add", "--cacheinfo", f"100644,{blob},{self.dir}/{name}")
        paths = [self.dir + "/" + name for name in artifacts]
        require(set(self.git("diff", "--cached", "--name-only").splitlines()) == set(paths),
                "Unexpected files in evidence commit")
        self.git("commit", "-m", "Preserve the verification evidence for the draft")
        # Journals of published drafts already use the name "images" for this commit.
        saved = report["images"] = self.git("rev-parse", "HEAD")
        self.git("restore", "--staged", "--source=HEAD^", "--", *paths)
        self.git("commit", "-m", "Keep the comparison in PR history only")
        head = report["head"] = self.git("rev-parse", "HEAD")
        j.j.save()
        require(self.git("rev-parse", "HEAD^{tree}") == code and self.git("rev-parse", "HEAD~3") == self.base
                and self.git("branch", "--show-current") == self.source and
                set(self.git("diff", "HEAD", "--name-only").splitlines()) == dev.permitted_background(self.root,j.p)
                and not self.git("ls-files", "--others", "--exclude-standard"), "Unexpected publication tree")
        self.remote()
        j.validate(j.publication_stage())
        self.git("push", "--no-follow-tags", "--force-with-lease=refs/heads/" + self.source + ":",
                 "origin", head + ":refs/heads/" + self.source)
        for name, raw in artifacts.items():
            blob = self.api("/contents/" + self.dir + "/" + name + "?ref=" + saved)
            require(base64.b64decode(blob["content"]) == raw, "Remote evidence mismatch")
        j.validate(j.publication_stage())
        pr = self.api("/pulls", dict(title=expected["title"], head=self.source, base=self.target,
                                    draft=True, body=self.body(saved)))
        require(pr["draft"] and pr["head"]["sha"] == head and pr["base"]["sha"] == self.base and
                pr["base"]["ref"] == self.target and pr["state"] == "open", "Verify remote PR before continuing")
        if self.review_rule:
            github_review.verify_author(self.review_rule, pr)
            report["github_review"] = dict(self.review_rule)
        report.update(number=pr["number"], url=pr["html_url"], confirmed=utc())
        j.j.save()
        return report
