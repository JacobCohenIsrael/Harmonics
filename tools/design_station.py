"""A standalone visual decision before implementation. Only validated style data crosses into Unity."""
import argparse
import json
import re
from pathlib import Path
import threading
import time
import webbrowser

from board_connections import ReadError, require
from board_job import private_file
import development as dev
import unity_evidence
import project
from stage_flow import utc
from station_web import Panel, Dashboard
from unity_host import UnityHost
from ticket_board import field
import trello_board
import worker_roles

SLOTS = ("A","B","C")


def validate(answer):
    require(isinstance(answer, dict) and set(answer) == set(SLOTS), "Expected three alternatives")
    for slot, item in answer.items():
        require(isinstance(item, dict) and set(item)=={"name","reason","ink","panel","size","bold"},
                "Unexpected design fields")
        require(all(isinstance(item[k],str) and re.fullmatch("[0-9a-fA-F]{6}",item[k]) for k in ("ink","panel"))
                and type(item["size"]) is int and 40 <= item["size"] <= 52 and type(item["bold"]) is bool,
                "Invalid style parameters")
        for key,limit in (("name",42),("reason",220)):
            require(isinstance(item[key],str) and 0 < len(item[key]) <= limit and item[key].isprintable(),
                    "Invalid design caption")
    require(answer["A"]["panel"].upper()=="FFFFFF" and
            max(bytes.fromhex(answer["B"]["panel"])) <= 105 and
            len({i["ink"].upper() for i in answer.values()}) == 3, "Design brief mismatch")
    return answer


def values(answer):
    # Never interpolate names, descriptions, commands or file paths supplied by a worker.
    validate(answer)
    return [f'{item["ink"]},{item["panel"]},{item["size"]},{int(item["bold"])}' for item in
            (answer[slot] for slot in SLOTS)]


def source(info):
    root=Path(info["worktree"]).resolve(strict=True)
    require(dev.git(root,"rev-parse","HEAD")==info["base"] and
            Path(dev.git(root,"rev-parse","--show-toplevel")).resolve()==root, "Wrong source revision")
    return {key:dev.digest((root/key).read_bytes()) for key in info["files"]}


