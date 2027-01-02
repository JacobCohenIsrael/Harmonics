"use strict";
const el=id=>document.getElementById(id);
function child(parent,tag,text,cls=""){
  const n=document.createElement(tag);
  n.className=cls;n.textContent=text;parent.append(n);return n;
}
const token=location.hash.slice(1)||sessionStorage.getItem("harmonics.design");
if(location.hash){history.replaceState(null,"","/");sessionStorage.setItem("harmonics.design",token)}
let pending,gate,built=false;
const actions=[];
async function request(path,data){
  const headers={Authorization:"Bearer "+token};
  const options={headers};
  if(data){options.method="POST";headers["Content-Type"]="application/json";options.body=JSON.stringify(data)}
  const result=await fetch(path,options);
  if(!result.ok)throw Error(result.status===403?"Use the private tab opened by the Harmonics launcher.":"Request declined. Refresh to check the current decision.");
  return result;
}
function offer(button,code,name){
  actions.push(button);
  button.onclick=()=>{
    if(!gate)return;
    pending={binding:gate.binding,nonce:gate.nonce,choice:code};
    el("confirm").querySelector("h2").textContent=code==="none"?"Decline all three?":"Choose "+name+"?";
    el("confirm").showModal();
  };
}
async function build(s){
  el("title").textContent=s.title;
  el("summary").textContent=s.summary;
  if(new URL(s.card).protocol==="https:"){el("link").href=s.card;el("link").hidden=false}
  el("meta").textContent=[s.worker.actor,s.worker.model,s.worker.effort+" effort ("+s.worker.basis+")","Revision "+s.revision,new Date(s.rendered).toLocaleString()].join("  ·  ");
  const sizes=[...new Set(s.measurements.filter(m=>!m.key.startsWith("original")).map(m=>m.pointSize))];
  el("fit").textContent="All eight samples fit on one line and hide when cleared. Rendered alternatives use "+sizes.join(" / ")+" pt after fitting the longer text.";
  const jobs=[];
  for(const key of ["original","A","B","C"]){
    const item=s.designs[key];
    const name=item?item.name:"Current HUD";
    const card=child(el("grid"),"article","");card.id="slot-"+key;
    const heading=child(card,"h3","");
    child(heading,"b",item?key:"–");child(heading,"span",name);
    for(const [n,label] of s.labels.entries()){
      child(card,"div",label.toUpperCase(),"tag");
      const zoom=child(card,"button","","shot");
      const img=child(zoom,"img","");img.alt=name+" — "+s.messages[n];
      jobs.push(request("/"+key+n).then(r=>r.blob()).then(b=>{img.src=URL.createObjectURL(b);return img.decode()}));
      zoom.onclick=()=>{
        const d=el("zoom");d.querySelector("h2").textContent=name+" · "+label;
        const large=d.querySelector("img");large.src=img.src;large.alt=img.alt;d.showModal();
      };
    }
    child(card,"p",item?item.reason:"The existing treatment is the reference for both messages.");
    if(item)offer(child(card,"button","Choose "+key,"choose"),key,name);
  }
  await Promise.all(jobs);
  offer(el("decline"),"none","");el("study").hidden=false;built=true;
}
el("size").onchange=()=>{el("grid").className=el("size").value};
el("zoom").querySelector("button").onclick=()=>el("zoom").close();
el("cancel").onclick=()=>el("confirm").close();
function stop(message){
  el("status").textContent=message;gate=null;
  actions.forEach(a=>a.disabled=true);
}
el("save").onclick=async()=>{
  el("confirm").close();stop("Checking the card and preview fingerprints…");
  try{await request("/decision",pending);await refresh()}catch(e){stop(e.message)}
};
async function refresh(){
  const s=await (await request("/state")).json();
  if(s.mode==="blocked"){stop("Review paused · "+s.message);return}
  if(s.designs&&!built)await build(s);
  if(s.mode==="complete"){
    stop(s.choice==="none"?"No direction selected · Review closed":"Choice recorded · "+s.designs[s.choice].name);
    el("slot-"+s.choice)?.classList.add("chosen");return;
  }
  if(s.mode==="waiting"&&s.gate?.kind==="design"){
    gate=s.gate;actions.forEach(a=>a.disabled=false);
    el("status").textContent="Waiting for your choice   /   8 Unity captures   /   No game edits";return;
  }
  setTimeout(()=>refresh().catch(e=>stop(e.message)),1000);
}
refresh().catch(e=>stop(e.message));
