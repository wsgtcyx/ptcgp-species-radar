// SHA-256 over UTF-8, including in managed isolates without Node or Web Crypto.
function dcSha256(raw){
  const bytes=[];
  for(const symbol of raw){
    const n=symbol.codePointAt(0);
    if(n<128)bytes.push(n);
    else if(n<2048)bytes.push(192|(n>>>6),128|(n&63));
    else if(n<65536)bytes.push(224|(n>>>12),128|((n>>>6)&63),128|(n&63));
    else bytes.push(240|(n>>>18),128|((n>>>12)&63),128|((n>>>6)&63),128|(n&63));
  }
  const bits=bytes.length*8;bytes.push(128);
  while(bytes.length%64!==56)bytes.push(0);
  for(let i=7;i>=0;i--)bytes.push(Math.floor(bits/Math.pow(256,i))%256);
  const K=[0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2];
  const h=[0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19];
  const rot=(v,n)=>(v>>>n)|(v<<(32-n));
  for(let i=0;i<bytes.length;i+=64){
    const w=[];for(let j=0;j<16;j++){const k=i+4*j;w.push((bytes[k]<<24)|(bytes[k+1]<<16)|(bytes[k+2]<<8)|bytes[k+3]);}
    for(let j=16;j<64;j++){const a=w[j-15],b=w[j-2];w[j]=(w[j-16]+(rot(a,7)^rot(a,18)^(a>>>3))+w[j-7]+(rot(b,17)^rot(b,19)^(b>>>10)))|0;}
    let [a,b,c,d,e,f,g,z]=h;
    for(let j=0;j<64;j++){const t1=(z+(rot(e,6)^rot(e,11)^rot(e,25))+((e&f)^(~e&g))+K[j]+w[j])|0,t2=((rot(a,2)^rot(a,13)^rot(a,22))+((a&b)^(a&c)^(b&c)))|0;z=g;g=f;f=e;e=(d+t1)|0;d=c;c=b;b=a;a=(t1+t2)|0;}
    [a,b,c,d,e,f,g,z].forEach((v,j)=>{h[j]=(h[j]+v)|0;});
  }
  return h.map(v=>(v>>>0).toString(16).padStart(8,'0')).join('');
}
/**
 * First-party DCInside board reader for the managed web service, with no network
 * dependency beyond the supplied web(args) callback. Provide UTC ISO start/end.
 * Returned strings from authors are short private review anchors. Publish only
 * independently written summaries after a semantic review.
 */
