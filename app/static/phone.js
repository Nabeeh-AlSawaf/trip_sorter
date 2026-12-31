/* Send to phone: a QR code for the chosen files, and splitting one person into groups. */
(()=>{
let on=false,timer=null;
document.head.append(el('style',{},`.qr{display:grid;grid-template-columns:auto 1fr;gap:22px;align-items:start}.qr img{max-width:100%;border-radius:10px;image-rendering:pixelated}.qr ol{margin:0 0 14px;padding-left:20px}.qr li{margin-bottom:7px}
@media(max-width:700px){.qr{grid-template-columns:1fr}}`));
function light(d){on=d.on;let b=$('#phoneon');if(!on)return b?.remove();
 if(!b){b=el('button',{className:'nav',id:'phoneon',title:'Shows the QR code again',onclick:act(async()=>show(await api('phone')))},el('span',{style:'color:var(--acc)'},'Sharing with phone'),el('small',{}));$('#mini').after(b)}
 b.querySelector('small').textContent=num(d.n)}
/* Stops by itself after a while, so the sidebar has to ask now and then. */
setInterval(()=>{if(on&&!document.hidden)api('phone').then(light).catch(()=>{})},10000);
window.addEventListener('load',()=>api('phone').then(light).catch(()=>{}));

window.sendPhone=async body=>{show(await api('phone/start',body))};
function show(d){
 light(d);if(!d.on)return toast('Sharing has ended. Select the files again.',1);
 document.querySelector('#phone')?.close();clearInterval(timer);
 const say=el('p',{style:'min-height:21px',role:'status'}),line=x=>{say.textContent=!x.opened?'Waiting for your phone.':x.sent?`${num(x.sent)} of ${num(x.n)} ${x.n===1?'download':'downloads'} started${x.busy?', still sending.':'. All that were started are done.'}`:'Your phone has opened the page.';say.style.color=x.opened?'var(--ok)':''};
 const pick=el('select',{'aria-label':'Network',onchange:act(async()=>show(await api('phone/start',{ip:pick.value})))},d.addresses.map(a=>el('option',{value:a.ip},`${a.name} (${a.ip})`)));pick.value=d.ip;
 const D=el('dialog',{id:'phone',onclose:()=>{clearInterval(timer);D.remove()}},el('h3',{},`Send ${num(d.n)} ${d.n===1?'file':'files'} to your phone`),
  el('div',{className:'qr'},el('img',{src:d.qr,alt:'QR code with the address '+d.url}),el('div',{},el('ol',{},el('li',{},'Connect the phone to the same Wi-Fi or router as this PC.'),el('li',{},'Point its camera at the code and open the link.'),el('li',{},d.n===1?'Tap Save.':'Tap Save all.')),
   el('p',{className:'dim'},`${size(d.size)}, the original files with their dates and places.`),say,
   d.addresses.length>1&&el('label',{className:'dim',style:'display:grid;gap:5px;margin-bottom:12px'},'If the page does not open, try another network',pick),
   el('details',{},el('summary',{className:'dim'},'The page does not open'),el('p',{className:'dim'},'Windows asks once whether TripSorter (Python) may use the network. Allow it for private networks. If a VPN is on, on the PC or the phone, switch it off for a moment. A guest Wi-Fi usually does not work.'),el('p',{className:'path',style:'user-select:text'},d.url)))),
  el('p',{className:'dim'},'Only these files are shared, and only with someone who has this code. It ends when you press Stop, quit TripSorter, or after 45 minutes without use.'),
  el('div',{className:'bar',style:'margin:14px 0 0;justify-content:flex-end'},el('button',{title:'Downloads go on. The sidebar shows that sharing is on',onclick:()=>D.close()},'Hide'),el('button',{className:'pri',onclick:act(async()=>{await api('phone/stop',{});light({on:false});D.close()})},'Stop sharing')));
 line(d);document.body.append(D);D.showModal();
 timer=setInterval(async()=>{try{const x=await api('phone');if(!x.on){light(x);D.close();return}line(x)}catch{}},1500)}

const btn=(t,f,at={})=>el('button',{...at,onclick:act(f)},t);
{const base=selbar;selbar=function(){base();if(picked.size)$('#sel .pri')?.after(btn('Send to phone',()=>sendPhone({ids:[...picked]})))}}
{const base=draw;draw=function(m){base(m);[...document.querySelectorAll('#info .bar')].find(b=>b.textContent.includes('Show in folder'))?.append(btn('Send to phone',()=>sendPhone({ids:[m.id]})))}}
{const base=lib;lib=async function(){await base();const e=[...document.querySelectorAll('#main>.bar .pri')].find(b=>b.textContent==='Export these files');
 if(e&&page==='lib'&&!$('#phoneall'))e.before(btn('Send to phone',()=>{if(!total?.total.n)throw Error('There are no files here');return sendPhone({filter:Object.fromEntries(Object.entries(F).filter(([,v])=>v!==null&&v!==''))})},{id:'phoneall',title:'Sends everything shown here, up to 500 files'}))}}
{const base=watch;watch=function(id,draft){base(id,draft);if(!draft)$('.watch .bar .sp')?.after(btn('Send to phone',()=>sendPhone({highlight:id})))}}
{const base=story;story=function(h){const s=base(h);if(h.ready)[...s.querySelectorAll('button')].find(b=>b.textContent==='Show in folder')?.after(btn('Send to phone',()=>sendPhone({highlight:h.id})));return s}}

/* ---------- splitting a person ---------- */
{const base=person;person=async function(){await base();const p=S.people.find(x=>x.id===pid);if(page!=='person'||!p||$('#splitp')||!$('#main .bar .sp'))return;
 $('#main .bar .sp').after(btn('Split into groups',async()=>go('split',pid),{type:'button',id:'splitp',title:'For when two people ended up under one name'}))}}
PAGES.split=async()=>{
 const id=pid,p=S.people.find(x=>x.id===id);if(!p)return go('lib');const M=$('#main');M.replaceChildren(el('p',{className:'dim'},'Sorting the faces by who looks alike.'));
 const d=await api(`people/${id}/groups`);if(page!=='split'||pid!==id)return;chosen.clear();lastFace=null;notWho=null;$('#sel').hidden=true;
 const part=(title,list,lead)=>{if(!list.length)return;const g=faceGrid(list,36),n=el('input',{list:'names',placeholder:'Who is this?',size:14,autocomplete:'off','aria-label':'Name for this group'});
  const b=el('button',{},''),mine=()=>[...g.box.querySelectorAll('.face.sel')].map(f=>f._id),paint=()=>{const k=mine().length;b.textContent=k?`Move ${num(k)} selected`:lead?'Move all of them':`Move these ${num(list.length)}`;b.disabled=!!lead&&!k};
  g.box.addEventListener('click',()=>setTimeout(paint));g.all.addEventListener('click',()=>setTimeout(paint));
  const f=el('form',{style:'display:flex;gap:6px',onsubmit:act(async()=>{const name=n.value.trim();if(!name)throw Error('Type or choose a name first');const s=mine(),ids=s.length?s:list.map(x=>x[0]);
   const r=await api(`people/${id}/split`,{tracks:ids,name});await sync();const who=pname(r.id);S.people.some(x=>x.id===id)?await PAGES.split():go('person',r.id);
   toast(`${num(ids.length)} ${ids.length===1?'face':'faces'} moved to ${who}.`,0,12000);$('#toast').append(' ',el('button',{style:'margin-left:10px',onclick:act(async()=>{await api('faces/undo',{now:true});$('#toast').hidden=true;await sync();if(page==='split')await PAGES.split();else if(page==='person')go('person',id)})},'Undo'))})},n,b);
  paint();return el('section',{className:'cl fr'},el('div',{className:'bar',style:'width:100%;margin:0'},el('b',{},title),el('span',{className:'dim'},num(list.length)),g.all,el('span',{className:'sp'}),f,g.more),g.box)};
 M.replaceChildren(el('div',{className:'bar'},el('button',{onclick:()=>go('person',id)},'Back'),el('h3',{},`Split ${p.name}`)),
  el('p',{className:'dim'},`The faces under this name, sorted by who looks alike. One person can fill several groups, for example with and without sunglasses. Give a new or existing name to every group that is not ${p.name}, and leave the others.`),
  d.groups.length<2&&el('div',{className:'cl'},'These faces all look like one person. If a few are wrong, select them below and move just those.'),
  d.groups.map((g,i)=>part(`Group ${i+1}`,g)),part('On their own',d.rest,true),part('Too unclear to sort',d.unclear,true))};
})();
