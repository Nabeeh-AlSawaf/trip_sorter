/* Search by description. Results use the library's own tiles, viewer and selection: they live in the shared `items`. */
(()=>{
let W={q:'',like:null,literal:[],accept:[],documents:false},res=null,more=false,run=0,at=0,had=0,box={files:0,rated:1,model:true,examples:[]};
const clean=()=>Object.fromEntries(['include','exclude','mode','allow_cameo','kind','from','to'].filter(k=>F[k]!=null&&F[k]!=='').map(k=>[k,F[k]]));
const phrase=()=>W.like?'':W.q.trim();
document.head.append(el('style',{},`#q{flex:1;font-size:19px;padding:12px 16px!important;border-radius:10px!important}#fq{display:flex;gap:8px;margin-bottom:12px}#fq .pri{padding:0 22px}
.say{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:12px}.say button{border-radius:20px;padding:4px 12px}.say .on{border-color:var(--acc);color:var(--acc)}
.tile .at{position:absolute;right:6px;bottom:8px;display:grid;gap:3px;justify-items:end}.tile .at button,.tile .lk{background:#000b;border:0;border-radius:4px;padding:1px 6px;font-size:12px;font-variant-numeric:tabular-nums}.tile .at button:hover,.tile .lk:hover{background:var(--acc);color:#1d1604}
.tile .lk{position:absolute;right:6px;top:6px;padding:2px 7px;opacity:0}.tile:hover .lk,.tile:focus-within .lk{opacity:1}.cut{display:flex;align-items:center;gap:12px;margin:22px 0 10px;color:var(--dim)}.cut::after{content:"";flex:1;border-top:1px solid var(--line)}`));

async function find(){
 const M=$('#main'),keep=W;
 if(!S.roots.length)return go('lib');
 M.replaceChildren(el('form',{id:'fq',onsubmit:e=>{e.preventDefault();ask_({q:$('#q').value})}},
   el('input',{id:'q',type:'search',value:phrase(),maxLength:300,autocomplete:'off',placeholder:'Describe a moment, for example: sunset at the beach','aria-label':'Describe what you are looking for'}),el('button',{className:'pri'},'Search')),
  el('div',{className:'say',id:'say'}),el('div',{id:'got'}));
 $('#q').focus();$('#q').select();
 const d=await api('find');box=d;if(page!=='find'||W!==keep)return;
 if(d.rated&&(phrase()||W.like))return search(false,at);
 start()}

/* ---------- before the first search ---------- */
function start(){const d=box;res=null;say();
 if(!d.rated)return $('#got').replaceChildren(el('div',{className:'empty'},el('h3',{},'Find any moment by describing it'),el('p',{},`First, TripSorter has to look once at your ${num(d.files)} files. After that you can type things like "eating noodles" and get the photos and the exact moments in videos.`),d.files>0&&el('button',{className:'pri',onclick:act(rateShots)},'Rate my shots')));
 $('#got').replaceChildren(!d.model&&lost(),d.rated<d.files&&late(),el('div',{className:'empty'},el('h3',{},'What are you looking for?'),el('p',{},'Type what is in the picture, in English. You can add the name of someone you have named, for example "'+(S.people[0]?.name||'Sam')+' on a boat".'),
  el('div',{className:'say',style:'justify-content:center'},d.examples.map(x=>el('button',{onclick:()=>ask_({q:x})},x)))))}
const lost=()=>el('div',{className:'cl'},el('span',{style:'flex:1'},el('b',{},'Search needs one more file'),el('br'),'Copy ',el('b',{},box.file),' into this folder, then search again: ',el('span',{className:'path'},box.folder)));
const late=()=>el('div',{className:'cl'},el('span',{style:'flex:1'},`${num(box.files-box.rated)} files have not been rated yet, so search cannot see them.`),el('button',{onclick:act(rateShots)},'Rate them'));

/* ---------- searching ---------- */
function ask_(w){W={q:'',like:null,literal:[],accept:[],documents:false,...w};at=0;if(page!=='find')return go('find');$('#q').value=phrase();if(!phrase()&&!W.like)return start();search()}
const again_=()=>phrase()||W.like?search():start();
async function search(next,scroll){
 if(next&&(more||!res||items.length>=res.total))return;const my=++run,body={...W,filter:clean(),limit:!next&&scroll?Math.min(1000,Math.max(60,had)):60,offset:next?items.length:0};let some=false;more=true;
 if(!next){$('#got').style.opacity=.5;setTimeout(()=>{if(my===run&&more&&page==='find')$('#got').replaceChildren(el('p',{className:'dim'},'Searching. The first search can take up to a minute.'))},900)}
 try{const r=await api('find',body);if(my!==run||page!=='find')return;
  if(!next){res=r;items=[];picked.clear();selbar();$('#got').replaceChildren();results()}
  const from=items.length;items.push(...r.items);total={total:{n:items.length}};      // the viewer must not load library pages into this list
  r.items.forEach((m,k)=>$(m.sure?'#g1':'#g2').append(card(m,from+k)));
  if(!next)$('#main').scrollTop=scroll||0;some=r.items.length>0;
 }catch(e){if(my!==run||page!=='find')return;if(!next)$('#got').replaceChildren(box.model?el('p',{className:'err'},e.message):lost())}
 finally{if(my===run){more=false;if($('#got'))$('#got').style.opacity=1}}
 if(some&&my===run&&page==='find'&&near($('#fin')))search(true)}

function results(){const r=res,G=$('#got');say();
 if(r.problem==='unrated'){box.rated=0;return start()}
 const none=(t,d,...b)=>G.append(el('div',{className:'empty'},el('h3',{},t),el('p',{},d),el('div',{className:'say',style:'justify-content:center'},b)));
 if(r.problem==='empty')return none('Describe it in words','Type what is in the picture, for example "a boat on the sea".');
 if(r.problem==='language')return none('Search understands English only','Please describe the picture in English. Names of people work in any language.');
 const f=clean(),lim=f.kind||f.from||f.to||f.include?.length||f.exclude?.length||r.with.length||r.without.length;
 if(!r.total)none(W.like?'Nothing else looks like this':'No match found',W.like?'No other photo or video moment comes close to this one.':lim?'Nothing fits both the description and the filters above. Try removing a filter.':'Nothing in your library looks like that. Try fewer or simpler words.',r.documents>0&&docs());
 else{
  G.append(el('div',{className:'cut',style:'margin-top:0'},r.sure?`${num(r.sure)} ${r.sure===1?'match':'matches'}`+(r.text||W.like?', best first':''):'No clear match. These are the closest guesses.'),el('div',{className:'grid',id:'g1'}));
  if(r.total>r.sure)G.append(r.sure?el('div',{className:'cut',id:'cut'},'Less certain'):'',el('div',{className:'grid',id:'g2'}));
  if(r.documents>0)G.append(el('div',{className:'say',style:'margin-top:16px'},docs()));
  const end=el('div',{id:'fin',style:'height:60px'});G.append(end);
  new IntersectionObserver(e=>{if(e[0].isIntersecting&&end.isConnected)search(true)},{root:innerWidth>820?$('#main'):null,rootMargin:'900px'}).observe(end)}}
const docs=()=>el('button',{onclick:()=>{W.documents=true;again_()}},`Also show ${num(res.documents)} ${res.documents===1?'picture that looks':'pictures that look'} like a document or screenshot`);

/* What was understood, and the filters in force. Every one of them can be taken away again. */
function say(){const B=$('#say');if(!B)return;
 const chip=(t,title,f)=>el('button',{className:'on',title,'aria-label':`${t}. ${title}`,onclick:()=>{f();again_()}},t+'  ×');
 const word=p=>{W.literal.push(p.id);W.accept=W.accept.filter(x=>x!==p.id)};
 const pick=(k,o)=>{const e=el('select',{'aria-label':'Type',onchange:()=>{F[k]=e.value||null;again_()}},o.map(([v,t])=>el('option',{value:v},t)));e.value=F[k]||'';return e};
 const day=(k,t)=>el('input',{type:'date',value:F[k]||'','aria-label':t,title:t,onchange:e=>{F[k]=e.target.value||null;again_()}});
 B.replaceChildren(
  W.like&&chip('Like '+W.like.name,'Stop searching by this picture',()=>{W.like=null}),
  (res?.with||[]).map(p=>chip('With '+p.name,'Search for the word instead of the person',()=>word(p))),
  (res?.without||[]).map(p=>chip('Without '+p.name,'Search for the word instead of the person',()=>word(p))),
  F.include.filter(i=>!res?.with.some(p=>p.id===i)).map(i=>chip((F.mode==='only'?'Only ':'With ')+pname(i),'Remove this filter',()=>{F.include=F.include.filter(x=>x!==i);side()})),
  F.exclude.map(i=>chip('Hide '+pname(i),'Remove this filter',()=>{F.exclude=F.exclude.filter(x=>x!==i);side()})),
  W.documents&&chip('Documents included','Leave documents and screenshots out',()=>{W.documents=false}),
  (res?.offer||[]).map(p=>el('button',{title:'Search for the person instead of the word',onclick:()=>{W.accept.push(p.id);W.literal=W.literal.filter(x=>x!==p.id);again_()}},`Did you mean ${p.name}, the person?`)),
  el('span',{style:'flex:1'}),pick('kind',[['','Photos and videos'],['photo','Photos'],['video','Videos']]),el('span',{className:'dim'},'Taken'),day('from','From date'),el('span',{className:'dim'},'to'),day('to','To date'))}

/* ---------- one result ---------- */
function card(m,i){
 if(m.kind==='video'&&m.turn%180)[m.w,m.h]=[m.h,m.w];
 const t=tile(m,i),im=t.querySelector('img');
 if(m.kind==='video'){
  t.querySelector('.b')?.remove();t.querySelector('.pc')?.remove();
  if(im){im.src=`/shot/${m.id}/${m.at}?turn=${m.turn}`;im.onerror=()=>{im.onerror=null;im.src='/thumb/'+m.id}}
  t.append(el('div',{className:'at'},m.moments.map((x,k)=>el('button',{title:k?'Another moment in this video':'Best moment','aria-label':'Play from '+dur(x),onclick:e=>{e.stopPropagation();show(i,x)}},dur(x)))))}
 t.append(el('button',{className:'lk',title:'More like this','aria-label':'More like this',onclick:e=>{e.stopPropagation();like(m,m.at)}},(m.w||4)/(m.h||3)<.8?'Similar':'More like this'));
 return t}
function like(m,t){if(V.open)V.close();ask_({like:{media:m.id,t:t||0,name:m.name}})}

/* The viewer is shared. Two of its functions are wrapped here instead of edited, so other features can do the same. */
let jump=null;const open0=open_,draw0=draw,bar0=selbar,go0=go;
const show=(i,t)=>{jump=t;return open_(i)};
open_=async i=>{const t=jump??(page==='find'?items[i]?.at:null);jump=null;await open0(i);const v=$('#stage video');if(page==='find'&&v&&cur===i&&t!=null)v.currentTime=t};
draw=m=>{draw0(m);const v=$('#stage video');if(m.status==='done')$('#info .bar')?.after(el('div',{className:'bar'},el('button',{title:'Finds photos and video moments that look like what is on screen now',onclick:()=>like(m,v?.currentTime)},'More like this')))};
selbar=()=>{bar0();if(page==='find')document.querySelectorAll('#got .tile').forEach(t=>{const o=picked.has(t._id);t.classList.toggle('sel',o);t._ck.checked=o})};
go=(p,id)=>{if(page==='find'&&$('#got')){at=$('#main').scrollTop;had=items.length}run++;more=false;return go0(p,id)};

document.addEventListener('keydown',e=>{if(e.key!=='/'||e.ctrlKey||e.metaKey||e.altKey||e.target.matches?.('input,textarea,select,[contenteditable]')||document.querySelector('dialog[open]')||!S)return;
 e.preventDefault();if(page==='find'&&$('#q')){$('#q').focus();$('#q').select()}else go('find')});
PAGES.find=find;TOOLS.unshift(['find','Search',()=>'']);
})();