async function collectDC(web, config = {}) {
  const board = 'https://gall.dcinside.com/mgallery/board/lists/?id=pokemontcgpocket';
  const start = Date.parse(config.start), end = Date.parse(config.end);
  if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) throw Error('Invalid start/end');
  const state = config.state || {window:[config.start,config.end], boards:{}, records:{}, errors:[], requests:0};
  if (Date.parse(state.window[0]) !== start || Date.parse(state.window[1]) !== end) throw Error('Resume window differs');
  const priority = new Set((config.priorityIds || []).map(String));
  const defaultDepth=Math.max(1,Math.min(100,config.maxPages || 45));
  const wanted = [...new Set(config.pages || Array.from({length:defaultDepth},(_,n)=>n+1))].filter(n=>Number.isInteger(n)&&n>0).sort((a,b)=>a-b);
  const maxReads = config.maxOriginals ?? 100, parallelism = Math.min(5, Math.max(1,config.parallelism || 3));
  const warn = (stage,message) => state.errors.push({stage,message:String(message).slice(0,300)});
  const checkpoint = async () => { if (config.checkpoint) await config.checkpoint(state); };
  const iso = () => new Date().toISOString();
  const textOf = res => typeof res==='string' ? res : (res?.content || []).map(x=>x.text || '').join('\n');
  function segments(result) {
    const text = textOf(result), parts = [...text.matchAll(/^([^\n]+?)\s+\((https?:\/\/[^\n]+?)\)\n【(turn[\w]+)】[^\n]*/gm)];
    return parts.map((m,i)=>({url:m[2],ref:m[3],meta:m[0],body:text.slice(m.index+m[0].length,parts[i+1]?.index ?? text.length)}));
  }
  const limited = /\b429\b|\b403\b|captcha|access denied|too many requests|access challenge|접근이 제한|비정상적인 접근/i;
  let halted=false;
  async function request(args) {
    if (halted) return [];
    let res;
    state.requests++;
    try { res=await web(args); } catch(e) { warn('web',e.message);if(limited.test(String(e)))halted=true;return []; }
    const raw=textOf(res);
    if (limited.test(raw.split('\n').filter(x=>!/^L\d+:/.test(x)).join('\n'))) { halted=true;warn('origin_stop','Access challenge, 403 or 429'); }
    return segments(res);
  }
  const lines = s => [...s.matchAll(/^L(\d+):(?: )?(.*)$/gm)].map(m=>({n:+m[1],s:m[2].trim()}));
  const qp = (url,name) => (new RegExp('[?&]'+name+'=([^&#]+)').exec(url)||[])[1];
  const pageNumber = url => Number(qp(url,'page') || 1);
  const isBoard = u => /^https:\/\/gall\.dcinside\.com\/mgallery\/board\/lists\//.test(u) && qp(u,'id')==='pokemontcgpocket';
  const isPost = u => /^https:\/\/gall\.dcinside\.com\/mgallery\/board\/view\//.test(u) && qp(u,'id')==='pokemontcgpocket' && /^\d+$/.test(qp(u,'no')||'');
  const strip = s => s.replace(/【\d+†([^】†]+)(?:†[^】]+)?】/g,'$1').trim();
  const skip = /컬렉|트레|✨행운|짤방/;
  const additional=(config.extraTitleWords || []).filter(x=>typeof x==='string' && x.length>0);
  const interest = /몇층|층도착|카운터|대책|투입|교체|파트너|선봉|덱수정|카드.?추천|기용|리자드|드래곤|메가|춤추|파비|개닌|삼삼|에써르|비퀸|메무킹|망나뇽|암멍이|가디안|카바|로토무|버터나무|플패|휘석|얼굴맞|덱|랭크|대체|채용|마볼|마스터볼|승률|등반|연승|연패|몇장|몇 장|카드.?자리|상성|기띠|기적|엔자몽|와자몽|메가루카|기라티나|가디안|팬텀|수이쿤|드닐|엔테이|메앱|메겟|메리자|기띠|후공|선공|원툴|상대법|운영/;
  function parseList(s,page) {
    const posts=[],nav={},calendar=[];
    for(const l of lines(s.body)) {
      const row=/^(\d{5,})\s*\|\s*([^|]*)\|\s*【(\d+)†([^】]+)】/.exec(l.s);
      if(row){
        const cells=l.s.split(/\s*\|\s*/);const d=/^(?:(\d{4})\.)?(\d{1,2})\.(\d{1,2})\.?$/.exec(cells[4]||'');
        if(d){
          const cutoffKst=new Date(end+9*3600000), month=Number(d[2]);let year=Number(d[1] || cutoffKst.getUTCFullYear());
          if(!d[1] && cutoffKst.getUTCMonth()<=1 && month>=11)year--;
          const midnight=Date.UTC(year,month-1,Number(d[3]))-9*3600000;
          calendar.push(midnight);
        }else calendar.push(null);
      }
      if(row && !skip.test(row[2])) {
        const [_,id,category,link,title]=row;
        if(priority.has(id) || (!/트레이드|크라운|이펙작|엠블|카드실드|카드 실드|나눠주기|교환/.test(title) && (interest.test(category+' '+title) || /질문/.test(category) || additional.some(word=>title.includes(word)))))
          posts.push({id,category:category.trim(),title:title.trim(),link:+link,ref:s.ref});
      }
      if(/【\d+†(?:다음|끝|처음|이전)】/.test(l.s) && /【\d+†\d+】/.test(l.s))
        for(const m of l.s.matchAll(/【(\d+)†(\d+|다음|이전)】/g)) nav[m[2]]=+m[1];
    }
    const nums=lines(s.body).map(l=>/^(\d{5,})\s*\|/.exec(l.s)).filter(Boolean);
    return {page,url:s.url,ref:s.ref,nav,posts,rowIds:nums.map(m=>m[1]),seenRows:nums.length,all_board_rows_predate_window:calendar.length>=25 && calendar.every(t=>t!==null && t+86400000<=start),observed_at:iso()};
  }
  async function hydrate(group) {
    const focused=await request({open:group.map(s=>({ref_id:s.ref,lineno:478})),n_tokens:Math.min(16000,6000*group.length)});
    for(const x of focused) {
      if(!isBoard(x.url))continue;
      let d=parseList(x,pageNumber(x.url));
      if(d.seenRows<48 || !Object.keys(d.nav).length) {
        const f=await request({find:[{ref_id:x.ref,pattern:'작성일'}],n_tokens:1200});
        const n=f.flatMap(z=>lines(z.body)).find(l=>l.s.includes('작성일') && l.s.includes('글쓴이'))?.n;
        const again=await request({open:[{ref_id:x.ref,lineno:n ? n+(Object.keys(d.nav).length?21:52) : 482}],n_tokens:6900});
        if(again[0]){
          const extra=parseList(again[0],pageNumber(x.url));
          if(Object.keys(extra.nav).length)d={...d,nav:extra.nav,ref:extra.ref};
          d.posts=[...new Map([...d.posts,...extra.posts].map(c=>[c.id,c])).values()];
          d.rowIds=[...new Set([...d.rowIds,...extra.rowIds])];d.seenRows=d.rowIds.length;
          d.all_board_rows_predate_window=d.all_board_rows_predate_window||extra.all_board_rows_predate_window;
        }
        if(!Object.keys(d.nav).length||d.posts.length===0){
          const retry=await request({open:[{ref_id:x.ref,lineno:483}],n_tokens:6000});
          if(retry[0]){
            const full=parseList(retry[0],pageNumber(x.url));
            if(Object.keys(full.nav).length)d={...d,nav:full.nav,ref:full.ref};
            d.posts=[...new Map([...d.posts,...full.posts].map(c=>[c.id,c])).values()];
            d.rowIds=[...new Set([...d.rowIds,...full.rowIds])];d.seenRows=d.rowIds.length;
          }
        }
      }
      state.boards[d.page]=d;
    }
  }
  // Follow only actual pagination links. The following group starts at the
  // site's own 다음 link, including when its numeric label is not on this page.
  let frontier=[];
  let p0=await request({open:[{ref_id:board}],n_tokens:900});
  if(p0[0] && isBoard(p0[0].url)) {await hydrate([p0[0]]);frontier=[1];}
  const thisSession=new Set(frontier), asked=new Set();
  // Persist actual index URLs across process boundaries, never transient web
  // reference IDs. Reopen those previously discovered native board pages.
  const bookmarks=wanted.filter(n=>n!==1 && isBoard(state.boards[n]?.url || ''));
  const loadBooks=async ns=>{
    const refs=await request({open:ns.map(n=>({ref_id:state.boards[n].url,lineno:478})),n_tokens:11500});
    for(const doc of refs) if(isBoard(doc.url)){
      const n=pageNumber(doc.url),d=parseList(doc,n);if(!d.posts.length||!Object.keys(d.nav).length){await hydrate([doc]);}else state.boards[n]=d;
      if(!thisSession.has(n)){thisSession.add(n);frontier.push(n);}
    }
  };
  const bundles=[];for(let i=0;i<bookmarks.length;i+=2)bundles.push(bookmarks.slice(i,i+2));
  for(let i=0;i<bundles.length && !halted;i+=parallelism)await Promise.all(bundles.slice(i,i+parallelism).map(loadBooks));
  while(frontier.length && !halted) {
    const clicks=[];
    for(const num of frontier){
      const d=state.boards[num]; if(!d || d.all_board_rows_predate_window)continue;
      const nums=Object.keys(d.nav).filter(x=>/^\d+$/.test(x)).map(Number);
      for(const pg of wanted)if(!thisSession.has(pg) && !asked.has(pg) && d.nav[pg]) {clicks.push({ref_id:d.ref,id:d.nav[pg]});asked.add(pg);}
      const bound=Math.max(num,...nums);
      if(wanted.some(n=>n>bound) && d.nav['다음'] && !asked.has(bound+1) && !thisSession.has(bound+1)) {clicks.push({ref_id:d.ref,id:d.nav['다음']});asked.add(bound+1);}
    }
    const next=[];
    for(let i=0;i<clicks.length&&!halted;i+=5) {
      const refs=(await request({click:clicks.slice(i,i+5),n_tokens:850})).filter(s=>isBoard(s.url));
      for(let j=0;j<refs.length;j+=2) {await hydrate(refs.slice(j,j+2));}
      for(const s of refs){const n=pageNumber(s.url);if(state.boards[n]&&!thisSession.has(n)){next.push(n);thisSession.add(n);}}
    }
    frontier=next;await checkpoint();
  }
  const groups=wanted.filter(n=>thisSession.has(n)).map(n=>({d:state.boards[n],i:0}));
  const todo=[], pending=new Set();
  for (const rank of [true,false]) {
    const qs=groups.map(({d})=>d.posts.filter(x=>priority.has(x.id)===rank).sort((x,y)=>Number(/덱리|채용|대체|승률|등반|원툴|상성/.test(y.category+' '+y.title))-Number(/덱리|채용|대체|승률|등반|원툴|상성/.test(x.category+' '+x.title))).map(x=>({...x,page:d.page,ref:x.ref || d.ref})));
    while(qs.some(x=>x.length)) for(const q of qs){let x=q.shift();if(x&&!pending.has(x.id)&&(!state.records[x.id] || config.retryUnresolved && !state.records[x.id].directly_opened)){pending.add(x.id);todo.push(x);}}
  }
  function parsePost(doc,c) {
    if (!isPost(doc.url) || qp(doc.url,'no')!==c.id) return;
    const ls=lines(doc.body);const marker=ls.findIndex(l=>l.s.includes('## 갤러리 본문 영역'));
    const heading=ls.findIndex((l,i)=>i>marker && /^### \[/.test(l.s));
    if(heading<0) return;
    const headingTitle=strip(ls[heading].s).replace(/^### \[[^\]]*\]\s*/,'').replace(/\s*(?:모바일|앱)에서 작성\s*$/,'');
    const comparable=s=>s.replace(/[^\p{L}\p{N}]/gu,'');
    if(!comparable(headingTitle).includes(comparable(c.title))&&!comparable(c.title).includes(comparable(headingTitle)))return;
    let t;
    const who=ls.slice(heading+1,heading+8).find(l=>{t=/^(.*?)\s+(\d{4})\.(\d\d)\.(\d\d)\s+(\d\d:\d\d:\d\d)$/.exec(strip(l.s));return Boolean(t);});
    if(!who || !t)return;
    const author=t[1].split(/Image:|갤로그로/)[0].replace(/\s*\((?:\d{1,3}\.){1,3}\d{1,3}\)\s*$/,'').trim();
    const rawTime=t.slice(2,5).join('.')+' '+t[5],stamp=Date.parse(t[2]+'-'+t[3]+'-'+t[4]+'T'+t[5]+'+09:00');
    const k=ls.findIndex(l=>l.n>who.n && l.s==='닫기');
    if(k<0 || !author || !Number.isFinite(stamp))return;
    const clean=[];let endLine=null,last=ls[k].n,continuous=true,unidentifiedImages=false;
    for(const l of ls.slice(k+1)){
      if(l.n!==last+1)continuous=false;last=l.n;
      if(/^(?:추천검색|### 추천 비추천|## 댓글 영역|원본 첨부파일|Image: 자동등록방지)/.test(l.s)){endLine=l.n;break;}
      if(/Image/i.test(l.s))unidentifiedImages=true;
      if(!l.s || /^(Image:|【\d+†Image:|\[Input|\[Button|[-–]\s*dc official App)/i.test(l.s))continue;
      const plain=strip(l.s).replace(/(?:^|\s)Image(?=\s|$)/g,' ').trim();
      if(plain)clean.push(plain);
    }
    const body=clean.join(' ').replace(/\s+/g,' ').trim(), inWindow=stamp>=start && stamp<=end;
    const secs=(end-stamp)/3600000;
    const complete=Boolean(endLine!==null && continuous && body);
    const normalized=body.normalize('NFC').replace(/\s+/gu,' ').trim();
    const result={body_complete:complete,body_normalization:'dc-web-visible-text-nfc-whitespace-v1',body_sha256:complete?dcSha256(normalized):null,
      contains_embedded_images:unidentifiedImages,platform:'dcinside',community:'pokemontcgpocket',source_id:c.id,parent_thread_id:c.id,kind:'post',
      canonical_url:'https://gall.dcinside.com/mgallery/board/view/?id=pokemontcgpocket&no='+c.id,
      author,created_utc:new Date(stamp).toISOString().replace('.000Z','Z'),publication_time_precision:'second',time_evidence:rawTime+' KST (UTC+09:00)',original_title:headingTitle,
      verified_at:iso(),source_ref:doc.ref,board_page:c.page,directly_opened:true,eligible:false,
      window_slice:inWindow?(secs<24?'0-24h':secs<48?'24-48h':'48-72h'):null,
      review_state:inWindow&&body?'needs_review':inWindow?'no_readable_body':'outside_window',
      verification_method:'官方专板真实标题链接 click；原帖编号、正文区标题、署名和韩国原发时刻同位核对。'};
    if(body)result.private_review_excerpt=body.split(/\s+/).slice(0,21).join(' ').slice(0,180);
    return {result,body};
  }
  const runGroups=async(rows,fn,size) => {
    const chunks=[];for(let i=0;i<rows.length;i+=size)chunks.push(rows.slice(i,i+size));
    for(let i=0;i<chunks.length&&!halted;i+=parallelism){
      const out=await Promise.allSettled(chunks.slice(i,i+parallelism).map(fn));
      out.filter(r=>r.status==='rejected').forEach(r=>warn('batch',r.reason));
      await checkpoint();
    }
  };
  const batch=todo.slice(0,maxReads), total=batch.length;
  await runGroups(batch,async chunk=>{
    const docs=await request({click:chunk.map(x=>({ref_id:x.ref,id:x.link})),n_tokens:1900});
    const m=new Map(chunk.map(c=>[c.id,c]));
    const legit=docs.filter(x=>isPost(x.url)&&m.has(qp(x.url,'no')));
    for(let j=0;j<legit.length&&!halted;j+=3){
      const focus=await request({open:legit.slice(j,j+3).map(x=>({ref_id:x.ref,lineno:395})),n_tokens:8000});
      for(const d of focus){
        const c=m.get(qp(d.url,'no'));if(!c)continue;
        let post=parsePost(d,c);
        if(!post){
          const f=await request({find:[{ref_id:d.ref,pattern:'갤러리 본문 영역'}],n_tokens:800});
          const n=f.flatMap(s=>lines(s.body)).find(l=>l.s.includes('## 갤러리 본문 영역'))?.n;
          if(n){const extra=await request({open:[{ref_id:d.ref,lineno:n+17}],n_tokens:3200});if(extra[0])post=parsePost(extra[0],c);}
        }
        if(!post)continue;
        const {result,body}=post;
        const sig=config.reviewSignatures?.[c.id];
        if(result.review_state==='needs_review' && result.body_complete && sig?.review_scope==='verified_complete_visible_text' && sig.source_id===c.id && sig.author===result.author && Date.parse(sig.created_utc)===Date.parse(result.created_utc) && sig.original_title===result.original_title && sig.body_normalization===result.body_normalization && sig.body_sha256===result.body_sha256 && sig.fully_text_supported===true && sig.evidence && Array.isArray(sig.species)){
          result.eligible=true;result.evidence=sig.evidence;result.species=sig.species;result.review_state='same_complete_text_reverified';
        }else if(result.review_state==='needs_review' && config.review){
          const v=await config.review({...result},body);
          if(v?.eligible && typeof v.anchor==='string' && v.anchor.length>=5 && body.includes(v.anchor) && v.evidence && Array.isArray(v.species)){
            result.eligible=true;result.evidence=v.evidence;result.species=v.species;result.review_state='substantive_original_reviewed';
          }else if(v?.eligible===false){result.review_state='excluded';result.exclusion_reason=v.reason || '不足以核实构筑。';}
        }
        state.records[c.id]=result;
      }
    }
    for(const c of chunk)if(!state.records[c.id])state.records[c.id]={platform:'dcinside',source_id:c.id,parent_thread_id:c.id,canonical_url:'https://gall.dcinside.com/mgallery/board/view/?id=pokemontcgpocket&no='+c.id,original_title:c.title,board_page:c.page,directly_opened:false,eligible:false,review_state:'unresolved_after_click',verified_at:iso()};
  },6);
  const records=Object.values(state.records);
  const dated=records.filter(r=>r.created_utc).map(r=>r.created_utc).sort();
  const slices=Object.fromEntries(['0-24h','24-48h','48-72h'].map(k=>[k,{with_body:records.filter(r=>r.window_slice===k&&r.private_review_excerpt).length,eligible:records.filter(r=>r.window_slice===k&&r.eligible).length}]));
  const before=records.filter(r=>r.created_utc&&Date.parse(r.created_utc)<start).length;
  const boundaryPages=Object.values(state.boards).filter(b=>b.all_board_rows_predate_window).map(b=>b.page);
  return {records,state,stats:{window:state.window,timezone:'Asia/Seoul (UTC+09:00)',read_service_calls:state.requests,
    slices,partial_board_pages:groups.filter(q=>q.d.seenRows<50 || !Object.keys(q.d.nav).length).map(q=>q.d.page),oldest_opened_utc:dated[0]||null,newest_opened_utc:dated.at(-1)||null,opened_before_window:before,boundary_pages:boundaryPages,pages_scanned:[...thisSession].sort((a,b)=>a-b),page_rows_observed:groups.reduce((s,x)=>s+x.d.seenRows,0),
    candidates_on_selected_pages:groups.reduce((s,x)=>s+x.d.posts.length,0),attempted_in_this_invocation:total,
    directly_opened:records.filter(r=>r.directly_opened).length,in_window_with_body:records.filter(r=>r.window_slice&&r.private_review_excerpt).length,
    strict_eligible:records.filter(r=>r.eligible).length,stop_reason:halted?'origin_restricted':todo.length>maxReads?'read_budget':'selected_pages_exhausted',
    remaining_selected_candidates:Math.max(0,todo.length-total)}};
}
if(typeof module!=='undefined')module.exports={collectDC,dcSha256};
