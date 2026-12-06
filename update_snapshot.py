"""Prepare an unchanged Pages template with an audited report and evidence attached. No writes to GitHub."""
import argparse
import hashlib
from datetime import datetime,timezone,timedelta
from collections import Counter
import json
import os
from pathlib import Path
import re
import tempfile
import unicodedata
from urllib.parse import urlsplit,parse_qs
from urllib.request import Request,urlopen

TAGS=('radar-snapshot','radar-evidence')
ID=re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,119}\Z')
def read(path):return json.loads(path.read_text(encoding='utf-8'))
def iso(s):
    if not isinstance(s,str) or not s:raise ValueError('Missing timestamp')
    z=datetime.fromisoformat(s.replace('Z','+00:00'))
    if z.tzinfo is None or z.utcoffset() is None:raise ValueError('Timestamp missing its zone')
    return z.astimezone(timezone.utc)
def digest(b):return hashlib.sha256(b).hexdigest()
def git_blob(b):return hashlib.sha1(b'blob '+str(len(b)).encode()+b'\0'+b).hexdigest()
def url_ok(s):
    if not isinstance(s,str):return False
    u=urlsplit(s)
    return u.scheme in ('http','https') and bool(u.hostname) and not u.username and not u.password
def verify(r,e,topics=None):
    run=r.get('run_id')
    if not isinstance(run,str) or not ID.fullmatch(run) or e.get('run_id')!=run:raise ValueError('Mismatched or unsafe run_id')
    wr=r['window']; we=e['window'];lo,hi=iso(wr['start']),iso(wr['end'])
    if hi-lo!=timedelta(hours=72) or (lo,hi)!=(iso(we['start']),iso(we['end'])):raise ValueError('Expected the same frozen 72 hours in both files')
    expected=f'radar-feed/runs/{run}/'
    for key,file in [('evidence_path','evidence.json'),('history_path','report.json')]:
        if r['reporting'].get(key)!=expected+file:raise ValueError('Unexpected archive path for '+key)
    seen=set();urls=set();eligible=set();parents=set();opened=0;by=Counter()
    for row in e['records']:
        platform=row.get('platform');ident=row.get('source_id');link=row.get('canonical_url');key=(platform,ident)
        if not platform or not ident or key in seen or not url_ok(link) or link in urls:raise ValueError('Missing or duplicate identity/URL: '+str(key))
        seen.add(key);urls.add(link);opened+=row.get('directly_opened') is True
        if row.get('eligible') is not True:continue
        if row.get('directly_opened') is not True or not all(row.get(k) for k in ('author','parent_thread_id','verified_at')) or not (row.get('evidence') or row.get('summary')) or row.get('duplicate_of'):
            raise ValueError('Qualified record lacks attributable verified source text: '+str(key))
        checked=iso(row['verified_at'])
        if row.get('created_utc') is not None:t1=t2=iso(row['created_utc'])
        else:
            bounds=row.get('published_at_bounds_utc')
            if not isinstance(bounds,list) or len(bounds)!=2:raise ValueError('Invalid timestamp bounds: '+str(key))
            t1,t2=map(iso,bounds)
        if not lo<=t1<=t2<=hi or checked<t1:raise ValueError('Out of window or noncausal verification: '+str(key))
        eligible.add(key);parents.add((platform,row['parent_thread_id']));by[platform]+=1
    counts={'reviewed_unique_urls':len(seen),'actually_opened_unique_originals':opened,'strict_eligible_count':len(eligible),'verified_parent_thread_count':len(parents)}
    for tab in (r['reporting'],e.get('reporting',{}),r.get('audit',{})):
        if not tab:continue
        for k,n in counts.items():
            if (tab is r['reporting'] or k in tab) and tab.get(k)!=n:raise ValueError('Count mismatch in '+k)
        if isinstance(tab.get('per_platform_eligible'),dict):
            channels=tab['per_platform_eligible']
            if any((value is not None and (type(value) is not int or value!=by[key])) or (value is None and by[key]) for key,value in channels.items()) or any(key not in channels for key in by):raise ValueError('Platform tally mismatch')
    q=r['reporting'];goals=(q.get('source_goal',q.get('coverage_goal')),q.get('source_diversity_goal'))
    if not all(type(v) is int and v>0 for v in goals):raise ValueError('Missing explicit thresholds')
    passed=len(eligible)>=goals[0] and len(parents)>=goals[1]
    if not passed and q.get('quality_gate')=='passed':raise ValueError('Collection gate contradicts the measured counts')
    cs=r.get('candidates') or []
    stats={'run_id':run,'window_end':wr['end'],'passed':passed,**counts}
    if topics is not None:
        stats['topics']=verify_report_sidecar(r,topics)
    elif cs and (not passed or any('gap_check' in c for c in cs)):
        verify_topics(r,report_topics(r,e))
    return stats
