// Private equity page (templates/private_equity.html). Plain script, no build
// step: the provider lookup, over static/private_equity_lookup.json. Every
// string from the bundle goes in with textContent.
(function(){
const ROOT=document.getElementById('lookup-form');
if(!ROOT)return;
const $=id=>document.getElementById(id);
const OUT=$('lookup-results'),STATUS=$('lookup-status'),STATE=$('lookup-state'),KIND=$('lookup-kind'),NAME=$('lookup-name');
const KINDS={H:'Hospital',C:'Hospice',A:'Home health agency'};
const MAX=40;
let DATA=null,loading=null;
const el=(tag,cls,text)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(text)n.textContent=text;return n;};
function load(){
  if(!loading)loading=fetch(ROOT.dataset.src).then(r=>{if(!r.ok)throw new Error(r.status);return r.json();}).then(d=>{DATA=d;});
  return loading;
}
function line(li,bold,rest,href,linkText){
  const p=el('p');p.append(el('b','',bold));if(rest)p.append(' '+rest);
  if(href&&href.startsWith('https://')){const a=el('a','',linkText);a.href=href;p.append(' ',a,'.');}
  li.append(p);
}
function show(){
  OUT.replaceChildren();
  const st=STATE.value,k=KIND.value,q=NAME.value.trim().toLowerCase();
  if(!st){STATUS.textContent='Pick a state to search.';return;}
  const hits=DATA.providers.filter(p=>p.s===st&&(!k||p.t===k)&&(!q||(p.n+' '+(p.o||'')+' '+p.c).toLowerCase().includes(q)));
  if(!hits.length){STATUS.textContent=ROOT.dataset.none;return;}
  STATUS.textContent=hits.length>MAX?`Showing ${MAX} of ${hits.length}. Add a name or city to narrow it.`:`${hits.length} found. A provider that isn't here may still be private equity-owned.`;
  for(const p of hits.slice(0,MAX)){
    const li=el('li','pe-hit');
    li.append(el('h4','',p.n));
    li.append(el('p','dw-note',`${KINDS[p.t]}, ${p.c}, ${p.s}${p.o?'. Enrolled as '+p.o:''}`));
    if(p.f)for(const i of p.f){const s=DATA.firms[i];line(li,`Owned through ${s.firm}, a private equity firm.`,`It owns ${s.company}. Confirmed:`,s.url,'our source');}
    if(p.e)line(li,'Estimated private equity-owned.',"An owner on its Medicare record looks like a private equity fund. We haven't confirmed the firm, so we don't name it.");
    if(p.y)line(li,'Told Medicare it has a private equity owner.','Self-reported.');
    if(p.k)line(li,'On a research list of private equity-owned hospitals,',`from a ${p.k} sale. The list shows no later sale.`);
    OUT.append(li);
  }
}
function run(){STATUS.textContent='Loading the list.';load().then(show,()=>{STATUS.textContent="The list didn't load. Reload the page to try again.";});}
ROOT.addEventListener('submit',e=>{e.preventDefault();run();});
STATE.addEventListener('change',run);KIND.addEventListener('change',()=>{if(STATE.value)run();});
let t;NAME.addEventListener('input',()=>{clearTimeout(t);t=setTimeout(()=>{if(STATE.value)run();},250);});
})();
