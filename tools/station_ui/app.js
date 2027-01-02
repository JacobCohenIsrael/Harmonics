"use strict";
const el=id=>document.getElementById(id);
const show=(id,visible)=>{el(id).hidden=!visible};
const put=(id,value)=>{el(id).textContent=value};
const node=(tag,value)=>{const n=document.createElement(tag);n.textContent=value;return n};
const token=location.hash.slice(1)||sessionStorage.getItem("station");
if(location.hash){history.replaceState(null,"","/");sessionStorage.setItem("station",token)}
let state={},sending=false,loaded="",last="",expires=null;
async function request(path,body){
  const options={headers:{Authorization:"Bearer "+token},cache:"no-store",redirect:"error"};
  if(body){options.method="POST"; options.body=JSON.stringify(body);options.headers["Content-Type"]="application/json"}
  const r=await fetch(path,options);
  if(!r.ok)throw Error(r.status===403?"This tab has no active key. Reopen the station using its local launcher. An address copied from another tab cannot authorize decisions.":r.status===409?"This decision is no longer available. Refresh to see the current step.":"Station returned "+r.status);
  return r;
}
function error(message){put("error",message);show("error",true);show("loader",false);el("yes").disabled=true}
const verdicts=()=>[...el("verdict").querySelectorAll("select")];
function choices(checks){
  el("verdict").replaceChildren(...checks.map(check=>{
    const label=node("label",check.label),select=document.createElement("select");
    select.name=check.id;select.onchange=valid;
    for(const [value,text] of [["","Select a result"],["passed","Passed on this revision"],["waived","Explicitly waive"]]){
      const option=node("option",text);option.value=value;select.append(option);
    }
    label.append(select);return label;
  }));
}
function valid(){
  el("yes").disabled=sending||!state.gate||(state.gate.kind==="play"&&!verdicts().every(x=>x.value));
}
function tick(){
  const ms=expires-Date.now();
  put("timer",!expires?"60 min · starts on approval":state.mode==="complete"?"Shift complete":ms<=0?"Expired":Math.ceil(ms/60000)+" min remaining");
}
function render(s){
  show("loader",false);show("app",true);
  put("title",s.title);put("ticket",s.board+" ↗");el("ticket").href=s.card;put("name",s.station);
  put("repo",s.branch);expires=Date.parse(s.expires);tick();
  show("pr",!!s.pr);if(s.pr)el("pr").href=s.pr;
  const labels={waiting:"Your decision",working:"Running",stopping:"Stopping",stopped:"Stopped",interrupted:"Interrupted",blocked:"Blocked",complete:"Complete",starting:"Connecting"};
  el("beacon").className="badge "+s.mode;put("beacon",s.gate?.kind==="feedback"?"Awaiting tester":labels[s.mode]);
  show("stop",["waiting","working"].includes(s.mode));
  el("path").replaceChildren(...s.stages.map((label,i)=>{
    const li=document.createElement("li");const done=i<s.step||s.mode==="complete";
    li.className=done?"done":i===s.step?"current":"";
    li.append(node("b",done?"✓":i+1),node("span",label));return li;
  }));
  const gate=s.gate;
  if(gate?.nonce!==state.gate?.nonce)choices(s.acceptance||[]);
  put("kind",gate?.kind==="feedback"?"PLAYTESTING":gate?"PERMISSION REQUEST":s.mode==="complete"?"HANDOFF CONFIRMED":"STATION STATUS");
  put("action",gate?.title||s.message||"Connecting");
  put("detail",gate?.detail||(s.mode==="blocked"?"No automatic retry. Inspect the station log and current source before restarting.":s.mode==="complete"?"The card is at the final pilot gate. No merge was requested.":s.mode==="working"?"You can leave this tab open. Updates appear automatically.":"No new operations will start."));
  put("openproject",s.playtest||"");show("openplay",!!s.playtest&&!!s.can_playtest&&["feedback","play"].includes(gate?.kind));
  show("confirm",!!gate&&gate.kind!=="feedback");show("verdict",gate?.kind==="play");
  if(gate){put("yes",gate.action);put("key","One use · "+gate.binding.slice(0,12));el("key").title=gate.binding}
  put("description",s.description);
  show("design",!!s.treatment&&!s.after);
  put("style",s.treatment||"");
  show("saved",!!s.serialized);put("actual",s.serialized||"");
  put("inputs",[s.brief,"","Allowed edits",...s.files,...(s.preserved?["","Preserve unchanged",...s.preserved]:[]),"","Additional context",...s.context,"",s.runtime,s.worktree,s.repo+" → "+s.target,"Base "+s.base,"Operator "+s.operator].join("\n"));
  show("diff",gate?.kind==="patch");show("pdetail",!!s.patch&&gate?.kind!=="patch");
  put("changes",s.patch||"");put("oldpatch",s.patch||"");
  show("publication",gate?.kind==="draft");put("body",s.draft_body||"");
  show("evidence",!!s.after);show("pictures",!!s.pictures);show("comparison",!!s.comparison);put("comparison",s.comparison||"");put("caption",s.capture+(s.after?.count?" · "+(s.after.passed<s.after.count?s.after.passed+" of "+s.after.count+" checks passed, "+(s.after.count-s.after.passed)+" failed":s.after.count+" checks passed"):""));
  el("workers").replaceChildren(...s.workers.map((profile,i)=>{
    const name=profile.actor, actual=s.results.findLast(r=>r.role===profile.role)??s.results[i];
    const item=document.createElement("div"), detail=document.createElement("div");
    detail.append(node("strong",name+" · "+(i?"Review":"Implementation")),node("small",(actual?.model||profile.model)+" · "+profile.effort+" · "+(actual?.basis||"planned")));
    item.append(node("b",profile.provider==="claude"?"CL":"CX"),detail);return item;
  }));
  put("independence",s.independence||"");
  el("feed").replaceChildren(...s.events.slice().reverse().map(ev=>{
    const li=document.createElement("li");li.append(node("time",ev.at.slice(11,19)),node("span",ev.text));return li;
  }));
  state=s;valid();
}
async function refresh(){
  if(sending)return;
  try{
    const s=await (await request("/state")).json();
    if(s.treatment&&!s.after&&!el("reference0").src){
      const refs=await Promise.all(["reference0","reference1"].map(async n=>(await request("/"+n)).blob()));
      refs.forEach((b,i)=>el("reference"+i).src=URL.createObjectURL(b));
    }
    if(s.after&&s.pictures&&loaded!==s.base){
      for(const name of ["before","after"]){
        const image=await (await request("/"+name)).blob();
        if(el(name).src.startsWith("blob:"))URL.revokeObjectURL(el(name).src);
        el(name).src=URL.createObjectURL(image);
      }
      loaded=s.base;
    }
    if(sending)return;
    show("error",false);
    const next=JSON.stringify(s);if(last!==next){render(s);last=next}else valid();
  }catch(e){error(e.message)}
}
async function decide(stop,openProject=false){
  if(sending)return;
  const g=state.gate;
  if(stop&&!confirm("Stop the shift? An operation already in progress may finish. No further actions will be authorized."))return;
  if(!stop&&!g)return;
  const payload=stop?{stop:true}:{nonce:g.nonce,binding:g.binding};
  if(openProject)payload.open_playtest=true;
  else if(!stop&&g.kind==="play")payload.checks=Object.fromEntries(verdicts().map(x=>[x.name,x.value]));
  sending=true;valid();
  try{await request("/decision",payload)}catch(e){error(e.message)}
  finally{sending=false;last="";await refresh()}
}
el("openproject").onclick=()=>decide(false,true);
el("yes").onclick=()=>decide(false);el("stop").onclick=()=>decide(true);
setInterval(tick,1000);
async function poll(){await refresh();setTimeout(poll,1500)}
poll();