def split(html):
    parts=[];vals=[];cursor=0
    for tag in TAGS:
        pat=re.compile(rb'(<script id="'+tag.encode()+rb'" type="application/json">)(.*?)(</script>)',re.S)
        matches=list(pat.finditer(html))
        if len(matches)!=1 or matches[0].start()<cursor:raise ValueError('Expected one stable '+tag+' placeholder')
        m=matches[0];parts.append(html[cursor:m.start(2)]);vals.append(m.group(2));cursor=m.end(2)
    parts.append(html[cursor:]);return parts,vals
def all_slots(html):
    parts,values=split(html)
    for tag in ('radar-usable','radar-topics'):
        marker=('<script id="'+tag+'"').encode()
        if marker not in html:continue
        if tag=='radar-topics' and len(values)!=3:raise ValueError('Topics slot requires the preceding usable slot')
        pattern=rb'('+marker+rb' type="application/json">)(.*?)(</script>)'
        matches=list(re.finditer(pattern,parts[-1],re.S))
        if html.count(marker)!=1 or len(matches)!=1:raise ValueError('Invalid slot '+tag)
        m=matches[0];tail=parts.pop();parts.extend([tail[:m.start(2)],tail[m.end(2):]]);values.append(m.group(2))
    return parts,values
def join_slots(parts,values):
    return b''.join(x for pair in zip(parts,values) for x in pair)+parts[-1]
def verify_usable(r,e,u):
    run=r['run_id'];c=u.get('counts') if isinstance(u,dict) else None
    if not isinstance(c,dict) or u.get('schema_version')!=1 or u.get('run_id')!=run or u.get('target')!=150 or not isinstance(u.get('records'),list):raise ValueError('Invalid usable manifest')
    start,end=[iso(r['window'][k]) for k in ('start','end')]
    if (start,end)!=tuple(iso(u['window'][k]) for k in ('start','end')):raise ValueError('Usable window differs from report')
    def key(row):return (row['platform'],str(row['source_id']))
    originals={key(row):row for row in e['records'] if row.get('eligible') is True}
    ids=set();links=set();roots=set();checked=retained=0
    for row in u['records']:
        ident=key(row);link=row.get('canonical_url');origin=row.get('origin_run_id')
        if not all(ident) or row.get('source_id') is None or ident in ids or not url_ok(link) or link in links or not all(row.get(f) for f in ('author','evidence','parent_thread_id')) or not isinstance(origin,str) or not ID.fullmatch(origin):raise ValueError('Invalid or duplicate usable source: '+str(ident))
        ids.add(ident);links.add(link);roots.add((ident[0],str(row['parent_thread_id'])))
        if row.get('created_utc') is not None:lo=hi=iso(row['created_utc'])
        else:
            bounds=row.get('published_at_bounds_utc')
            if not isinstance(bounds,list) or len(bounds)!=2:raise ValueError('Invalid usable time')
            lo,hi=map(iso,bounds)
        if not start<=lo<=hi<=end or iso(row['verified_at'])<lo:raise ValueError('Invalid usable time window')
        if row.get('mode')=='this_run':
            cur=originals.get(ident)
            if origin!=run or not cur or cur['canonical_url']!=link or str(cur['parent_thread_id'])!=str(row['parent_thread_id']):raise ValueError('Source is not a matching primary record')
            checked+=1
        elif row.get('mode')=='retained':
            if origin==run or ident in originals:raise ValueError('A current source cannot be retained')
            retained+=1
        else:raise ValueError('Invalid usable source classification')
    counts={'usable':len(ids),'checked_this_run':checked,'retained':retained,'roots':len(roots)}
    if checked!=len(originals) or any(type(c.get(k)) is not int or c.get(k)!=v for k,v in counts.items()):raise ValueError('Usable rollup disagrees with evidence')
    return counts
