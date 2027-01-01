// Private equity page (templates/private_equity.html). Plain script, no build
// step: the provider lookup, over static/private_equity_lookup.json, and the
// ZIP search, over static/private_equity_practice_zips.json. Every string
// from a bundle goes in with textContent.
(function(){
const $=id=>document.getElementById(id);
const ROOT=$('lookup-form');
if(!ROOT)return;
const OUT=$('lookup-results'),STATUS=$('lookup-status'),STATE=$('lookup-state'),KIND=$('lookup-kind'),NAME=$('lookup-name');
const KINDS={H:'Hospital',C:'Hospice',A:'Home health agency'};
const MAX=40;
const feedback=window.lookupFeedback('private-equity');
const START='Pick a state, or type a name or city.';
const say=(lead,rest,tone,link)=>window.lookupStatus(STATUS,lead,rest,tone,link);
const ready=()=>STATE.value||NAME.value.trim();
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
// A named firm, worded by the share our source gives it.
function owned(s){
  const w=s.with?`, with ${s.with}`:'';
  if(s.stake==='public')return [`${s.company} is publicly traded.`,`${s.firm}, a private equity firm, holds shares in it. Source:`];
  if(s.stake==='minority')return [`${s.firm}, a private equity firm, holds a minority stake in ${s.company}.`,'Source:'];
  if(s.stake==='joint'&&s.with)return [`Jointly owned by ${s.firm}, a private equity firm, and ${s.with}.`,`They own ${s.company}. Source:`];
  if(s.stake==='majority')return [`Owned through ${s.firm}, a private equity firm.`,`It owns ${s.company}. Source:`];
  return [`${s.firm}, a private equity firm, is an owner.`,`It owns or part-owns ${s.company}${w}. Our source doesn't give its share. Source:`];
}
// One deal from the research list, in plain words. Exits are tracked for buyouts only.
const EXITS={I:"its owner's shares began trading on the stock market. The list counts that as private equity leaving, though a firm may keep a stake",P:'passed to another private equity fund or firm',M:'sold to or merged with another company',B:"the list ends this buyout here, with the owner's bankruptcy. A private equity firm may have left earlier",C:'the hospital closed'};
function deal(ul,d){
  const li=el('li');
  if(d.t!=='L')return; // only buyouts are shown
  // A chain is named only from our reviewed list (scripts/private_equity/chain_names.csv).
  li.append(`${d.y}: bought in a private equity buyout${d.cn?(d.cr==='r'?' of '+d.cn:', when '+d.cn+' was sold'):''}.`);
  if(d.u)li.append(' The researchers mark this deal as unclear.');
  if(d.t==='L'){
    if(d.xd)li.append(" What the list says came next didn't match a source we read, so we leave it out.");
    else if(d.xt==='O')li.append(' The list marks this buyout as ongoing, with no later sale.');
    else if(EXITS[d.xt])li.append(` ${d.x?d.x+': ':'Later: '}${EXITS[d.xt]}.`);
    else li.append(" The list doesn't say what happened next.");
  }
  // k: 2 = our source names this hospital, 1 = it covers the buyout as a whole.
  // xd: a source we read disagreed on what came next, and the line above already says so.
  li.append(d.k===2?(d.kx?" We read a source for this hospital's buyout and for what came next.":d.xd?" We read a source for this hospital's buyout.":" We read a source for this hospital's buyout, not for what came next."):d.k===1?" We read a source for the buyout as a whole. This hospital's place in it, and what came next, are from the research list.":" From the research list. We looked for a source for this buyout and found none that confirms it.");
  for(const [href,text] of [[d.a,'Source for the deal'],[d.xl,'Source for what came next']])if(href&&href.startsWith('https://')){const a=el('a','',text);a.href=href;li.append(' ',a,'.');}
  ul.append(li);
}
function show(){
  OUT.replaceChildren();
  const st=STATE.value,k=KIND.value,q=NAME.value.trim().toLowerCase();
  if(!st&&!q){say('',START);return;}
  const hits=DATA.providers.filter(p=>(!st||p.s===st)&&(!k||p.t===k)&&(!q||(p.n+' '+(p.o||'')+' '+p.c).toLowerCase().includes(q)));
  feedback.finished(hits.length>0,q&&[st,k,q].join(' '));
  if(!hits.length){
    const typed=NAME.value.trim();
    say(`No match${typed?` for "${typed}"`:''} ${st?'in '+STATE.selectedOptions[0].text:'in any state'}.`,ROOT.dataset.none,'info',{href:ROOT.dataset.owners,text:'Look up its owner type instead'});
    return;
  }
  say('',hits.length>MAX?`Showing ${MAX} of ${hits.length}. Add a name${st?'':', state'} or city to narrow it.`:`${hits.length} found. A provider that isn't here may still be private equity-owned.`);
  for(const p of hits.slice(0,MAX)){
    const li=el('li','pe-hit');
    li.append(el('h4','',p.n));
    li.append(el('p','dw-note',`${KINDS[p.t]}, ${p.c}, ${p.s}${p.o?'. Enrolled as '+p.o:''}`));
    if(p.f){
      // Two named firms that own one company together share a line.
      const by=new Map();for(const i of p.f){const s=DATA.firms[i];by.set(s.company,[...(by.get(s.company)||[]),s]);}
      for(const [company,ss] of by){
        if(ss.length===2&&ss.every(s=>s.stake==='joint')){
          line(li,`Jointly owned by ${ss[0].firm} and ${ss[1].firm}, both private equity firms.`,`They own ${company}. Source for ${ss[0].firm}:`,ss[0].url,'what we read');
          const href=ss[1].url;if(href&&href.startsWith('https://')){const a=el('a','','what we read');a.href=href;li.lastChild.append(` Source for ${ss[1].firm}: `,a,'.');}
        }else for(const s of ss)line(li,...owned(s),s.url,'our source');
      }
    }
    if(p.e)line(li,'Estimated private equity-owned.',"An owner on its Medicare record has a private equity fund's name. That name alone doesn't show which of the fund's companies owns it, or whether the fund still does, so we name no firm.");
    if(p.y)line(li,'Told Medicare it has a private equity owner.','Self-reported.');
    if(p.k)line(li,'On a research list of private equity-owned hospitals,',`from a ${p.k} sale. The list marks it as ongoing.`);
    if(p.h){
      if(!p.k)line(li,'Bought in a private equity buyout in the past, on a research list.',"A past buyout doesn't show who owns it today.");
      const ul=el('ul','dw-list');for(const i of p.h)deal(ul,DATA.deals[i]);
      li.append(el('p','dw-note','Buyouts the research list records for this hospital:'),ul);
    }
    OUT.append(li);
  }
}
function run(){
  if(!ready()){OUT.replaceChildren();say('',START);return;}
  say('','Loading the list.');feedback.started();
  load().then(show,()=>{feedback.failed();say("The list didn't load.",'Reload the page to try again.','warning');});
}
let t;
ROOT.addEventListener('submit',e=>{
  e.preventDefault();clearTimeout(t);run();
  if(!ready()){say('Nothing to search yet.',START,'warning');NAME.focus();}
});
STATE.addEventListener('change',run);KIND.addEventListener('change',run);
NAME.addEventListener('input',()=>{feedback.typing();clearTimeout(t);t=setTimeout(run,250);});
})();
(function(){
const $=id=>document.getElementById(id);
const FORM=$('zip-form');
if(!FORM)return;
const feedback=window.lookupFeedback('practice-zips');
const IN=$('zip-code'),STATUS=$('zip-status'),OUT=$('zip-results');
const say=(lead,rest,tone)=>window.lookupStatus(STATUS,lead,rest,tone);
let DATA=null,loading=null;
function load(){
  if(!loading)loading=fetch(FORM.dataset.src).then(r=>{if(!r.ok)throw new Error(r.status);return r.json();}).then(d=>{DATA=d;});
  return loading;
}
function show(zip){
  OUT.replaceChildren();
  const rows=DATA.zips[zip],span=`${DATA.first_year} to ${DATA.last_year}`;
  feedback.finished(Boolean(rows),zip);
  if(!rows){say(`No match for ZIP code ${zip}.`,`Brown's data has no records in ZIP code ${zip} for ${span}. That isn't proof there were no sales there: deal databases miss small ones.`,'info');return;}
  const kinds=new Map();let total=0;
  for(const [k,y,n] of rows){const e=kinds.get(k)||{n:0,years:[]};e.n+=n;e.years.push(y);kinds.set(k,e);total+=n;}
  say('',`Brown's data has ${total} ${total===1?'record':'records'} in ZIP code ${zip} for ${span}. It doesn't name the offices, and an office may have been sold or closed since.`);
  for(const [k,e] of kinds){
    const li=document.createElement('li');
    li.textContent=`${DATA.kinds[k]}: ${e.n} ${e.n===1?'record':'records'}, from ${e.years.length===1?'a deal in':'deals in'} ${e.years.join(', ')}.`;
    OUT.append(li);
  }
}
let turn=0; // a slow load must not write over a later search's answer
FORM.addEventListener('submit',e=>{
  e.preventDefault();OUT.replaceChildren();const mine=++turn;
  const zip=IN.value.trim();
  if(!/^\d{5}$/.test(zip)){say('Type a five-digit ZIP code.','','warning');return;}
  say('','Loading the data.');
  feedback.started();
  load().then(()=>{if(mine===turn)show(zip);},()=>{feedback.failed();if(mine===turn)say("The data didn't load.",'Reload the page to try again.','warning');});
});
})();
