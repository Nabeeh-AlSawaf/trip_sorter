/* Favourites (a star per file) and one highlight video per friend. */
document.head.append(el('style',{},`
.tile .st{position:absolute;right:4px;top:4px;padding:0 7px 2px;font-size:19px;line-height:26px;background:#000a;border:0;border-radius:6px;opacity:0}
.tile:hover .st,.tile:focus-within .st,.tile .st.on{opacity:1}.st.on{color:var(--acc)}
.shot .fv{position:absolute;right:11px;top:9px;background:#000b;color:var(--acc);border-radius:4px;padding:0 5px;font-size:14px;pointer-events:none}
.pals{display:grid;grid-template-columns:repeat(auto-fill,minmax(210px,1fr));gap:4px 14px;max-height:44vh;overflow:auto;margin:14px 0}.pals label{display:flex;gap:9px;align-items:center;padding:4px}.pals span{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis}`));
let shownFile=null,favTimer,saving=Promise.resolve();      // one save after the other, so quick presses end up right
/* Unstarred files stay in view until the next reload, but no longer count for loading more. */
function favShift(){return F.album==='fav'?items.filter(m=>!m.fav).length:0}
function paintStar(b,on,name=''){b.className='st'+(on?' on':'');b.textContent=on?'★':'☆';b.title=(on?'Remove the star':'Star this file')+(b.closest('.tile')?'':' (F)');b.setAttribute('aria-pressed',String(on));b.setAttribute('aria-label',(on?'Remove star from ':'Star ')+name)}
function showStars(on){items.forEach(m=>{if(on.has(m.id))m.fav=on.get(m.id)});if(shownFile&&on.has(shownFile.id))shownFile.fav=on.get(shownFile.id);
 document.querySelectorAll('.tile').forEach(t=>{if(t._st&&on.has(t._id))paintStar(t._st,!!on.get(t._id),t.title)});
 const v=$('#info .st');if(v&&shownFile)paintStar(v,!!shownFile.fav,shownFile.name)}
/* Shown at once, taken back if saving fails. */
async function setStar(ids,on){const old=new Map([...items,...(shownFile?[shownFile]:[])].map(m=>[m.id,m.fav])),was=new Map(ids.filter(i=>old.has(i)).map(i=>[i,old.get(i)]));
 showStars(new Map(ids.map(i=>[i,+on])));try{await(saving=saving.catch(()=>{}).then(()=>api('fav',{ids,on})))}catch(e){showStars(was);throw e}
 clearTimeout(favTimer);favTimer=setTimeout(()=>sync().catch(()=>{}),250)}
/* Not act(): it disables the button meanwhile, which loses the keyboard focus. */
const starOne=(id,on)=>setStar([id],on).catch(e=>toast(e.message,1));

{const base=tile;tile=function(m,i){const t=base(m,i),b=el('button',{type:'button',onclick:e=>{e.stopPropagation();starOne(m.id,!m.fav)}});
 t._st=b;t.append(b);paintStar(b,!!m.fav,m.name);return t}}

{const base=draw;draw=function(m){base(m);shownFile=m;const b=el('button',{type:'button',onclick:()=>starOne(m.id,!shownFile.fav)});paintStar(b,!!m.fav,m.name);$('#info .bar .sp').after(b)}}
document.addEventListener('keydown',e=>{if(!V.open||document.querySelectorAll('dialog[open]').length>1||e.key.toLowerCase()!=='f'||e.ctrlKey||e.altKey||e.metaKey||e.repeat||!shownFile||e.target.matches('input,textarea,select,[contenteditable]'))return;e.preventDefault();starOne(shownFile.id,!shownFile.fav)});
V.addEventListener('close',()=>{shownFile=null});

{const base=selbar;selbar=function(){base();if(!picked.size)return;const mine=items.filter(m=>picked.has(m.id)),
  b=(t,on)=>el('button',{onclick:act(async()=>{const ids=[...picked];await setStar(ids,on);if(!on&&F.album==='fav'){picked.clear();selbar();await load(true)}else selbar();toast(`${num(ids.length)} ${ids.length===1?'file':'files'} ${on?'starred':'unstarred'}.`)})},t);
 $('#sel b').after(...[mine.some(m=>!m.fav)&&b('Star',true),mine.some(m=>m.fav)&&b('Unstar',false)].filter(Boolean))}}

