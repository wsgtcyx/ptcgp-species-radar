#!/usr/bin/env python3
"""Build an auditable rolling pool from paired, full local archives. No network access."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import tempfile
from urllib.parse import parse_qs, urlsplit

UTC = timezone.utc
SAFE_RUN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,119}\Z")
HOSTS = {
    "youtube": {"youtube.com","www.youtube.com","m.youtube.com","youtu.be"},
    "dcinside": {"gall.dcinside.com","m.dcinside.com"},
    "5ch": {"medaka.5ch.io","medaka.5ch.net"},
    "pocketmads": {"app.pocketmads.com"}, "bluesky": {"bsky.app"},
    "reddit": {"reddit.com","www.reddit.com","old.reddit.com","new.reddit.com","redd.it"},
    "note": {"note.com","www.note.com"}, "x": {"x.com","www.x.com","twitter.com","www.twitter.com"},
}
EMPTY = {"", "unknown", "null", "none", "n/a", "[deleted]", "[removed]", "未核", "不明"}
PENDING = {"needs_review","not_reviewed","pending","unverified","inaccessible","unread"}
REVOKED = {"withdrawn","retracted","removed","deleted","invalidated","rejected","excluded_substantive"}
FAILURE_ONLY = re.compile(r"未能|无法核|未从本轮可读|原视频内容未取得|未核读|图片未读|(?:时间|基准).{0,10}(?:不清|无法|未核)|待复核|仅相对时间|unverified|unread|not (?:read|verified)|unavailable|login_required|timeout", re.I)
SUBSTANTIVE_REJECTION = re.compile(r"纯开包|只.{0,4}(?:晒|抽卡|开包)|非(?:本人原创|玩家原创|手游|已验证构筑)|缺少具体构筑|无具体卡位|未增加独立|转发|转载|实体卡|官方公告|重复牌表|泛评|泛问|无(?:关|构筑|牌表)|广告|卡位理由不足|内容已删除|no (?:deck|substantive)|off.topic|repost|spam",re.I)
GENERIC = re.compile(r"^(?:构筑讨论|玩家构筑|已核实|见原文|同上|无|待核验|玩家实战|deck discussion|verified|needs.review|n/?a|unknown)[.!。 ]*$",re.I)

def when(value):
    try:
        v = datetime.fromisoformat(str(value).replace("Z","+00:00"))
        return v.astimezone(UTC) if v.utcoffset() is not None else None
    except (ValueError,TypeError,OverflowError):
        return None

def iso(dt):
    return dt.isoformat().replace("+00:00","Z")

def text(v):
    return v.strip() if isinstance(v,str) else ""

def clean_platform(v):
    p=text(v).casefold()
    return {"twitter":"x","bsky":"bluesky"}.get(p,p)

def clean_id(p,value,kind=""):
    s=str(value or "").strip()
    if p=="reddit" and s:
        return s.lower() if s.lower().startswith(("t1_","t3_")) else ("t1_" if kind in ("comment","reply") else "t3_")+s.lower()
    return s

def native_key(platform, url):
    """Extract a first-party original identifier without discarding nested comment/floor identity."""
    try:
        u=urlsplit(text(url))
        if u.scheme!="https" or u.hostname not in HOSTS.get(platform,()) or u.username or u.password or u.port not in (443,None):return None
    except ValueError:return None
    path=u.path.strip("/");q=parse_qs(u.query)
    if platform=="5ch":
        m=re.fullmatch(r"test/read\.cgi/([\w-]+)/(\d{9,11})(?:/(\d+))?",path)
        if not m or m[1]!="poke":return None
        n=m[3] or u.fragment
        if not n.isdigit() or (m[3] and u.fragment and u.fragment!=m[3]):return None
        return m[2]+"-"+str(int(n))
    if platform=="youtube":
        if u.hostname=="youtu.be":v=path
        elif path=="watch":v=q.get("v",[""])[0]
        else:
            m=re.fullmatch(r"(?:shorts|live|embed)/([\w-]+)",path);v=m[1] if m else ""
        return v if re.fullmatch(r"[\w-]{11}",v) else None
    if platform=="dcinside":
        if u.hostname=="m.dcinside.com":
            m=re.fullmatch(r"(?:board/)?(pokemontcgpocket)/(\d+)",path)
            board,num=(m[1],m[2]) if m else ("","")
        else:
            if not re.fullmatch(r"(?:(?:mgallery|mini)/)?board/view",path):return None
            board,num=q.get("id",[""])[0],q.get("no",[""])[0]
        if board!="pokemontcgpocket" or not num.isdigit():return None
        if u.fragment or any(k in q for k in ("comment_no","cno")):return None
        return num
    if platform=="bluesky":
        m=re.fullmatch(r"profile/([^/]+)/post/([a-z2-7]{13})",path)
        return ("bsky",m[1].lower(),m[2]) if m else None
    if platform=="reddit":
        if u.hostname=="redd.it":return "t3_"+path if re.fullmatch("[a-z0-9]+",path) else None
        m=re.fullmatch(r"(?:r/[^/]+/)?comments/([a-z0-9]+)(?:/[^/]+(?:/([a-z0-9]+))?)?",path,re.I)
        return ("t1_"+m[2].lower() if m[2] else "t3_"+m[1].lower()) if m else None
    if platform=="pocketmads":
        m=re.fullmatch(r"feed/([0-9a-fA-F-]{36})",path);return m[1].lower() if m else None
    if platform=="note":
        m=re.fullmatch(r"[^/]+/n/(n[0-9a-zA-Z]+)",path);return m[1] if m else None
    if platform=="x":
        m=re.fullmatch(r"[^/]+/status/(\d+)(?:/(?:photo|video)/\d+)?",path);return m[1] if m else None
    return None

def identity(row):
    p=clean_platform(row.get("platform"))
    sid=clean_id(p,row.get("source_id"),row.get("kind"))
    native=native_key(p,row.get("canonical_url"))
    match=bool(native and native==sid)
    if p=="bluesky" and isinstance(native,tuple):
        uri=re.fullmatch(r"at://(did:[^/]+)/app\.bsky\.feed\.post/([a-z2-7]{13})",sid)
        match=bool(uri and uri[2]==native[2] and (not row.get("author_did") or row["author_did"]==uri[1]) and (not native[1].startswith("did:") or native[1]==uri[1]))
    return p,sid,native,match

def publication(row):
    has_exact=row.get("created_utc") not in (None,"")
    point=when(row.get("created_utc")) if has_exact else None
    if has_exact and point is None:return None
    bounds=row.get("published_at_bounds_utc")
    if bounds is not None:
        if not isinstance(bounds,(list,tuple)) or len(bounds)!=2:return None
        a,b=map(when,bounds)
        if not a or not b or a>b or (point and not a<=point<=b):return None
        if not point:return (a,b)
    return (point,point) if point else None

def resolution(row, moment):
    precision=" ".join(text(row.get(k)) for k in ("publication_precision","publication_time_precision","verification_method"))
    if moment.microsecond==0 and re.search(r"保留到秒|整秒|to (?:whole )?seconds?|second.precision",precision,re.I):
        return timedelta(microseconds=999999)
    return timedelta()

def action(row):
    state=text(row.get("review_state")).lower()
    why=" ".join(text(row.get(k)) for k in ("exclusion_reason","reason"))
    if row.get("duplicate_of"):return "alias"
    if state in REVOKED or row.get("retracted") is True or row.get("invalidated") is True or row.get("source_http_status") in (404,410):return "reject"
    if row.get("eligible") is True:return "positive"
    if row.get("directly_opened") is not True or state in PENDING or row.get("eligible") is not False:return "unknown"
    if SUBSTANTIVE_REJECTION.search(why):return "reject"
    if FAILURE_ONLY.search(why):return "unknown"
    if why or state in {"excluded","not_qualified"}:return "reject"
    return "unknown"

def validate(row, source_window, target_window, archive_generated):
    p,sid,native,matches=identity(row)
    if not matches:return "unmatched_permalink"
    if row.get("directly_opened") is not True or row.get("is_pocket") is False:return "not_first_party_reviewed"
    if not any(text(row.get(k)) for k in ("verification_method","verified_ref","source_web_ref","web_ref")):return "missing_observation_method"
    if not text(row.get("author")) or text(row.get("author")).lower() in EMPTY or not text(str(row.get("parent_thread_id") or "")):return "missing_attribution"
    body=text(row.get("evidence"))
    if len(re.sub(r"\s","",body))<6 or GENERIC.fullmatch(body) or body==text(row.get("title")):return "missing_substantive_summary"
    interval=publication(row);verified=when(row.get("verified_at"))
    if not interval or not verified or verified<interval[0]:return "invalid_time"
    if not all(lo<=interval[0]<=interval[1]<=hi for lo,hi in (source_window,target_window)):return "outside_window"
    if verified<source_window[1] or verified>archive_generated:return "verification_outside_archive"
    return None

def timestamp_window(obj):
    w=obj.get("window") or {}
    lo,hi=when(w.get("start")),when(w.get("end"))
    if not lo or not hi or hi-lo!=timedelta(hours=72):raise ValueError("Expected an explicit 72-hour frozen window")
    return lo,hi

def load_pair(run, report_file, evidence_file):
    raw=[Path(x).read_bytes() for x in (report_file,evidence_file)];report,evidence=[json.loads(b) for b in raw]
    run=run or report.get("run_id")
    if not isinstance(run,str) or not SAFE_RUN.fullmatch(run) or run!=report.get("run_id") or run!=evidence.get("run_id"):raise ValueError(f"Report/evidence run mismatch: {run!r}")
    win=timestamp_window(report)
    if timestamp_window(evidence)!=win:raise ValueError("Report/evidence window mismatch: "+run)
    records=evidence.get("records"); counts=report.get("reporting") or {}; ec=evidence.get("reporting") or {}
    if not isinstance(records,list) or any(not isinstance(x,dict) for x in records):raise ValueError("Missing row array: "+run)
    expected=counts.get("reviewed_unique_urls"); positive=counts.get("strict_eligible_count")
    urls={r.get("canonical_url") for r in records if r.get("canonical_url")}
    pos=[r for r in records if r.get("eligible") is True]
    if type(expected) is not int or expected not in (len(records),len(urls)) or type(positive) is not int or positive not in (len(pos),len({(r.get("platform"),r.get("source_id")) for r in pos})):raise ValueError("Incomplete or mismatched row counts: "+run)
    if any(k in ec and ec[k]!=counts[k] for k in ("strict_eligible_count","reviewed_unique_urls")):raise ValueError("Embedded and report counts disagree: "+run)
    generated=when(report.get("generated_at") or evidence.get("generated_at"))
    if not generated:raise ValueError("Missing archive completion time: "+run)
    return dict(run=run,win=win,records=records,generated=generated,sha=[hashlib.sha256(b).hexdigest() for b in raw],declared=positive)

class Sets:
    def __init__(self):self.parent={}
    def root(self,x):
        self.parent.setdefault(x,x)
        while self.parent[x]!=x:
            self.parent[x]=self.parent[self.parent[x]];x=self.parent[x]
        return x
    def join(self,a,b):self.parent[self.root(a)]=self.root(b)

def author_identity(p,r):
    name=text(r.get("author"))
    return name.removeprefix("ID:") if p=="5ch" else name.casefold()

def row_conflict(rows):
    authors,stable,roots=set(),set(),set()
    low=[];high=[]
    for r in rows:
        p=clean_platform(r.get("platform"));a=author_identity(p,r)
        if a:authors.add(a)
        sid=text(r.get("author_id")) or text(r.get("author_did"))
        if sid:stable.add(sid)
        root=clean_id(p,r.get("parent_thread_id"),"post")
        if root:roots.add(root)
        t=publication(r)
        if t:
            low.append(t[0]);high.append(t[1]+(resolution(r,t[1]) if t[0]==t[1] else timedelta()))
    all_stable=all(text(r.get("author_id")) or text(r.get("author_did")) for r in rows)
    return len(roots)>1 or len(stable)>1 or (len(authors)>1 and not (len(stable)==1 and all_stable)) or (low and max(low)>min(high))

def build(current,histories,asof=None):
    runs=[current]+histories
    if len({x["run"] for x in runs})!=len(runs):raise ValueError("Repeated run in input")
    if any(h["win"][1]>current["win"][1] for h in histories):raise ValueError("History starts after target run")
    if asof and current["generated"]>asof:raise ValueError("Current archive was not yet available at requested as-of time")
    runs=sorted((h for h in runs if not asof or h["generated"]<=asof),key=lambda h:(h is current,h["win"][1],h["run"]),reverse=True)
    identities=Sets();events=[];stats=Counter();invalid_nodes=set()
    for rank,h in enumerate(runs):
        for r in h["records"]:
            p,sid,native,matches=identity(r);a=action(r)
            if not p or not sid or p not in HOSTS:continue
            if asof and when(r.get("verified_at")) and when(r["verified_at"])>asof:continue
            key=("id",p,sid);identities.root(key)
            if native:
                urlkey=("url",p,native)
                identities.join(key,urlkey)
                if not matches:invalid_nodes.add(key)
            if a=="alias":
                # The duplicate's exclusion is not an editorial rejection of its original.
                # Only explicit duplicate pointers are trusted; links and similar prose are never sufficient.
                dup=r["duplicate_of"];dest=None
                if isinstance(dup,dict):dest=(clean_platform(dup.get("platform")),clean_id(clean_platform(dup.get("platform")),dup.get("source_id"),dup.get("kind")))
                elif isinstance(dup,str):
                    platform,sep,other=dup.partition(":")
                    if sep and platform in HOSTS and other:dest=(platform,clean_id(platform,other))
                    elif dup.startswith("https://"):
                        for platform in HOSTS:
                            dk=native_key(platform,dup)
                            if dk:identities.join(key,("url",platform,dk));break
                    elif ":" not in dup:dest=(p,clean_id(p,dup))
                if dest and all(dest):identities.join(key,("id",*dest))
                continue
            err=validate(r,h["win"],current["win"],h["generated"]) if a=="positive" else None
            if err:stats[err]+=1
            events.append((key,rank,h,r,a,err))
    groups=defaultdict(list)
    for key,*ev in events:groups[identities.root(key)].append(ev)
    bad={identities.root(k) for k in invalid_nodes}
    output=[];origin_counts=Counter();overlap=Counter();blocked=[];conflicted=[];seen_as_unknown=0
    for key,ev in groups.items():
        good=[x for x in ev if x[3]=="positive" and not x[4]]
        if not good:continue
        identities_by_native=defaultdict(set)
        for _,_,r,_,_ in ev:
            p,sid,native,_=identity(r)
            if native:identities_by_native[(p,native)].add(sid)
        if key in bad or any(len(v)>1 for v in identities_by_native.values()):
            conflicted.append([key[1],str(key[2]),"id-url mismatch"]);continue
        # Assert compatible attribution only among observations of the SAME original.
        # A proven duplicate on another platform may have its own time, publisher and root.
        originals=defaultdict(list)
        for _,_,r,_,_ in good:
            p,sid,_,_=identity(r);originals[(p,sid)].append(r)
        if any(row_conflict(rs) for rs in originals.values()):
            conflicted.append([key[1],str(key[2]),"attribution or publication disagreement"]);continue
        # A rejected/dead duplicate copy cannot revoke a distinct, still-verified original.
        allowed=[]
        for _,same_source in originals.items():
            representative=same_source[0];p,sid,_,_=identity(representative)
            positives=[x for x in good if identity(x[2])[:2]==(p,sid)]
            newest_positive=min(x[0] for x in positives)
            rejection=[x for x in ev if x[3]=="reject" and x[0]<=newest_positive and identity(x[2])[:2]==(p,sid)]
            if rejection:
                rr=rejection[0][2];blocked.append([rr["platform"],rr["source_id"],text(rr.get("exclusion_reason")) or text(rr.get("reason")) or "explicit invalidation"])
            else:allowed.extend(positives)
        if not allowed:continue
        good=allowed
        newest=min(x[0] for x in good)
        best=sorted((x for x in good if x[0]==newest),key=lambda x:(str(x[2].get("verified_at")),json.dumps(x[2],sort_keys=True,ensure_ascii=False)),reverse=True)[0]
        _,h,r,_,_=best;p,sid,_,_=identity(r);this=h is current
        row={k:r[k] for k in ("canonical_url","author","evidence")}
        row.update(platform=p,source_id=sid,parent_thread_id=clean_id(p,r.get("parent_thread_id"),"post"),verified_at=iso(when(r["verified_at"])),species=r["species"] if isinstance(r.get("species"),list) else [],origin_run_id=h["run"],mode="this_run" if this else "retained")
        if when(r.get("created_utc")):row["created_utc"]=iso(when(r["created_utc"]))
        else:row["published_at_bounds_utc"]=[iso(z) for z in publication(r)]
        if p=="5ch":
            # Both source URL shapes are valid; normalize for consumers which discard fragments.
            thread,floor=sid.split("-")
            hostname=urlsplit(r["canonical_url"]).hostname
            row["canonical_url"]=f"https://{hostname}/test/read.cgi/poke/{thread}/{floor}"
        output.append(row);origin_counts[h["run"]]+=1
        for origin in {x[1]["run"] for x in good}:overlap[origin]+=1
        if not this and any(x[0]==0 and x[3]=="unknown" for x in ev):seen_as_unknown+=1
    def key_sort(r):return (r.get("created_utc") or r["published_at_bounds_utc"][0],r["platform"],r["source_id"])
    output.sort(key=key_sort,reverse=True);checked=sum(r["mode"]=="this_run" for r in output);retained=len(output)-checked
    summary=dict(usable=len(output),checked_this_run=checked,retained=retained,roots=len({(r["platform"],r["parent_thread_id"]) for r in output}))
    payload=dict(schema_version=1,run_id=current["run"],window={k:iso(v) for k,v in zip(("start","end"),current["win"])},target=150,counts=summary,records=output)
    audit=dict(run_id=current["run"],target=150,counts=summary,current_strict_source_report=current["declared"],current_pool_rows_reaching_150=checked>=150,origin_selected=dict(origin_counts),positive_appearances_among_selected_pool=dict(overlap),retained_with_current_unresolved_observation=seen_as_unknown,invalid_positive_observations=dict(stats),explicitly_rejected_identities=blocked,conflicts=conflicted,inputs=[dict(origin_run_id=h["run"],declared_eligible=h["declared"],report_sha256=h["sha"][0],evidence_sha256=h["sha"][1],generated_at=iso(h["generated"])) for h in runs],as_of=iso(asof) if asof else None,availability_note="Joined after all included archives became available. Historical observations were not opened in the target run; the usable total is never its collection gate.")
    return payload,audit

def dump(path,obj):
    target=Path(path);target.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w",encoding="utf-8",dir=target.parent,delete=False) as f:
        json.dump(obj,f,ensure_ascii=False,indent=2);f.write("\n");tmp=Path(f.name)
    tmp.replace(target)

def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument("--report",required=True);ap.add_argument("--evidence",required=True);ap.add_argument("--history",nargs=3,action="append",default=[],metavar=("RUN","REPORT","EVIDENCE"));ap.add_argument("--out",required=True);ap.add_argument("--audit");ap.add_argument("--as-of",help="Optional UTC-aware time. Exclude archives or verifications not yet available.")
    args=ap.parse_args();asof=when(args.as_of) if args.as_of else None
    if args.as_of and not asof:ap.error("--as-of must include an explicit timezone")
    data,audit=build(load_pair(None,args.report,args.evidence),[load_pair(*x) for x in args.history],asof)
    dump(args.out,data)
    if args.audit:dump(args.audit,audit)
    print(json.dumps(data["counts"],sort_keys=True))
if __name__=="__main__":main()
