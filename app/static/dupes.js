/* Clean up duplicates: groups of near-identical shots, a side-by-side view, and the review folder. */
{
document.head.append(el('style',{},`
.dg{background:var(--side);border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin-bottom:12px}.dg .bar{margin-bottom:8px}
.dcs{display:flex;flex-wrap:wrap;gap:10px}.dc{width:236px;border:2px solid var(--line);border-radius:9px;background:var(--card);overflow:hidden;display:flex;flex-direction:column}.dc.keep{border-color:var(--ok)}
.dc .pic{display:block;position:relative;height:200px;width:100%;padding:0;border:0;border-radius:0;background:#0d0e0f}.dc .pic img{width:100%;height:100%;object-fit:contain;display:block}.dc:not(.keep) .pic img{opacity:.42}
.dc .pic .miss{display:grid;place-items:center;height:100%;padding:10px;white-space:normal;overflow-wrap:anywhere;color:var(--dim);font-size:12px}
.dc .st{position:absolute;left:8px;top:8px;border-radius:5px;padding:2px 8px;font-size:12px;font-weight:600;background:#000c;color:var(--ink)}.dc.keep .st{background:var(--ok);color:#10261a}
.dc .tx{padding:7px 10px 8px;display:grid;gap:1px;font-size:12.5px;color:var(--dim)}.dc .tx b{color:var(--ink);font-weight:500;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.dc .tx .why{color:var(--acc)}.dc .tx .ln{display:flex;justify-content:space-between;align-items:center;gap:6px}
.dgo{position:sticky;top:-16px;z-index:4;background:var(--bg);padding:12px 0 10px;border-bottom:1px solid var(--line);margin-bottom:14px}
#cmp{width:98vw;max-width:none;height:96vh;max-height:none;padding:0;overflow:hidden}#cmp[open]{display:grid;grid-template-rows:auto minmax(0,1fr) auto}#cmp .bar{margin:0;padding:10px 14px}
.cps{display:grid;grid-template-columns:1fr 1fr;gap:4px;min-height:0;background:#000}.cp{overflow:hidden;position:relative;cursor:grab;min-width:0;min-height:0;touch-action:none}.cp img{position:absolute;inset:0;width:100%;height:100%;object-fit:contain;transform-origin:0 0;user-select:none}
.cpt{display:grid;grid-template-columns:1fr 1fr;gap:4px}.cpt>div{padding:10px 14px;display:flex;gap:12px;align-items:center;min-width:0}.cpt .path{min-width:0;flex:1}
.back{display:grid;grid-template-columns:64px minmax(0,1fr) auto auto;gap:12px;align-items:center;padding:5px 0;border-top:1px solid var(--line)}.back img{width:64px;height:44px;object-fit:cover;border-radius:4px;background:var(--card);display:block}`));
const files=n=>`${num(n)} ${n===1?'file':'files'}`,groups=n=>`${num(n)} ${n===1?'group':'groups'}`;
const LV=[['strict','Only near-perfect copies'],['balanced','Balanced'],['loose','Looser']];
let D=null,open=0,tab='find',seen=new Set(),all=false,note=null,shown=0,want=0,viewing=null,watching=null,more=null;
TOOLS.push(['dupes','Clean up duplicates',()=>open?num(open):'']);
const badge=async()=>{open=(await api('dupes/count')).n;if(S)side()};
window.addEventListener('load',()=>badge().catch(()=>{}));
const key=g=>g.id+':'+g.files.map(f=>f.id).join();
const away=g=>g.files.filter(f=>!f.keep);
const here=()=>page==='dupes';

async function run(path,body){         /* start a job and show its progress on this page until it ends */
 const id=(await api(path,body)).id;
 for(;;){const j=(await api('jobs')).find(x=>x.id===id);
  if(here())$('#dst')?.replaceChildren(el('span',{className:'dim'},j.phase+(j.total&&j.state==='running'?`, ${num(j.done)} of ${num(j.total)}`:'')),el('progress',{max:j.total||1,value:j.done,style:'max-width:260px'}),el('button',{onclick:act(()=>api(`jobs/${id}/cancel`,{}))},'Stop'));
  if(j.state!=='running'){$('#dst')?.replaceChildren();if(j.state==='failed')throw Error(j.problems.at(-1)?.error||'That did not work');return j}
  await new Promise(r=>setTimeout(r,350))}}
const look=(level)=>act(async()=>{note=null;try{await run('dupes/find',level?{level}:{})}finally{seen.clear();all=false;await badge();if(here())await PAGES.dupes()}});

PAGES.dupes=async()=>{
 const d=await api('dupes');if(!here())return;D=d;watching?.disconnect();more?.disconnect();
 const seg=(opts,on,f)=>el('div',{className:'seg',role:'group'},opts.map(([v,t])=>el('button',{className:v===on?'on':'','aria-pressed':String(v===on),onclick:f(v)},t)));
 const top=[el('div',{className:'bar'},el('h3',{},'Clean up duplicates'),el('span',{className:'sp'}),(d.aside.n>0||tab==='aside')&&seg([['find','Suggestions'],['aside',`Set aside (${num(d.aside.n)})`]],tab,v=>()=>{tab=v;note=null;PAGES.dupes().catch(e=>toast(e.message,1))})),note&&noteBox()];
 if(tab==='aside')return asideList(top);
 const strict=el('div',{className:'bar'},el('span',{className:'dim'},'Strictness'),seg(LV,d.level,v=>v===d.level?()=>{}:look(v)),d.ran&&el('button',{onclick:look()},'Check again'),el('div',{id:'dst',className:'bar',style:'margin:0'}));
 if(!d.ran)return $('#main').replaceChildren(...top.filter(Boolean),el('div',{className:'empty'},el('h3',{},'Keep the best of every burst'),el('p',{},'TripSorter looks for exact copies and for photos taken moments apart that look the same, and suggests which one to keep. You decide. The rest moves to a separate folder that you can check, put back, or delete yourself.'),el('div',{className:'bar',style:'justify-content:center'},el('button',{className:'pri',onclick:look()},'Look for duplicates')),el('div',{id:'dst',className:'bar',style:'justify-content:center'})));
 const n=d.groups.reduce((a,g)=>a+g.files.length,0);
 const box=el('div',{});shown=0;
 watching=new IntersectionObserver(es=>{for(const e of es)if(e.isIntersecting){const c=e.target;watching.unobserve(c);c._left.delete(c);if(!c._left.size&&here()){seen.add(c._key);total_()}}},{threshold:.6});
 $('#main').replaceChildren(...top.filter(Boolean),strict,
  d.stale&&el('div',{className:'cl'},el('span',{style:'flex:1'},'Files were added, removed or rated since the last check.'),el('button',{onclick:look()},'Check again')),
  d.unrated>0&&el('p',{className:'dim'},`${num(d.unrated)} photos are not rated yet, so only near-perfect copies are found among them. Rate your shots under Highlight videos for better results.`),
  d.groups.length?el('div',{className:'dgo'},el('div',{className:'bar',style:'margin:0 0 6px'},el('b',{id:'dsum'}),el('span',{className:'sp'}),el('button',{id:'dall',onclick:()=>{all=true;total_()}}),el('button',{id:'dgo',className:'pri',onclick:act(confirmMove)})),el('span',{className:'dim',id:'dsee'}))
   :el('div',{className:'empty'},el('h3',{},'Nothing to clean up'),el('p',{},d.level==='loose'?'Nothing in your library looks like a copy or a repeated shot.':'Try a looser setting to see shots that are a little less alike.')),
  d.groups.length>0&&el('p',{className:'dim'},'Click a picture to switch between keeping it and setting it aside. Starred files are always kept.'),box);
 const add=()=>{box.append(...d.groups.slice(shown,shown+15).map(row));shown+=15};
 if(d.groups.length){do add();while(shown<want&&shown<d.groups.length);want=0;const end=el('div',{style:'height:40px'});$('#main').append(end);more=new IntersectionObserver(e=>{if(e[0].isIntersecting&&shown<d.groups.length)add()},{rootMargin:'300px'});more.observe(end);D.n=n;total_()}
};
const counted=()=>D.groups.filter(g=>all||seen.has(key(g)));
function total_(){if(!$('#dgo'))return;
 const c=counted(),m=c.flatMap(away),sz=l=>size(l.reduce((a,f)=>a+f.size,0)),rest=D.groups.length-c.length;
 $('#dsum').textContent=`${groups(D.groups.length)}, ${files(D.n)}, ${sz(D.groups.flatMap(away))} to free`;
 $('#dgo').textContent=m.length?`Move ${files(m.length)} (${sz(m)}) to the review folder`:'Nothing to move yet';$('#dgo').disabled=!m.length;
 $('#dall').hidden=!rest;$('#dall').textContent=`Include all ${groups(D.groups.length)}`;
 $('#dsee').textContent=rest?`Counts only the ${groups(c.length)} you have looked at. Scroll down for the rest.`:'All groups are included.'}
const facts=f=>[f.w&&`${num(f.w)} × ${num(f.h)}`,size(f.size)].filter(Boolean).join(', ');
async function toggle(g,f,after){if(f.fav&&f.keep)throw Error('Starred files are always kept. Remove the star first');
 if(f.keep&&g.files.filter(x=>x.keep).length<2)throw Error('At least one file of the group has to stay. Choose another one to keep first');
 await api('dupes/keep',{id:f.id,keep:!f.keep});f.keep=f.keep?0:1;after();total_();badge().catch(()=>{})}
function row(g){
 const s=el('section',{className:'dg'}),k=key(g);let left=null;
 const paint=()=>{
  const cards=g.files.map(f=>{const c=el('div',{className:'dc'+(f.keep?' keep':'')},
    el('button',{className:'pic',title:f.keep?'Keeping. Click to set aside':'Setting aside. Click to keep','aria-pressed':String(!!f.keep),'aria-label':`${f.keep?'Keep':'Set aside'}: ${f.name}`,onclick:()=>toggle(g,f,paint).catch(e=>toast(e.message,1))},
     f.status==='done'?el('img',{src:'/thumb/'+f.id,alt:''}):el('span',{className:'miss'},'No picture yet'),el('span',{className:'st'},f.keep?'Keep':'Set aside')),
    el('div',{className:'tx'},el('b',{title:f.name},f.name),el('span',{className:'path'},f.folder==='.'?'Library folder':f.folder),el('span',{},facts(f)),
     el('span',{className:'ln'},el('span',{className:'why'},f.reason||''),el('button',{className:'txt',onclick:()=>{viewing=f;openMedia(f.id)}},'Open'))));return c});
  s.replaceChildren(el('div',{className:'bar'},el('b',{},g.exact?`${num(g.files.length)} exact copies`:`${num(g.files.length)} similar shots`),el('span',{className:'dim'},new Date(g.files[0].taken*1000).toLocaleString()),el('span',{className:'sp'}),
    g.files[0].kind==='photo'&&el('button',{onclick:()=>compare(g,paint)},'Compare'),
    el('button',{title:'Leave this group alone and do not suggest it again',onclick:act(()=>keepAll(g))},'Keep all')),el('div',{className:'dcs'},cards));
  if(!seen.has(k)){left=new Set(cards);cards.forEach(c=>{c._left=left;c._key=k;watching.observe(c)})}
  s.querySelectorAll('img').forEach(i=>i.onerror=()=>i.replaceWith(el('span',{className:'miss'},'No picture')))};
 paint();return s}
/* Load the list again without losing the place in it. */
async function redo(){const y=$('#main').scrollTop;want=shown;await PAGES.dupes();if(here())$('#main').scrollTop=y}
V.addEventListener('close',async()=>{const f=viewing;viewing=null;if(!f||!here()||tab!=='find')return;       /* a star given in the viewer decides here too */
 try{await saving;if(!!(await api('media/'+f.id)).fav!==!!f.fav){await badge();if(here())await redo()}}catch(e){toast(e.message,1)}});
async function keepAll(g){const ids=g.files.map(f=>f.id);await api('dupes/keepall',{ids});await badge();
 await redo();
 toast('Kept. This group will not come up again.',0,10000);$('#toast').append(' ',el('button',{style:'margin-left:10px',onclick:act(async()=>{await api('dupes/keepall',{ids,undo:true});$('#toast').hidden=true;await badge();if(here())await PAGES.dupes()})},'Undo'))}

/* ---------- side by side ---------- */
function compare(g,after){
 let a=Math.max(0,g.files.findIndex(f=>f.keep)),b=g.files.findIndex((_,i)=>i!==a),z=1,x=0,y=0,drag=null;
 const d=el('dialog',{id:'cmp',onclose:()=>{d.remove();after()}});
 const imgs=[0,1].map(()=>el('img',{alt:'',draggable:false})),pane=imgs.map(i=>el('div',{className:'cp'},i)),txt=[el('div',{}),el('div',{})],pos=el('span',{className:'dim'}),zo=el('output',{style:'min-width:46px;text-align:right'});
 const place=()=>{const w=pane[0].clientWidth,h=pane[0].clientHeight;x=Math.min(0,Math.max(w*(1-z),x));y=Math.min(0,Math.max(h*(1-z),y));imgs.forEach(i=>i.style.transform=`translate(${x}px,${y}px) scale(${z})`);zo.textContent=Math.round(z*100)+'%'};
 const zoom=(f,cx=pane[0].clientWidth/2,cy=pane[0].clientHeight/2)=>{const n=Math.min(12,Math.max(1,z*f));x=cx-(cx-x)*n/z;y=cy-(cy-y)*n/z;z=n;place()};
 const fill=()=>{[a,b].forEach((k,s)=>{const f=g.files[k],u='/preview/'+f.id;if(!imgs[s].src.endsWith(u))imgs[s].src=u;imgs[s].alt=f.name;
   txt[s].replaceChildren(el('span',{className:'path'},el('b',{},f.name),el('br'),el('span',{className:'dim'},facts(f)+(f.reason?', '+f.reason.toLowerCase():''))),el('button',{style:f.keep?'border-color:var(--ok);color:var(--ok)':'','aria-pressed':String(!!f.keep),onclick:()=>flip(k)},f.keep?'Keeping':'Setting aside'))});
  pos.textContent=`Right: ${b+1} of ${g.files.length}`};
 const flip=k=>toggle(g,g.files[k],fill).catch(e=>toastIn(e.message));
 const say=el('span',{className:'err',role:'status'});let st;const toastIn=m=>{say.textContent=m;clearTimeout(st);st=setTimeout(()=>say.textContent='',5000)};      /* a toast would be hidden behind this window */
 const step=n=>{const L=g.files.length;if(L<3)return;do b=(b+n+L)%L;while(b===a);fill()};
 const side=n=>{const L=g.files.length;do a=(a+n+L)%L;while(a===b&&L>2);if(a===b)b=(a+1)%L;fill()};
 pane.forEach(p=>{p.addEventListener('wheel',e=>{e.preventDefault();const r=p.getBoundingClientRect();zoom(e.deltaY<0?1.2:1/1.2,e.clientX-r.left,e.clientY-r.top)},{passive:false});
  p.addEventListener('pointerdown',e=>{drag=[e.clientX-x,e.clientY-y];p.setPointerCapture(e.pointerId)});p.addEventListener('pointermove',e=>{if(drag){x=e.clientX-drag[0];y=e.clientY-drag[1];place()}});
  ['pointerup','pointercancel'].forEach(t=>p.addEventListener(t,()=>drag=null));
  p.addEventListener('dblclick',e=>{const r=p.getBoundingClientRect();if(z>1){z=1;place()}else zoom(3,e.clientX-r.left,e.clientY-r.top)})});
 d.addEventListener('keydown',e=>{const f={ArrowRight:()=>step(1),ArrowLeft:()=>step(-1),ArrowDown:()=>side(1),ArrowUp:()=>side(-1),'+':()=>zoom(1.4),'=':()=>zoom(1.4),'-':()=>zoom(1/1.4),0:()=>{z=1;place()},k:()=>flip(b)}[e.key];if(f){e.preventDefault();f()}});
 d.replaceChildren(el('div',{className:'bar'},el('button',{onclick:()=>step(-1),disabled:g.files.length<3},'Previous'),el('button',{onclick:()=>step(1),disabled:g.files.length<3},'Next'),pos,el('button',{'aria-label':'Zoom out',onclick:()=>zoom(1/1.4)},'−'),zo,el('button',{'aria-label':'Zoom in',onclick:()=>zoom(1.4)},'+'),el('span',{className:'dim'},'Left and right arrows change the right picture, up and down the left one. Scroll to zoom, drag to move. K switches the right one.'),say,el('span',{className:'sp'}),el('button',{onclick:()=>d.close()},'Close')),el('div',{className:'cps'},pane),el('div',{className:'cpt'},txt));
 document.body.append(d);d.showModal();fill();place()}

/* ---------- moving and putting back ---------- */
async function confirmMove(){
 const ids=counted().flatMap(away).map(f=>f.id),p=await api('dupes/plan',{ids}).catch(async e=>{if(here())await redo();throw e});
 const d=el('dialog',{onclose:()=>d.remove()},el('h3',{},`Move ${files(p.n)} out of the library?`),
  el('p',{},`${files(p.n)}, ${size(p.size)} in total, will move to ${p.folders.length>1?'these folders':'this folder'} on the same drive:`),p.folders.map(f=>el('p',{className:'path',style:'background:#0f1011;border:1px solid var(--line);border-radius:7px;padding:8px 10px;user-select:text'},f)),
  p.reels.length>0&&el('p',{className:'cl'},`Some of these files are used in your highlight ${p.reels.length>1?'videos':'video'} ${p.reels.map(n=>`"${n}"`).join(', ')}. Videos you already made are not affected, but making one again will skip those shots.`),
  el('p',{className:'dim'},'Nothing is deleted, and you can put everything back from the Set aside list. The space is only freed when you delete that folder yourself.'),
  el('div',{className:'bar',style:'margin:18px 0 0;justify-content:flex-end'},el('button',{onclick:()=>d.close()},'Cancel'),el('button',{className:'pri',onclick:act(async()=>{d.close();await moved(await run('dupes/move',{ids,n:p.n,size:p.size}))})},`Move ${files(p.n)}`)));
 document.body.append(d);d.showModal()}
async function moved(j){const r=j.result;note={text:r.moved?`${files(r.moved)} set aside (${size(r.bytes)}).`+(j.state==='cancelled'?' Stopped early.':''):'No file was moved.',batch:r.moved?r.batch:0,problems:j.problems};await after()}
async function after(){await badge();await sync();if(here())await PAGES.dupes()}
const undo=body=>act(async()=>{const j=await run('dupes/putback',body);note={text:`${files(j.result.back)} put back where ${j.result.back===1?'it was':'they were'}.`,problems:j.problems};await after()});
function noteBox(){return el('div',{className:'cl'},el('b',{},note.text),note.problems.length>0&&el('span',{className:'dim'},`${files(note.problems.length)} left where ${note.problems.length===1?'it is':'they are'}.`),el('span',{className:'sp',style:'flex:1'}),note.batch>0&&el('button',{onclick:undo({batch:note.batch})},'Undo'),el('button',{className:'txt',onclick:e=>{note=null;e.target.closest('.cl').remove()}},'Close'),
 note.problems.length>0&&el('div',{style:'flex-basis:100%;max-height:200px;overflow:auto'},note.problems.map(p=>el('p',{className:'path',style:'margin:4px 0'},el('b',{},p.name),' ',el('span',{className:'dim'},p.error)))))}
async function asideList(top){
 const d=await api('dupes/aside');if(!here())return;const L=d.batches.flatMap(b=>b.files),sum=l=>size(l.reduce((a,f)=>a+f.size,0));
 $('#main').replaceChildren(...top.filter(Boolean),el('div',{className:'bar'},el('b',{},L.length?`${files(L.length)}, ${sum(L)}`:'Nothing is set aside'),el('div',{id:'dst',className:'bar',style:'margin:0'})),
  L.length>0&&el('p',{className:'dim'},'These files left your library but are still on your drive. TripSorter never deletes them. When you are sure, delete the folder yourself to free the space.'),
  d.folders.map(f=>el('div',{className:'bar'},el('span',{className:'path'},f),el('button',{onclick:act(()=>api('dupes/folder',{folder:f}))},'Show folder'))),
  d.lost>0&&el('p',{className:'dim'},`${files(d.lost)} set aside earlier ${d.lost===1?'is':'are'} no longer in the review folder, so ${d.lost===1?'it is':'they are'} not listed. If the folder is on a drive that is not plugged in, plug it in and open this page again.`),
  d.batches.map(b=>{const box=el('div',{});let n=0;const btn=el('button',{className:'txt',onclick:()=>add()}),add=()=>{box.append(...b.files.slice(n,n+40).map(f=>el('div',{className:'back'},f.media?el('img',{src:'/thumb/'+f.media,alt:'',loading:'lazy'}):el('i'),el('span',{className:'path'},f.from),el('span',{className:'dim'},size(f.size)),el('button',{'aria-label':'Put back '+f.name,onclick:undo({ids:[f.id]})},'Put back'))));n+=40;btn.hidden=n>=b.files.length;btn.textContent=`Show ${num(b.files.length-n)} more`};add();
   return el('section',{className:'dg'},el('div',{className:'bar'},el('b',{},new Date(b.time*1000).toLocaleString()),el('span',{className:'dim'},`${files(b.files.length)}, ${sum(b.files)}`),el('span',{className:'sp'}),el('button',{onclick:undo({batch:b.id})},'Put all back')),box,btn)}))}
}