def source_key(row):
    platform,ident=row.get('platform'),row.get('source_id')
    if not isinstance(platform,str) or not platform.strip() or ident is None or not str(ident).strip():raise ValueError('Missing source identity')
    return (platform,str(ident))
def topic_author(row):
    name=unicodedata.normalize('NFKC',str(row.get('author') or '')).strip().casefold()
    if re.fullmatch(r'(?:名無し.*|匿名.*|anonymous|guest|unknown|deleted|\[deleted\]|名無しさん.*|ㅇ+|ᄋ+|이름없음)',name):
        account=next((row.get(k) for k in ('author_did','channel_id','stable_author_id') if row.get(k)),None)
        return (row['platform']+'|'+str(account)) if account else ''
    return name.lstrip('@')
def trusted_gap(g,start,generated):
    if g.get('status')!='missing' or g.get('registry_missing') is not True or not start<=iso(g.get('checked_at'))<=generated:return False
    status=g.get('http_status')
    if status in (404,410):return True
    if status not in (None,401,403,429,500,502,503,504):return False
    if not re.match(r'^https://(?:github\.com/wsgtcyx/tcgp/(?:tree|blob)/[^/]+/data/pokemon-decks(?:/|$)|api\.github\.com/repos/wsgtcyx/tcgp/contents/data/pokemon-decks(?:[/?]|$))',g.get('registry_url') or ''):return False
    checked=set()
    for item in g.get('directory_checks') or []:
        order=item.get('sort');pages=item.get('pages')
        if order not in ('name','popular') or item.get('missing') is not True or not isinstance(pages,list) or not pages:continue
        visited=set()
        for address in pages:
            parsed=urlsplit(address);query=parse_qs(parsed.query)
            if parsed.scheme!='https' or parsed.netloc!='www.pokemontcgpocket.app' or parsed.path.rstrip('/')!='/en/deck/pokemon' or query.get('sort',['popular'])!=[order]:return False
            page=query.get('page',['1'])
            if len(page)!=1 or not page[0].isdigit():return False
            visited.add(int(page[0]))
        total=item.get('total_pages',len(pages))
        if type(total) is int and 1<=total<=100 and visited==set(range(1,total+1)):checked.add(order)
    return checked=={'popular','name'}