/* ---------- highlight videos ---------- */
{const base=reel;reel=async function(open){await base(open);if(page!=='reel'||!$('.rform'))return;
 const h=rl.items.find(x=>x.id===RI);if(h)document.querySelectorAll('.story .shot').forEach((t,k)=>{if(h.items[k]?.fav)t.append(el('span',{className:'fv',title:'One of your favourites'},'★'))});
 if(S.people.length>1&&!$('#pals'))$('#rst').before(el('button',{type:'button',id:'pals',title:'Makes a separate video for everyone you choose, with these settings',onclick:act(friendsDialog)},'One for each friend'))}}

async function friendsDialog(){
 const o={...R};if(!o.from)delete o.from;if(!o.to)delete o.to;const c=await api('highlights/friends/check',{opts:o});
 let t=(R.title||'').trim();for(const p of S.people)if(t===p.name)t='';else if(t.endsWith(': '+p.name))t=t.slice(0,-p.name.length-2);o.title=t;      // set by an earlier round
 const rows=S.people.map(p=>{const n=c.shots[p.id]||0,ok=n>=c.need;return{p,ck:el('input',{type:'checkbox',checked:ok,disabled:!ok,onchange:()=>count()}),n,ok}}).sort((a,b)=>b.n-a.n);
 const make=el('input',{type:'checkbox'}),go_=el('button',{className:'pri'},''),count=()=>{const k=rows.filter(r=>r.ck.checked).length;go_.textContent=k===1?'Make 1 video':`Make ${k} videos`;if(!make.checked)go_.textContent=k===1?'Pick shots for 1 person':`Pick shots for ${k} people`;go_.disabled=!k};
 make.onchange=count;const few=rows.some(r=>!r.ok);
 const d=el('dialog',{onclose:()=>d.remove()},el('form',{onsubmit:act(async()=>{const people=rows.filter(r=>r.ck.checked).map(r=>r.p.id);const id=(await api('highlights/friends',{opts:o,people,make:make.checked})).id;d.close();friendsRun(id)})},
  el('h3',{},'One video for each friend'),el('p',{className:'dim',style:'margin-bottom:0'},`Everyone you tick gets their own video with the current length, shape, music and style, titled “${t?t+': ':''}${rows[0].p.name}” and so on.`),
  el('div',{className:'pals'},rows.map(r=>el('label',{className:r.ok?'':'dim'},r.ck,r.p.cover?el('img',{className:'av',src:'/face/'+r.p.cover,alt:''}):el('i',{className:'av'}),el('span',{},r.p.name),el('small',{className:'dim'},`${num(r.n)} ${r.n===1?'shot':'shots'}`)))),
  few&&el('p',{className:'dim'},`A video of this length needs at least ${c.need} usable shots of a person.${o.seconds>30?' Choose a shorter length to include more people.':''}`),
  el('label',{className:'opt',style:'margin-bottom:16px'},make,el('span',{},'Make the finished videos too. Takes a while. Without this you can look through each selection first.')),
  el('div',{className:'bar',style:'margin:0;justify-content:flex-end'},el('button',{type:'button',onclick:()=>d.close()},'Cancel'),go_)));
 count();document.body.append(d);d.showModal()}
async function friendsRun(id){try{const j=await follow(id),r=j.result,m=r.made||[],k=r.skipped||[];
 const kept=j.state==='cancelled'?'Stopped. ':'',vids=m.filter(x=>x.video).length;
 if(m.length&&page==='reel')await reel(m.at(-1).id);
 toast(kept+(m.length?`${m.length} ${m.length===1?'project':'projects'} ready${vids?`, ${vids} finished ${vids===1?'video':'videos'} in the Highlights folder`:''}.`:'No videos were made.')+(k.length?` Skipped ${k.map(x=>x.name).join(', ')}: too few usable shots. See Activity.`:''),!m.length&&!kept)}catch(e){toast(e.message,1)}}

{const base=person;person=async function(){await base();const p=S.people.find(x=>x.id===pid);if(page!=='person'||!p||!$('#main .bar .sp')||$('#onevid'))return;
 $('#main .bar .sp').after(el('button',{type:'button',id:'onevid',onclick:()=>{RI=null;R={...R,theme:R.theme==='environment'?'people':R.theme,people:[p.id],leave_out:R.leave_out.filter(x=>x!==p.id),title:''};go('reel')}},'Make a highlight video'))}}
