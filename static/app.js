'use strict';
const $ = id => document.getElementById(id);
const state = {data: null, call: null, tab: 'calls', busy: false, rec: null, audio: null};
const num = new Intl.NumberFormat('fa-IR');
const time = new Intl.DateTimeFormat('fa-IR', {timeZone:'Asia/Tehran', hour:'2-digit', minute:'2-digit'});
const fullTime = new Intl.DateTimeFormat('fa-IR', {timeZone:'Asia/Tehran', dateStyle:'medium', timeStyle:'short'});
const labels = {active:'فعال',ended:'پایان‌یافته',pending:'در انتظار',passed:'ذخیره شد',blocked:'بدون ذخیره',refused:'خارج از دامنه','opt-out':'انصراف',eligible:'مجاز',answered:'پاسخ داده',prefer:'دارای ترجیح',none:'بدون ترجیح',unclear:'نامشخص',clear:'واضح',uncertain:'نامطمئن',silence:'سکوت',verified_evidence:'ترجیح مستند به رونوشت صوتی',verified_text_evidence:'ترجیح مستند به ورودی متنی',unresolved:'ترجیح پس از گفت‌وگو روشن نشد',unsupported_evidence:'شاهد قابل تأیید در گفته‌های واضح مخاطب نیست',no_preference:'مخاطب ترجیحی ندارد',no_answer:'مخاطب پاسخ نداد',out_of_scope:'درخواست خارج از دامنه بود',caller_opt_out:'درخواست عدم تماس ثبت شد',contact_opt_out:'مدیر شماره را از چرخه خارج کرد',idle_timeout:'زمان انتظار تماس پایان یافت',engine_unavailable:'موتور گفت‌وگو پاسخ معتبر نداد',extraction_unavailable:'استخراج در دسترس نبود',conflicting_extraction:'نتیجهٔ استخراج متناقض بود',missing_vehicle:'شاهد مشخصی برای نام یا بدنهٔ خودرو نبود',daily:'زمان‌بندی‌شده','manual-job':'اجرای دستی صف',manual:'تماس دستی'};
const tr = value => labels[value] || value;
function el(tag, text, cls) { const n = document.createElement(tag); if (text != null) n.textContent = text; if (cls) n.className = cls; return n; }
function bidi(text) { const n = el('bdi',text); n.dir='ltr'; return n; }
function badge(value) { return el('span',tr(value),`tag ${['active','eligible','passed'].includes(value)?'ok':value==='refused'?'bad':'warn'}`); }
function btn(text, handler, cls='secondary') { const n=el('button',text,cls); n.type='button'; n.addEventListener('click',handler); return n; }
let noticeTimer;
function toast(text, bad=false) { const n=$('notice'); n.textContent=text; n.classList.toggle('error',bad); n.hidden=false; clearTimeout(noticeTimer); noticeTimer=setTimeout(()=>{n.hidden=true;},bad?7800:4000); }
async function api(path,method='GET',body,rev) {
  const headers={};
  if (method!=='GET') headers['X-Carline-Request']='1';
  if (rev!=null) headers['X-Call-Revision']=String(rev);
  if (body instanceof Blob) headers['Content-Type']=body.type||'application/octet-stream';
  else if (body!=null) {headers['Content-Type']='application/json'; body=JSON.stringify(body);}
  const res=await fetch(path,{method,headers,body,cache:'no-store'});
  const data=await res.json().catch(()=>null);
  if (!res.ok) {
    const err=new Error(data?.message || (res.status===422?'شماره یا ورودی معتبر نیست.':'دریافت پاسخ از سرور ممکن نبود.'));
    err.code=data?.code; throw err;
  }
  return data;
}
async function act(fn) {
  if (state.busy || state.rec) return;
  state.busy=true; lock();
  try { await fn(); }
  catch(e) { toast(e.message,true); if(e.code==='stale_call') try { await refresh(); } catch {} }
  finally { state.busy=false; lock(); }
}
function lock() {
  const locked=state.busy || !!state.rec;
  for(const n of document.querySelectorAll('button')) {
    if(n.classList.contains('play')) n.disabled=!!state.rec;
    else n.disabled=n.id==='record' ? state.busy : locked || n.dataset.lock==='1';
  }
}
function tab(name) {
  state.tab=name;
  for(const n of document.querySelectorAll('[data-tab]')) {const yes=n.dataset.tab===name;n.classList.toggle('chosen',yes); if(yes)n.setAttribute('aria-current','page');else n.removeAttribute('aria-current');$('panel-'+n.dataset.tab).hidden=!yes;}
}
function render() {
  const d=state.data; if(!d)return;
  const cfg=d.config;
  $('engine').textContent=cfg.engine==='gap'?'GapGPT · آمادهٔ درخواست':'آفلاین · Mock';
  $('engine').classList.toggle('warn',cfg.engine!=='gap'||!cfg.voice.ready);
  $('engine').title=cfg.voice.ready?'دارایی‌های صوتی موجودند':'دارایی صوتی ناقص: '+cfg.voice.missing.join(', ');
  $('day').textContent=new Intl.DateTimeFormat('fa-IR',{timeZone:'Asia/Tehran',dateStyle:'medium'}).format(new Date(d.day+'T12:00:00+03:30'));
  $('version').textContent=`${cfg.model} / ${cfg.prompt} / ASIA–TEHRAN`;
  $('schedule').textContent=cfg.enabled?`هر روز ${cfg.time} تهران`:'زمان‌بندی خاموش';
  $('run').dataset.lock=d.jobs.some(x=>x.day===d.day)?'1':'0';
  $('run').firstChild.textContent=$('run').dataset.lock==='1'?'صف امروز اجرا شده ': 'اجرای صف امروز ';
  $('metrics').replaceChildren(...[['eligible','شماره‌های مجاز'],['active','تماس فعال'],['total','کل تماس‌ها'],['saved','ترجیح ذخیره‌شده']].map(([key,title])=>{const n=el('dl',null,`metric ${key==='saved'?'accent':''}`);n.append(el('dt',title),el('dd',num.format(d.stats[key])));return n;}));
  $('call-count').textContent=num.format(d.calls.length)+' تماس اخیر';
  $('calls').replaceChildren(...(d.calls.length?d.calls.map(c=>{
    const n=btn(null,()=>act(()=>select(c.id,true)),c.id===state.call?.id?'selected':'');
    n.setAttribute('aria-pressed',String(c.id===state.call?.id));
    const line=el('div',null,'meta-line');line.append(el('strong',c.label||'شمارهٔ بدون برچسب'),badge(c.status==='active'?'active':c.gate));
    const sub=el('div',null,'meta-line dim');sub.append(bidi(c.phone),el('span',fullTime.format(new Date(c.started_at))));n.append(line,sub);return n;
  }):[el('p','هنوز تماسی ثبت نشده است.','empty')]));
  $('contacts').replaceChildren(...(d.contacts.length?d.contacts.map(c=>{
    const n=el('div',null,'data-row'), main=el('div',null,'row-main'), actions=el('div',null,'row-actions');
    main.append(bidi(c.phone),el('strong',c.label||'بدون برچسب'),badge(c.status),el('span',c.language==='fa'?'فارسی':'English','dim'));
    if(c.status==='eligible') {
      actions.append(btn('شروع تماس',()=>act(async()=>{state.call=await api('/api/calls','POST',{phone:c.phone});tab('calls');await refresh(false);playLatest();}), 'primary'));
    }
    if(c.status!=='opt-out') actions.append(btn('ثبت انصراف',()=>{if(confirm('این شماره دیگر در صف‌های آینده قرار نمی‌گیرد. ثبت شود؟'))act(async()=>{await api(`/api/contacts/${c.id}`,'PATCH',{status:'opt-out'});await refresh();toast('انصراف ثبت شد.');});},'quiet'));
    n.append(main,actions);return n;
  }):[el('p','فهرست شماره‌های مجاز خالی است.','empty')]));
  $('jobs').replaceChildren(...(d.jobs.length?d.jobs.map(j=>{
    const n=el('div',null,'data-row'), m=el('div',null,'row-main');m.append(el('strong',fullTime.format(new Date(j.started_at))),el('span',tr(j.source),'tag'));
    n.append(m,el('span',`مجاز: ${num.format(j.eligible)} · شروع: ${num.format(j.started)} · رد تکراری: ${num.format(j.skipped)}`,'dim'));return n;
  }):[el('p','اجرای روزانه هنوز ثبت نشده است.','empty')]));
  renderCall(); lock();
}
function renderCall() {
  const c=state.call; $('call-empty').hidden=!!c; $('call-body').hidden=!c;
  $('call-gate').replaceChildren(...(c?[tr(c.gate)]:[])); $('call-gate').hidden=!c;
  if(!c)return;
  $('call-meta').replaceChildren(bidi(c.phone),badge(c.status),el('span',fullTime.format(new Date(c.started_at))),bidi(`${c.engine_model} · ${c.prompt_version}`));
  const area=$('transcript');
  const signature=c.id+':'+c.revision;
  if(area.dataset.signature!==signature) {
    area.dataset.signature=signature;
    area.replaceChildren(...c.transcript.map(t=>{
      const n=el('div',null,`turn ${t.role}`), top=el('div',null,'turn-head');
      const info=t.role==='agent'?'کارلاین':`مخاطب · ${t.channel==='text'?'متنی':tr(t.quality)}`;
      top.append(el('span',info+' · '+time.format(new Date(t.at))));
      if(t.role==='agent')top.append(btn('▶ پخش',()=>play(c.id,t.seq),'play'));
      const p=el('p',t.text||'— سکوت —');p.dir='auto';n.append(top,p);return n;
    }));
    area.scrollTop=area.scrollHeight;
  }
  $('composer').hidden=c.status!=='active';
  const out=$('outcome');out.hidden=!c.intent;
  if(!c.intent || out.dataset.signature===signature)return;
  out.dataset.signature=signature;
  const fields={intent:'قصد',make:'برند',body_type:'نوع بدنه',model:'مدل',budget:'بودجه',complete:'کامل'};
  const dl=el('dl');
  for(const [k,label] of Object.entries(fields)) { const box=el('div'), val=c.intent[k]; box.append(el('dt',label),el('dd',k==='complete'?(val?'بله':'خیر'):(tr(val)||'—'))); dl.append(box); }
  const details=el('details');details.append(el('summary',c.row?'ردیف SQLite و شاهدهای متن':'جزئیات تصمیم'),el('pre',JSON.stringify({gate:c.gate,reason:c.reason,evidence:c.evidence,row:c.row},null,2)));
  out.replaceChildren(el('h3',c.row?'ترجیح در پایگاه داده ثبت شد':'ردیف ترجیحی ثبت نشد'),el('p',tr(c.reason),'hint'),dl,details);
}
async function refresh(details=true) {
  state.data=await api('/api/state');
  if(details&&state.call)state.call=await api(`/api/calls/${state.call.id}`);
  render();
}
async function select(id,listen) { state.call=await api(`/api/calls/${id}`);render();if(listen)playLatest(); }
function pause() { if(state.audio) {state.audio.pause();state.audio=null;} }
function play(id,seq,quiet=false) {
  pause();const a=new Audio(`/api/calls/${id}/reply/${seq}.wav`);state.audio=a;
  a.play().catch(e=>{if(state.audio!==a)return;if(e.name==='NotAllowedError') {if(!quiet)toast('پخش خودکار مجاز نیست؛ روی پخش بزنید.');} else if(!quiet) toast('پخش صدا ممکن نبود. وضعیت مدل گفتاری را بررسی کنید.',true);});
}
function playLatest() { const c=state.call;if(c){ const t=c.transcript.at(-1);if(t?.role==='agent')play(c.id,t.seq,true); } }
async function send(kind,body) {
  const c=state.call; if(!c||c.status!=='active')return;
  state.call=await api(`/api/calls/${c.id}/${kind}`,'POST',body,c.revision);renderCall();
  if(kind!=='end')playLatest();
  await refresh(false);
}
const micHint='میکروفون نیاز به HTTPS یا localhost دارد. هر نوبت حداکثر ۲۴ ثانیه.';
async function record() {
  if(state.rec) { if(state.rec.r.state==='recording')state.rec.r.stop();return; }
  if(state.busy)return;
  if(!navigator.mediaDevices?.getUserMedia||!window.MediaRecorder){toast('میکروفون در دسترس نیست؛ فایل صوتی ارسال کنید.',true);return;}
  let stream;state.busy=true;lock();
  try {
    pause();stream=await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:true}});
    const r=new MediaRecorder(stream), chunks=[];$('record-tip').textContent='در حال ضبط… برای ارسال «پایان ضبط» را بزنید.';
    $('record').textContent='■ پایان ضبط و ارسال';
    const timer=setTimeout(()=>{if(r.state==='recording')r.stop();},22000);
    state.rec={r,stream};
    r.ondataavailable=e=>{if(e.data.size)chunks.push(e.data);};
    const clear=()=>{clearTimeout(timer);stream.getTracks().forEach(x=>x.stop());state.rec=null;$('record-tip').textContent=micHint;$('record').textContent='● ضبط نوبت صوتی';lock();};
    r.onerror=()=>{clear();toast('ضبط ناموفق بود.',true);};
    r.onstop=()=>{if(!state.rec)return;clear();const blob=new Blob(chunks,{type:r.mimeType});if(blob.size)act(()=>send('audio',blob));};
    r.start();
  } catch {if(stream)stream.getTracks().forEach(x=>x.stop());state.rec=null;$('record').textContent='● ضبط نوبت صوتی';$('record-tip').textContent=micHint;toast('دسترسی به میکروفون ممکن نبود. می‌توانید فایل بفرستید.',true);}
  finally {state.busy=false;lock();}
}
for(const n of document.querySelectorAll('[data-tab]'))n.onclick=()=>tab(n.dataset.tab);
$('refresh').onclick=()=>act(()=>refresh());
$('demo').onclick=()=>act(async()=>{const r=await api('/api/demo','POST');await refresh();toast(r.added?`${num.format(r.added)} شمارهٔ نمونه افزوده شد.`:'شماره‌های نمونه قبلاً اضافه شده‌اند.');});
$('run').onclick=()=>act(async()=>{const r=await api('/api/jobs/run','POST');await refresh();tab('calls');toast(r.already_run?'اجرای امروز قبلاً ثبت شده است.':`${num.format(r.job.started)} تماس در صف امروز ساخته شد.`);if(r.call_ids.length&&!state.call)await select(r.call_ids[0],true);});
$('contact-form').onsubmit=e=>{e.preventDefault();const form=e.currentTarget, body=Object.fromEntries(new FormData(form));act(async()=>{await api('/api/contacts','POST',body);form.reset();await refresh();toast('شماره ثبت شد.');});};
$('text-form').onsubmit=e=>{e.preventDefault();const form=e.currentTarget, text=String(new FormData(form).get('text')).trim();if(text)act(async()=>{await send('text',{text});form.reset();});};
$('record').onclick=record;
$('upload').onclick=()=>$('file').click();
$('file').onchange=e=>{const file=e.target.files[0];e.target.value='';if(file)act(()=>send('audio',file));};
$('end').onclick=()=>act(()=>send('end'));
act(()=>refresh());
setInterval(()=>{if(!document.hidden&&!state.busy&&!state.rec)refresh().catch(()=>{});},45000);
