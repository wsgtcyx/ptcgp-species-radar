async function collect5(web, config = {}) {
  const floorPage = /^https:\/\/medaka\.5ch\.io\/test\/read\.cgi\/poke\/(\d{9,11})\/?$/;
  const board = "https://medaka.5ch.io/poke/";
  const end = new Date(config.end || config.windowEnd || Date.now()).getTime();
  const start = new Date(config.start || config.windowStart || end - 72 * 3600000).getTime();
  if (!Number.isFinite(start) || !Number.isFinite(end) || start > end) throw Error("Invalid UTC window");
  const maxCalls = Math.min(24, Math.max(2, Number(config.maxCalls) || 13));
  const perCall = Math.min(5, Math.max(1, Number(config.batchSize) || 4));
  const stride = Math.min(220, Math.max(50, Number(config.stride) || 105));
  const records = new Map(), errors = [], routes = [], pages = [];
  let calls = 0, stop = false;
  function sections(reply) {
    return (reply && reply.content || []).filter(b => b.type === "text")
      .flatMap(b => b.text.split(/\n-{25,}\s*\n/)).map(raw => {
        const ref = raw.match(/【(turn[\w]+)】/), total = raw.match(/Total lines:\s*(\d+)/);
        const lines = [...raw.matchAll(/^L(\d+): ?(.*)$/gm)].map(m => [Number(m[1]),m[2].trim()]);
        return {raw, ref:ref && ref[1], total:total && Number(total[1]), lines};
      });
  }
  async function call(args, phase) {
    if (calls >= maxCalls || stop) return [];
    calls++;
    try {
      const parts = sections(await web(args));
      for (const s of parts) {
        if (s.lines.length) continue;
        const limit = /\b(?:401|403|429)\b|Too Many Requests|rate limit|captcha/iu.test(s.raw);
        if (limit) stop = true;
        errors.push({phase,ref:s.ref,reason:limit?"origin or tool access/rate limit":"No readable source lines"});
      }
      return parts.filter(s => s.lines.length);
    } catch(e) {
      const reason=String(e).slice(0,190);
      if (/\b(?:401|403|429)\b|rate limit|captcha/i.test(reason)) stop = true;
      errors.push({phase,reason});return [];
    }
  }
  let url = config.threadUrl || config.threadUrls?.[0];
  if (url && !floorPage.test(url)) throw Error("Expected a first-party 5ch Pocket thread URL");
  let head, tailHead;
  if (!url) {
    const [listing] = await call({find:[{ref_id:board,pattern:"Pokémon TCG Pocket"}],n_tokens:1000},"board");
    const row = listing?.lines.map(x => x[1]).find(t => /【\d+†[^】]*Pok.mon TCG Pocket[^】]*】/i.test(t));
    const link = row?.match(/【(\d+)†[^】]*Pok.mon TCG Pocket[^】]*】/i);
    if (link) {
      [head]=await call({click:[{ref_id:listing.ref,id:Number(link[1])}],n_tokens:1200},"board-thread-link");
      const destination=head?.raw.match(/\((https:\/\/medaka\.5ch\.io\/test\/read\.cgi\/poke\/\d{9,11}\/)(l50)?\)/);
      url=destination?.[1];
      if(destination?.[2]){
        tailHead=head;
        const all=head.raw.match(/【(\d+)†(?:全部|全レス表示)】/);
        [head]=all ? await call({click:[{ref_id:tailHead.ref,id:Number(all[1])}],n_tokens:1500},"all-posts-link")
                  : await call({open:[{ref_id:url}],n_tokens:1500},"all-posts-root");
      }
    }
    routes.push({route:"board-discovery",board,ref:listing?.ref||null,thread_url:url||null});
  } else {
    [head]=await call({open:[{ref_id:url}],n_tokens:1300},"open-thread");
  }
  if (!head || !url || !floorPage.test(url) || !/Pok.mon TCG Pocket|ポケポケ/i.test(head.raw.split("\n")[0]) || !head.total) {
    errors.push({phase:"thread",reason:"No first-party Pocket title and complete root metadata"});
    return {routes,records:[],errors};
  }
  url=url.replace(/\/?$/,"/");const tid=url.match(floorPage)[1], rootRef=head.ref;
  const advertised=head.raw.match(/L\d+:\s*(\d+)コメント/);
  const floorHeader=/^\[Button:\s*(\d+)\]/;
  const stamp=/^(\d{4})\/(\d{2})\/(\d{2})\([^)]+\)\s+(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,3}))?\s+ID:([A-Za-z0-9+/._-]+)/;
  const signals=[["deck","デッキ|構築|レシピ|採用|入れて|入れ替|抜いて"],["mechanics","エネ|打点|撤退|交代|特性|加速|後列|ベンチ|進化|耐久"],["match","対面|対戦|使って|使った|実戦|回して|ランクマ|連勝|連敗|勝率|先攻|後攻|勝て|負け"],["question","対策|どう使|相性|使い方|どう組|どう勝|どう対処"]].map(([name,re])=>[name,new RegExp(re)]);
  const allFloors=new Map(),ranges=[], scopes=[], observedConflict=new Set();
  let lowerBound=null;
  async function ingest(s, scope="thread", trackBoundary=true) {
    // Isolate each view: offsets can shift between crawl revisions. Header, date, author
    // and full body terminator must all occur in a contiguous excerpt of this view.
    const observedAt=new Date().toISOString(), lines=s.lines;
    const span=[lines[0][0],lines[lines.length-1][0]];if(scope==="thread")ranges.push(span);
    const receipt={scope,ref:s.ref,line_range:span,observed_at:observedAt,source_crawl:s.raw.match(/Crawled:\s*([^;\n]+)/)?.[1]||null};
    pages.push(receipt);
    let slot=null;
    function finish() {
      if (!slot || !slot.ts || !slot.body.length) return;
      const block=slot;slot=null;
      const body=block.body.join(" ").replace(/\s+/g," ").trim();
      if(!body) return;
      const prior=allFloors.get(block.num);
      const fullVisibleBody=block.visible.join("\n").trim();
      const marker=block.utc+"|"+block.author+"|"+fullVisibleBody;
      if(prior && prior!==marker){observedConflict.add(block.num);records.delete(block.num);return}
      if (prior || observedConflict.has(block.num)) return;
      allFloors.set(block.num,marker);
      const ms=Date.parse(block.utc);
      if(ms<start){if(scope==="thread" && trackBoundary)lowerBound=Math.max(lowerBound||0,block.header);return}
      if(ms>end)return;
      const hints=signals.filter(([,re])=>re.test(body)).map(([name])=>name);
      const row={platform:"5ch",source_id:tid+"-"+block.num,parent_thread_id:tid,kind:"comment",floor_number:block.num,canonical_url:url+"#"+block.num,verification_parent_url:url,author:block.author,author_identity_scope:"rotating board posting ID",native_timestamp:block.ts,created_utc:block.utc,verified_at:observedAt,actual_opened:true,directly_opened:true,verified_ref:s.ref,source_lines:[block.header,block.last],verification_method:"A single contiguous first-party web excerpt supplied the numbered post header, native JST timestamp, public posting ID, and a bounded body.",semantic_hints:hints,eligible:null,review_state:"needs_review",body_length:body.length};
      if(config.includeReviewText===true)row.private_review_text=body.slice(0,320);
      records.set(block.num,row);scopes.push({row,body,fullVisibleBody});
    }
    let last=null;
    for(const [ln,txt] of lines){
      if(last!==null && ln!==last+1)slot=null;
      last=ln;
      const header=txt.match(floorHeader);
      if(header){finish();slot={num:+header[1],header:ln,body:[],visible:[]};continue}
      if(!slot)continue;
      if(/\[Button: 大砲\]|5ch即うp|^\* 【\d+†(?:全部|前100|次100)】/.test(txt)){finish();slot=null;continue}
      const m=txt.match(stamp);
      if(!slot.ts && m){
        const iso=m[1]+"-"+m[2]+"-"+m[3]+"T"+m[4]+":"+m[5]+":"+m[6]+"."+((m[7]||"").padEnd(3,"0"))+"+09:00";
        if(!Number.isFinite(Date.parse(iso))){slot=null;continue}
        slot.ts=m[0].split(" ID:")[0]+" JST";slot.utc=new Date(iso).toISOString();slot.author="ID:"+m[8];continue;
      }
      if(!slot.ts)continue;
      // Preserve every visible body line, including reply targets and link labels,
      // before removing UI/reply references for semantic screening.
      const clean=txt.replace(/【\d+†([^】]+)】/g,"$1");
      slot.visible.push(clean);
      if(!txt || /^\[(?:Button|Input):/.test(txt))continue;
      if(/^\s*(?:>>\d+\s*)+$/.test(clean))continue;
      slot.body.push(clean);slot.last=ln;
    }
    // Any trailing unclosed block is partial and is deliberately discarded.
  }
  await ingest(head,"thread",false);
  if(tailHead && calls<maxCalls){
    const lastViews=await call({open:[{ref_id:tailHead.ref,lineno:Math.max(1,tailHead.total-90)}],n_tokens:4200},"latest-view-tail");
    for(const p of lastViews)await ingest(p,"latest50",false);
  }
  let cursor=Math.max(1,head.total-60), batches=0;
  while(calls<maxCalls && !stop && cursor>0){
    if(lowerBound!==null && cursor<lowerBound-stride)break;
    const centers=[];
    for(let j=0;j<perCall && cursor>0;j++,cursor-=stride)centers.push(cursor);
    const pagesNow=await call({open:centers.map(lineno=>({ref_id:rootRef,lineno})),n_tokens:Math.min(14000,3000*centers.length)},"thread-line-batch");
    for(const part of pagesNow)await ingest(part);
    batches++;
    if(!pagesNow.length)break;
  }
  const rows=[...records.values()].sort((a,b)=>b.floor_number-a.floor_number);
  if(typeof config.onReviewBatch==="function"){
    const available=scopes.filter(s=>records.has(s.row.floor_number));
    for(let n=0;n<available.length;n+=20)await config.onReviewBatch(available.slice(n,n+20));
  }
  const gaps=[];
  const sorted=[...ranges].sort((a,b)=>a[0]-b[0]);let edge=-1;
  for(const [a,b] of sorted){if(edge>=0 && a>edge+1)gaps.push([edge+1,a-1]);edge=Math.max(edge,b)}
  const floorGaps=[];const nums=rows.map(x=>x.floor_number).sort((a,b)=>a-b);
  for(let j=1;j<nums.length;j++)if(nums[j]>nums[j-1]+1)floorGaps.push([nums[j-1]+1,nums[j]-1]);
  routes.push({route:"5ch-official-thread-web-line-batches",source:url,root_ref:rootRef,source_advertised_comments:advertised?+advertised[1]:null,latest_view_advertised_comments:tailHead?Number(tailHead.raw.match(/L\d+:\s*(\d+)コメント/)?.[1])||null:null,window_start:new Date(start).toISOString(),window_end:new Date(end).toISOString(),total_source_lines:head.total,web_calls:calls,batches,receipts:pages,returned_complete_floors_all_dates:allFloors.size,conflicting_floor_numbers:[...observedConflict],returned_window_floors:rows.length,hinted_for_editorial_review:rows.filter(r=>r.semantic_hints.length).length,old_boundary_observed:lowerBound!==null,next_unrequested_line_center:cursor>0?cursor:null,line_gaps_between_views:gaps,missing_floor_numbers_between_window_results:floorGaps,oldest_observed_utc:rows.at(-1)?.created_utc||null,newest_observed_utc:rows[0]?.created_utc||null,coverage:"Web-rendered records only. Crawler freshness can differ from origin. Unreturned ranges and attribution failures were not counted. Semantic hints are not qualification."});
  return {routes,records:rows,errors};
}
if (typeof module !== "undefined" && module.exports) module.exports={collect5};