def verify_topics(report,data):
    if not isinstance(data,dict) or data.get('schema_version')!=1 or data.get('run_id')!=report['run_id'] or type(data.get('minimum')) is not int or data['minimum']<5:raise ValueError('Invalid topic package identity or goal')
    start,end=[iso(report['window'][k]) for k in ('start','end')]
    if (start,end)!=tuple(iso(data['window'][k]) for k in ('start','end')) or end-start!=timedelta(hours=72):raise ValueError('Topic window differs')
    generated=iso(data.get('generated_at'))
    if generated<end:raise ValueError('Topics precede their window cutoff')
    rows=data.get('evidence_records');cs=data.get('candidates')
    if not isinstance(rows,list) or not isinstance(cs,list):raise ValueError('Missing topic evidence or candidates')
    by_id={};urls=set()
    for row in rows:
        key=source_key(row);link=row.get('canonical_url');text=row.get('evidence')
        if key in by_id or link in urls or not url_ok(link) or not all(row.get(k) for k in ('author','parent_thread_id')) or not isinstance(text,str) or not text.strip() or row.get('eligible') is False or row.get('directly_opened') is not True:raise ValueError('Invalid topic evidence '+str(key))
        if row.get('created_utc') is not None:lo=hi=iso(row['created_utc'])
        else:
            bounds=row.get('published_at_bounds_utc')
            if not isinstance(bounds,list) or len(bounds)!=2:raise ValueError('Topic source lacks precise time or a complete range')
            lo,hi=map(iso,bounds)
        if not start<=lo<=hi<=end or not lo<=iso(row.get('verified_at'))<=generated:raise ValueError('Topic source outside window or unverifiable original read')
        by_id[key]=row;urls.add(link)
    slugs=set()
    for c in cs:
        slug=c.get('slug');g=c.get('gap_check') or {};sources=c.get('sources')
        if not isinstance(slug,str) or not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*',slug) or slug in slugs:raise ValueError('Invalid or duplicate topic species')
        if c.get('target_url','').rstrip('/')!='https://www.pokemontcgpocket.app/en/deck/pokemon/'+slug or not trusted_gap(g,start,generated):raise ValueError('Missing verified species gap '+slug)
        if iso(g.get('checked_at'))>generated:raise ValueError('Gap check occurred after topic compilation')
        if not all(isinstance(c.get(k),str) and c[k].strip() for k in ('intent','decision')) or not any(isinstance(c.get(k),str) and c[k].strip() for k in ('player_question','reader_question','question')):raise ValueError('Missing actionable topic '+slug)
        if not isinstance(sources,list) or not sources:raise ValueError('No sources for '+slug)
        refs=set();gate_refs=set()
        for source in sources:
            key=source_key(source)
            if key in refs or key not in by_id:raise ValueError('Missing or duplicated topic citation '+str(key))
            if source.get('canonical_url') and source['canonical_url']!=by_id[key]['canonical_url']:raise ValueError('Topic source URL differs from its record')
            refs.add(key)
            if source.get('counts_for_topic_gate') is not False:gate_refs.add(key)
        authors={topic_author(by_id[k]) for k in gate_refs}-{''}
        roots={(by_id[k]['platform'],str(by_id[k]['parent_thread_id'])) for k in gate_refs}
        if len(authors)<2 or len(roots)<2:raise ValueError('Requires two distinguishable authors and two independent roots: '+slug)
        slugs.add(slug)
    return {'candidates':len(slugs),'minimum':data['minimum'],'shortfall':max(0,data['minimum']-len(slugs)),'evidence':len(by_id),'generated_at':data.get('generated_at')}
def verify_report_sidecar(report,topics):
    stats=verify_topics(report,topics)
    candidates=report.get('candidates') or []
    if not candidates:
        return stats
    # The immutable sidecar can supply originals from another verified batch.
    # Verify the report's own references against those exact evidence rows too.
    verify_topics(report,{**topics,'candidates':candidates})
    def citations(items):
        return {c['slug']:{(source_key(ref),ref.get('counts_for_topic_gate') is not False) for ref in c['sources']} for c in items}
    if citations(candidates)!=citations(topics['candidates']):
        raise ValueError('Report and sidecar candidate slugs or citations differ')
    return stats
def report_topics(r,e):
    cs=r.get('candidates') or []
    records={source_key(row):row for row in e['records'] if row.get('eligible') is True}
    for row in r.get('topic_evidence_records') or []:records.setdefault(source_key(row),row)
    referenced={source_key(source) for c in cs for source in (c.get('sources') or [])}
    return dict(schema_version=1,run_id=r['run_id'],window=r['window'],generated_at=r.get('topics_generated_at') or r.get('generated_at'),minimum=r.get('topics_minimum',5),candidates=cs,evidence_records=[records[k] for k in referenced if k in records])
