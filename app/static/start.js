/* Quit, the desktop icon, and backups. */
(()=>{
const stamp=t=>new Date(t*1000).toLocaleString([],{weekday:'short',day:'numeric',month:'short',year:'numeric',hour:'2-digit',minute:'2-digit'});
const many=(n,a,b)=>`${num(n)} ${n===1?a:b}`;
const holds=x=>`${many(x.people,'person','people')}, ${many(x.faces,'confirmed face','confirmed faces')}`;

async function quit(){
 const r=(await api('jobs')).filter(j=>j.state==='running');
 if(!confirm(r.length?`TripSorter is still working on: ${r.map(j=>j.title).join(', ')}.\n\nQuit anyway? The work is stopped first. Finished files are kept.`:'Quit TripSorter?'))return;
 await api('quit',{force:r.length>0});
 tick=async()=>{};                 /* it would report a stop the user asked for */
 const t=el('h3',{},'Closing TripSorter'),p=el('p',{},r.length?'Stopping the running work first. This can take a minute.':'One moment.');
 document.title='TripSorter is closed';document.querySelectorAll('video').forEach(v=>v.pause());
 document.body.replaceChildren(el('div',{className:'empty',style:'grid-column:1/-1'},t,p));
 for(let i=0;i<150;i++){await new Promise(r=>setTimeout(r,700));try{await fetch('/api/jobs',{signal:AbortSignal.timeout(5000)})}catch(e){if(e.name==='TimeoutError')continue;t.textContent='TripSorter is closed';p.textContent='You can close this window. To use TripSorter again, start it from its shortcut on the desktop.';return}}
 t.textContent='TripSorter is still finishing';p.textContent='It closes by itself when the last file is done. You can close this window.'}
$('aside').append(el('button',{className:'nav',id:'quit',title:'Stops TripSorter. Closing the window alone leaves it running',onclick:act(quit)},el('span',{className:'dim'},'Quit TripSorter')));

function told(r,x){const d=el('dialog',{onclose:()=>location.reload()},el('h3',{},'Backup restored'),
  el('p',{},`TripSorter is back to ${stamp(x.time)}: ${holds(r)}. ${r.saved?'How it was just before is saved in the list as "Before a restore".':'The library was damaged, and is kept as it was in the folder data\\damaged.'}`),
  r.pictures>0&&el('p',{},`${many(r.pictures,'face picture is','face pictures are')} being made again from your originals. Until that is done, some faces look empty.`),
  el('p',{className:'dim'},'Files added since then come back with Refresh and are scanned again.'),
  el('div',{className:'bar',style:'margin:0;justify-content:flex-end'},el('button',{className:'pri',onclick:()=>d.close()},'OK')));document.body.append(d);d.showModal()}

async function fill(box){
 const d=await api('backups');if(!box.isConnected)return;const last=d.items.find(x=>!x.before);
 const go_=x=>act(async e=>{if(!confirm(`Go back to ${stamp(x.time)}?\n\nThat backup: ${holds(x)}.\nNow: ${holds(d.now)}.\n\nEverything you decided after that time is undone. The way it is now is saved first, so you can return to it.`))return;
  const b=e.currentTarget??e.target;b.textContent='Restoring';box.querySelectorAll('button').forEach(z=>z.disabled=true);
  try{told(await api('backups/restore',{name:x.name}),x)}catch(err){await fill(box);throw err}});
 let all=false;const list=el('div',{});const draw_=()=>list.replaceChildren(...d.items.slice(0,all?999:6).map(x=>el('div',{className:'bar',style:'margin:0;max-width:760px;padding:6px 0;border-bottom:1px solid var(--line)'},
   el('span',{style:'min-width:210px'},stamp(x.time)),x.damaged?el('span',{className:'err'},'Damaged, cannot be used'):el('span',{},holds(x)),x.before&&el('span',{className:'dim'},'Before a restore'),x.second&&el('span',{className:'dim'},'Only in the second folder'),el('span',{className:'sp'}),el('span',{className:'dim'},size(x.size)),el('button',{disabled:!!x.damaged,onclick:go_(x)},'Restore'))),
  !all&&d.items.length>6&&el('button',{className:'txt',onclick:()=>{all=true;draw_()}},`Show ${num(d.items.length-6)} more`));
 draw_();
 box.replaceChildren(el('div',{className:'set'},el('div',{},el('b',{},'Automatic backup'),el('p',{},'TripSorter saves a copy of your names, answers and highlight videos in the making whenever something changed, about once a day and every few hours during long use. '+(last?`Last one: ${stamp(last.time)}.`:'There is none yet.'))),
   el('div',{className:'v'},el('button',{onclick:act(async()=>{const r=await api('backups/make',{});r.second_error?toast('Backup saved, but not to the second folder: '+r.second_error,1):toast('Backup saved');await fill(box)})},'Back up now'),el('button',{className:'txt',onclick:act(()=>api('backups/show',{}))},'Show folder'))),
  d.error&&el('p',{className:'err'},`The last backup did not work: ${d.error}`),list,
  el('div',{className:'set'},el('div',{},el('b',{},'Second copy'),el('p',{},d.folder?['Every backup is also saved in ',el('span',{className:'path'},d.folder),'.']:'Backups are on the same drive as TripSorter. Choose a folder on another drive, and every backup is saved there too, in case the first drive fails.'),
    d.same_drive&&el('p',{className:'err'},'This folder is on the same drive as TripSorter, so it does not help if that drive fails.'),d.second_error&&el('p',{className:'err'},`The last copy to it did not work: ${d.second_error}. TripSorter tries again by itself.`)),
   el('div',{className:'v'},el('button',{onclick:act(async()=>{const x=await api('pick',{});if(!x.path)return;await api('backups/second',{path:x.path});toast('Backups are now saved there too');await fill(box)})},d.folder?'Change folder':'Choose folder'),d.folder&&el('button',{className:'txt',onclick:act(async()=>{await api('backups/second',{path:''});await fill(box)})},'Stop using it'))),
  el('p',{className:'dim'},'Your photos and videos are not part of a backup.'))}

SETS.push(()=>{const box=el('div',{id:'backups'});setTimeout(()=>fill(box).catch(e=>toast(e.message,1)));
 return el('section',{},el('h4',{},'Backup'),box,el('h4',{},'Starting TripSorter'),el('div',{className:'set'},el('div',{},el('b',{},'Desktop icon'),el('p',{},'Starts TripSorter in its own window, without the black one. An older TripSorter icon is replaced.')),
  el('div',{className:'v'},el('button',{onclick:act(async()=>{await api('shortcut',{});toast('The TripSorter icon is on your desktop.')})},'Create desktop icon'))))});
})();