class Study:
    def __init__(self,name):
        require(re.fullmatch("[a-z0-9-]+",name), "Bad study name")
        self.name=name
        self.p=private_file("designs",name)
        self.folder=project.HOME/"evidence"/name
        self.ui=Panel(dict(workflow="design", title=self.p["title"], card=self.p["url"],
                           messages=self.p["messages"], labels=self.p["labels"], profile=self.p["profile"],
                           revision=self.p["base"][:9], summary=self.p["summary"]))

    def place(self):
        """The board, ticket and stage of this study. Studies saved without a project belong to Trello."""
        p=self.p
        if "project" not in p:
            return trello_board.earlier_study(p)
        board=project.load_project(p["project"])
        ticket,stages=board.bind(dict(p,stages={"stage":p["stage_id"]}))
        return board,ticket,stages["stage"]

    def check(self,board=True):
        p=self.p
        require(private_file("designs",self.name)==p and source(p)==p["files"], "Scope changed")
        require(not (self.folder/"revoked").exists(), "Study revoked")
        if board:
            source,ticket,stage=self.place()
            source.needs("ticket")
            require(source.watched(), "Different project")
            c=source.ticket(ticket)
            require(c["id"]==ticket and c["title"]==p["title"] and c["stage"]==stage and
                    c["description"]==p["description"] and
                    c["closed"] is False and c["complete"] is False and c["url"]==p["url"],
                    "Task changed. Reconcile before continuing.")

    def propose(self,key):
        scope=dev.digest(self.p)
        require(key==scope, "Use the reviewed study binding")
        require(self.p.get("provider") in worker_roles.ACTORS and isinstance(self.p.get("profile"),dict),
                "Name the provider and model for this study")
        worker_roles.exact_model(self.p["profile"].get("model"))
        self.check()
        with (self.folder/"design-start.json").open("x") as f:
            json.dump(dict(started=utc(),scope=scope),f)
        meta,answer=dev.session(self.p["provider"],self.p["profile"],self.p["brief"],210)
        dev.atomic(self.folder/"proposal.json",json.dumps(dict(meta=meta,scope=scope,options=answer)).encode())
        validate(answer)
        print("Three alternatives received",meta["model"])

    def options(self):
        data=json.loads((self.folder/"proposal.json").read_bytes())
        require(data["scope"]==dev.digest(self.p), "Different proposal scope")
        validate(data["options"])
        return data

    def author(self):
        """The model that wrote the options. Studies saved without a provider were approved for Codex."""
        actor=worker_roles.ACTORS.get(self.p.get("provider","codex"))
        meta=self.options()["meta"]
        require(actor and meta.get("actor",actor)==actor and isinstance(meta.get("model"),str),
                "Design receipt does not match its study")
        return dict(actor=actor,model=meta["model"])

    def render(self,approval):
        self.check()
        data=self.options()
        template=(self.folder/"preview.cs").read_bytes()
        require(approval==dev.digest([data,dev.digest(template)]) and template.count(b"__STYLES__")==1,
                "Trusted local renderer and proposal must both match")
        code=template.replace(b"__STYLES__",";".join(values(data["options"])).encode())
        script=self.folder/"render.cs"
        dev.atomic(script,code)
        p=self.p
        root=Path(p["worktree"])
        def verify():
            self.check(False)
            require(script.read_bytes()==code,"Renderer changed")
        with UnityHost(root,self.folder,check=verify) as host:
            raw=host.command("script","eval","--file",str(script),"--result-only",timeout=150,verify=verify)
        dev.atomic(self.folder/"measurements.json",raw)
        self.check(False)
        checks=json.loads(raw)
        require(len(checks)==8 and {m["key"] for m in checks} ==
                {s+str(n) for s in ("original",*SLOTS) for n in (0,1)} and
                all(m["lines"]==1 and m["clipped"] is False and m["hidden"] is True
                    and m["pointSize"]>0 for m in checks),
                "One or more previews failed layout verification")
        images=self.images()
        record=dict(options=dev.digest(data),renderer=dev.digest(code),images=images,
                    checks=checks,rendered=utc(),scope=approval)
        dev.atomic(self.folder/"renders.json", json.dumps(record).encode())
        print("Rendered", len(images), "measured samples")

    def images(self):
        images={slot+str(n): unity_evidence.png(self.folder/(slot+str(n)+".png"))
                for slot in ("original", *SLOTS) for n in (0,1)}
        require(len({tuple(i["size"]) for i in images.values()})==1 and
                len({i["sha256"] for i in images.values()})==8, "Missing or duplicate previews")
        return images

    def review(self):
        data=self.options()
        rendered=json.loads((self.folder/"renders.json").read_bytes())
        require(rendered["options"]==dev.digest(data) and self.images()==rendered["images"],
                "Preview changed")
        for key,meta in rendered["images"].items():
            img=(self.folder/(key+".png")).read_bytes()
            require(dev.digest(img)==meta["sha256"],"Image changed")
            self.ui.images["/"+key]=img
        binding=dev.digest([data,rendered])
        self.ui.update(designs=data["options"], measurements=rendered["checks"],
                       worker=data["meta"], rendered=rendered["rendered"])
        dest=self.folder/"selection.json"
        if dest.exists():
            saved=json.loads(dest.read_bytes())
            require(saved["binding"]==binding,"Existing choice is for different evidence")
            self.ui.update(choice=saved["choice"],mode="complete")
            return
        response=self.ui.ask("Choose a direction","Record design choice","No game write",binding,"design")
        self.check()
        require(rendered["images"]==self.images() and self.options()==data,"Preview changed after display")
        chosen=response["choice"]
        style=None
        if chosen in SLOTS:
            style=dict(data["options"][chosen])
            style["size"]=max(m["pointSize"] for m in rendered["checks"] if m["key"].startswith(chosen))
        with dest.open("x",encoding="utf8") as f:
            json.dump(dict(binding=binding,card=field(self.p,"ticket"),base=self.p["base"],choice=chosen,
                           style=style,time=utc(),permission="preference-only"),f,indent=2)
        self.ui.update(choice=chosen,mode="complete")

    def show(self,port):
        def worker():
            try:
                self.review()
            except Exception as exc:
                self.ui.update(mode="blocked",gate=None,message=str(exc) if isinstance(exc,ReadError) else type(exc).__name__)
        with Dashboard(port,self.ui) as server:
            url=server.origin+"/#"+server.token
            dev.atomic(self.folder/"launch.url.txt",url.encode())
            threading.Thread(target=worker,daemon=True).start()
            webbrowser.open(url)
            server.timeout=1
            end=time.monotonic()+86400
            while time.monotonic()<end:
                server.handle_request()


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name")
    parser.add_argument("step",choices=("propose","render","show"))
    parser.add_argument("--approve")
    parser.add_argument("--port",type=int,default=4318)
    args=parser.parse_args()
    study=Study(args.name)
    if args.step=="show":
        study.show(args.port)
    elif args.step=="propose":
        study.propose(args.approve)
    else:
        study.render(args.approve)