def compact(value):return json.dumps(value,ensure_ascii=False,allow_nan=False,separators=(',',':')).replace('&','\\u0026').replace('<','\\u003c').replace('\u2028','\\u2028').replace('\u2029','\\u2029').encode()
def atomic(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        name=f.name
        try:f.write(data);f.flush();os.fsync(f.fileno())
        except BaseException:os.unlink(name);raise
    try:os.replace(name,path)
    finally:Path(name).unlink(missing_ok=True)
def open_public(u):
    with urlopen(Request(u,headers={'User-Agent':'radar-pages-readback','Cache-Control':'no-cache'}),timeout=30) as response:
        return response.read(),response.status,response.geturl()
def prepare(args):
    src=args.pinned_html.read_bytes()
    if git_blob(src)!=args.expected_blob:raise ValueError('Pinned main/index.html Git blob mismatch')
    report=read(args.report);evidence=read(args.evidence)
    parts,old=all_slots(src);old_report=json.loads(old[0])
    if isinstance(old_report,dict):
        old_end=iso(old_report['window']['end']);new_end=iso(report['window']['end'])
        if new_end<old_end or (new_end==old_end and iso(report['generated_at'])<iso(old_report['generated_at'])):raise ValueError('Input is older than the pinned snapshot')
    payloads=[report,evidence];addons={}
    for idx,name,validator,stat_name in [(2,'usable',lambda value:verify_usable(report,evidence,value),'usable_counts'),(3,'topics',lambda value:verify_report_sidecar(report,value),'topics')]:
        file=getattr(args,name,None)
        if idx>=len(old):
            if file:raise ValueError('This Pages template lacks a '+name+' slot')
            continue
        addon=read(file) if file else None
        if addon is None and not file and isinstance(old_report,dict) and old_report.get('run_id')==report['run_id']:
            prior=json.loads(old[idx])
            if prior is not None:
                try:validator(prior);addon=prior
                except (ValueError,KeyError,TypeError,AttributeError):pass
        if addon is not None and name=='usable':addons[stat_name]=validator(addon)
        elif addon is None and file:raise ValueError('Expected a complete '+name+' manifest')
        payloads.append(addon)
    stats=verify(report,evidence,payloads[3] if len(payloads)>3 else None)
    stats.update(addons)
    out=join_slots(parts,[compact(v) if json.loads(previous)!=v else previous for v,previous in zip(payloads,old)])
    new_parts,embedded=all_slots(out)
    if new_parts!=parts or [json.loads(c) for c in embedded]!=payloads:raise ValueError('Template or payload changed outside its intended slots')
    atomic(args.output,out)
    if args.output.read_bytes()!=out:raise ValueError('Local readback differs')
    return {**stats,'bytes':len(out),'sha256':digest(out),'base_blob':args.expected_blob,'new_blob':git_blob(out)}
def verify_public(args):
    expected=args.built_html.read_bytes()
    body,status,final_url=open_public(args.url)
    if body!=expected:raise ValueError('Public response differs from the prepared homepage')
    _,values=all_slots(body);report,evidence=map(json.loads,values[:2])
    topics=json.loads(values[3]) if len(values)>=4 else None
    counts=verify(report,evidence,topics)
    if len(values)>=3 and (addon:=json.loads(values[2])) is not None:counts['usable_counts']=verify_usable(report,evidence,addon)
    return {'status':status,'url':final_url,'sha256':digest(body),'bytes':len(body),**counts}
def main():
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='op',required=True)
    prep=sub.add_parser('prepare');prep.add_argument('pinned_html',type=Path);prep.add_argument('report',type=Path);prep.add_argument('evidence',type=Path);prep.add_argument('output',type=Path);prep.add_argument('--expected-blob',required=True);prep.add_argument('--usable',type=Path,help='Optional validated 72-hour usable manifest for this report')
    prep.add_argument('--topics',type=Path,help='Optional verified new-species editorial package for this report')
    check=sub.add_parser('verify-public');check.add_argument('built_html',type=Path);check.add_argument('--url',default='https://wsgtcyx.github.io/ptcgp-species-radar/')
    a=p.parse_args();result=prepare(a) if a.op=='prepare' else verify_public(a);print(json.dumps(result,ensure_ascii=False))
if __name__=='__main__':main()
