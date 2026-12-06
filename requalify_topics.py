#!/usr/bin/env python3
"""Reassess previously identified topic slugs into a *draft*. No network or publication.

python requalify_topics.py --prior previous/topics.json --report current/report.json \
    --site current/site.json --evidence current/evidence.json --reviews reviews.json \
    --as-of 2026-12-07T02:41:10Z --out current/topics-draft.json

Alternatively use --run-id ID --start ISO --end ISO. All clocks need a timezone.
Reviews are actual human/model editorial reviews from this run, not seed files:

  {"run_id": "CURRENT_ID", "reviews": [
    {"slug": "pichu", "reviewer": "editor", "reviewed_at": "TIMESTAMP",
     "reason": "What the linked players actually asked; what the existing deck misses.",
     "sources": [{"platform":"dcinside","source_id":"POST_ID"},
                 {"platform":"5ch","source_id":"THREAD-FLOOR"}],
     "editorial": {"player_question":"...", "decision":"...", "page_gap":"..."}}
  ]}

Each reference must resolve to a fresh, directly opened, eligible full evidence row
in --evidence (records or evidence_records, same run ID), or may itself contain
that full row in the review. The current reviewer approves these specific sources
for that slug. The per-review list may also contain new sources for an *existing*
slug. Prior notes do not establish that a source was opened again. Without reviews
or evidence, the CLI still returns a draft with the reasons for withheld topics.
With the identical supported source set, confirm_prior_text:true may replace
editorial. Changed source sets require current wording. Preserve any other site
references needed in editorial.site_references / editorial.existing_related_pages.

site.json uses candidates keyed by slug. The normal leaf check verifies expected
URL and current checked_at. A current 404 can establish absence. For untested or
blocked leaves the fallback needs both complete directory orderings and the
repository's matching current registry. A known existing hub always blocks.
Site checks, source reopens and active review must fall in [window.end,as_of].
"""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sys
import tempfile
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


MINIMUM = 5
ANONYMOUS = {"ㅇㅇ", "anonymous", "anonymous user", "[deleted]", "[removed]", "名無し",
             "名無しさん", "名無しさん、君に決めた！", "포갤러", "ポケモン名無しさん"}
HOSTS = {"pokemontcgpocket.app", "www.pokemontcgpocket.app"}
BINS = ("0-24h", "24-48h", "48-72h", "unresolved")


def instant(raw):
    if not isinstance(raw, str):
        return None
    try:
        value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return value.astimezone(timezone.utc) if value.tzinfo is not None else None
    except (ValueError, OverflowError):
        return None


def in_period(raw, lo, hi):
    value = instant(raw)
    return value is not None and lo <= value <= hi


def key(row):
    return str(row.get("platform") or "").strip(), str(row.get("source_id") or "").strip()


def http_url(value):
    try:
        parsed = urlsplit(value or "")
        return parsed if parsed.scheme in {"http", "https"} and parsed.hostname and not parsed.username else None
    except (TypeError, ValueError):
        return None


def target(value, slug):
    u = http_url(value)
    return bool(u and u.hostname in HOSTS and u.path.rstrip("/") == "/en/deck/pokemon/" + slug)


def canonical(value):
    u = http_url(value)
    if not u:
        return None
    pairs = [(k, v) for k, v in parse_qsl(u.query, keep_blank_values=True)
             if not k.startswith("utm_") and not (u.hostname == "gall.dcinside.com"
                and "/board/view" in u.path and k == "page")]
    # Hash anchors can identify different public comments in the same root.
    return urlunsplit((u.scheme, u.netloc.lower(), u.path.rstrip("/"), urlencode(sorted(pairs)), u.fragment))


def source_interval(row):
    if row.get("created_utc"):
        value = instant(row["created_utc"])
        return value, value
    bounds = row.get("published_at_bounds_utc")
    return tuple(map(instant, bounds)) if isinstance(bounds, list) and len(bounds) == 2 else (None, None)


def author_key(row):
    name = str(row.get("author") or "").strip()
    uid = str(row.get("author_id") or row.get("author_did") or "").strip()
    scope = str(row.get("author_identity_scope") or "").lower()
    if row.get("global_author_id"):
        return ("cross-platform", str(row["global_author_id"]))
    if "anonymous" in scope and uid == name:
        return None
    def usable(s):
        return s and s.casefold() not in ANONYMOUS and not re.fullmatch(r"포갤러\s*\([\d.]+\)", s)
    code = uid if usable(uid) else name if usable(name) else None
    return (row["platform"], code) if code else None


def source_reason(row, start, end, reviewed):
    lo, hi = source_interval(row)
    if not lo or not hi or not start <= lo <= hi <= end:
        return "published_outside_window_or_unresolved_boundary"
    if row.get("directly_opened") is not True or row.get("eligible") is not True or row.get("duplicate_of"):
        return "not_verified_as_an_independent_original"
    if not in_period(row.get("verified_at"), end, reviewed):
        return "no_current_original_read_before_review"
    if row.get("inspected_at") and not in_period(row["inspected_at"], end, reviewed):
        return "no_current_source_inspection_before_review"
    for item in row.get("image_receipts", []):
        if not isinstance(item, dict) or not in_period(item.get("observed_at"), end, reviewed):
            return "source_image_not_verified_before_review"
    if not all(row.get(k) for k in ("parent_thread_id", "author", "evidence", "verification_method")) or not canonical(row.get("canonical_url")):
        return "incomplete_original_receipt"
    return None


def site_check(site, slug, expected, run_id, end, as_of):
    maps = site.get("candidates", {})
    entry = maps.get(slug, {}) if isinstance(maps, dict) else {}
    def fail(reason):
        return None, reason
    if site.get("run_id") not in (None, run_id) or entry.get("run_id") not in (None, run_id):
        return fail("site_check_from_different_run")
    if entry.get("slug") != slug or not target(expected, slug) or not target(entry.get("target_url"), slug):
        return fail("no_matching_current_slug_check")
    public, registry = site.get("public_hubs"), site.get("registry_slugs")
    code = entry.get("http_status")
    if (entry.get("status") in {"present", "exists"} or code == 200 or
            any(slug in a for a in (public, registry) if isinstance(a, list)) or
            entry.get("registry_missing") is False or entry.get("directory_missing") is False):
        return fail("site_hub_exists_or_conflicting_presence")
    if not in_period(site.get("checked_at"), end, as_of):
        return fail("site_snapshot_not_current")
    leaf_time = entry.get("checked_at")
    if (code in (404, 410) and target(entry.get("final_url"), slug) and in_period(leaf_time, end, as_of)
            and entry.get("registry_missing") is True):
        return {**entry, "status": "missing", "basis": "current_direct_" + str(code),
                "registry_url": site.get("registry_url"), "registry_count": site.get("registry_count")}, None
    if not (code in (None, 403, 404, 429) and site.get("both_orders_and_registry_equal") is True
            and entry.get("directory_missing") is True and entry.get("registry_missing") is True
            and isinstance(public, list) and isinstance(registry, list) and public
            and len(registry) == site.get("registry_count") and set(public) == set(registry) and http_url(site.get("registry_url"))):
        return fail("missing_current_verifiable_site_gap")
    # Old site schemas carry one timestamp covering both the directory and registry
    # snapshot. An explicit registry timestamp, when present, takes precedence.
    registry_time = site.get("registry_checked_at", site.get("checked_at"))
    if not in_period(registry_time, end, as_of):
        return fail("registry_not_verified_this_run")
    pages = site.get("directory_pages") or {}
    groups = defaultdict(lambda: {"slugs": set(), "pages": set(), "urls": []})
    for path, page in pages.items():
        u = urlsplit(path)
        params = dict(parse_qsl(u.query))
        if u.hostname and u.hostname not in HOSTS:
            return fail("directory_pages_from_other_site")
        if u.path != "/en/deck/pokemon" or not isinstance(page, dict):
            continue
        order = params.get("sort", "popular")
        if order not in {"name", "popular"}:
            continue
        n = params.get("page", "1")
        if not n.isdecimal() or int(n) < 1 or page.get("http_status") != 200 or not in_period(page.get("checked_at"), end, as_of):
            return fail("directory_pages_unverified_this_run")
        if not isinstance(page.get("slugs"), list):
            return fail("missing_directory_page_contents")
        groups[order]["pages"].add(int(n))
        groups[order]["urls"].append("https://www.pokemontcgpocket.app" + u.path + ("?" + u.query if u.query else ""))
        groups[order]["slugs"].update(page["slugs"])
    for order in ("popular", "name"):
        snapshot = groups[order]
        nums = snapshot["pages"]
        if not nums or nums != set(range(1, max(nums) + 1)) or snapshot["slugs"] != set(registry):
            return fail("directory_registry_crosscheck_incomplete")
    checks = [{"sort": order, "total_pages": len(g["pages"]), "pages": g["urls"], "missing": True}
              for order, g in groups.items()]
    return {**entry, "basis": "current_complete_directory_and_registry", "status": "missing",
            "registry_url": site["registry_url"], "directory_checks": checks,
            "registry_count": len(registry), "checked_at": site["checked_at"],
            "http_status": code if in_period(leaf_time, end, as_of) else None}, None


def compact_source(row):
    # Keep navigation, authorship, precise times and durable digest receipts. Strip
    # transient image locations, embed HTML and duplicated proof descriptions.
    wanted = ("platform","source_id","kind","author","author_id","author_did","author_identity_scope",
              "channel_id","stable_author_id","parent_thread_id","canonical_url","created_utc",
              "published_at_bounds_utc","native_timestamp","time_evidence","verified_at","inspected_at",
              "verification_method","verification_url","verification_parent_url","verified_ref","source_lines",
              "source_http_status","source_response_sha256","current_text_sha256","original_body_sha256",
              "record_cid","source_scope","window_slice","evidence","directly_opened","eligible")
    compact = {k:row[k] for k in wanted if k in row}
    additional = row.get("additional_verification")
    if additional:
        compact["additional_verification"] = {k:additional[k] for k in ("url","ref","checked_at") if k in additional}
    proof = []
    for name, items in (("image",row.get("image_receipts",[])),("original",row.get("source_receipts",[])),
                        ("feed",[row["feed_receipt"]] if row.get("feed_receipt") else [])):
        for n,item in enumerate(items,1):
            hashed = item.get("sha256") or item.get("response_sha256")
            if hashed:
                proof.append({"kind":item.get("name") or f"{name}_{n}", "sha256":hashed,
                              "observed_at":item.get("observed_at")})
    if proof:
        compact["proof_digests"] = proof
    return compact

def reference(row):
    fields = ("platform","source_id","canonical_url","author","created_utc","published_at_bounds_utc",
              "parent_thread_id","role","evidence","counts_for_topic_gate")
    return {k:row[k] for k in fields if k in row}

def requalify(prior, site, evidence, reviews, run_id, window, as_of):
    start, end, seen = map(instant, (window.get("start"), window.get("end"), as_of))
    if not run_id or not start or not end or not seen or end - start != timedelta(hours=72) or seen < end:
        raise ValueError("Supply a run ID, a 72-hour aware window and an as-of at or after its end.")
    if seen > datetime.now(timezone.utc):
        raise ValueError("as-of is later than the actual clock.")
    if evidence and evidence.get("run_id") != run_id:
        raise ValueError("Evidence run_id differs from current run.")
    if evidence.get("window") and any(instant(evidence["window"].get(k)) != v for k, v in (("start",start),("end",end))):
        raise ValueError("Current evidence window differs from current run.")
    if reviews and reviews.get("run_id") != run_id:
        raise ValueError("Review run_id differs from current run.")
    def unique_index(entries):
        out, conflicts = {}, set()
        for entry in entries:
            k = key(entry)
            if not all(k):
                continue
            if k in out and entry != out[k]:
                conflicts.add(k)
            else:
                out[k] = entry
        return out, conflicts
    originals, conflicts = unique_index(evidence.get("records", evidence.get("evidence_records", [])))
    old_rows, _ = unique_index(prior.get("evidence_records", []))
    approved = defaultdict(list)
    for r in reviews.get("reviews", []):
        approved[r.get("slug")].append(r)
    groups = defaultdict(list)
    for card in prior.get("candidates", []):
        groups[card.get("slug")].append(card)
    drafts, rejected, output_rows = [], [], {}
    for slug, cards in groups.items():
        notes, dropped = [], []
        skip = {"slug": slug, "reasons": notes, "removed_sources": dropped}
        if not isinstance(slug, str) or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug) or len(cards) != 1:
            notes.append("invalid_or_duplicate_prior_slug")
            rejected.append(skip)
            continue
        old = cards[0]
        prior_sources = {key(r): r for r in old.get("sources", []) if all(key(r))}
        for ident, ref in prior_sources.items():
            record = {**old_rows.get(ident, {}), **ref}
            lo, hi = source_interval(record)
            if not lo or not hi or not start <= lo <= hi <= end:
                dropped.append({"platform": ident[0], "source_id": ident[1], "reason": "prior_source_outside_window_or_unresolved"})
        rr = approved.get(slug, [])
        rev = rr[0] if len(rr) == 1 else {}
        reviewed = instant(rev.get("reviewed_at"))
        current_review = bool(reviewed and end <= reviewed <= seen and rev.get("reviewer") and rev.get("reason") and rev.get("sources"))
        if not current_review:
            notes.append("missing_current_active_editorial_review" if len(rr)<2 else "conflicting_reviews_for_slug")
        gap, reason = site_check(site, slug, old.get("target_url"), run_id, end, seen)
        if reason:
            notes.append(reason)
        if gap and reviewed and (instant(gap["checked_at"]) > reviewed or
                                 (gap["basis"] == "current_complete_directory_and_registry"
                                  and instant(site.get("registry_checked_at", site["checked_at"])) > reviewed)):
            notes.append("review_predates_site_evidence")
        accepted, urls, linked = {}, {}, set()
        if current_review:
            for ref in rev["sources"]:
                ident = key(ref)
                linked.add(ident)
                reason = None
                # A complete inline receipt is an alternative to the current evidence file.
                src = originals.get(ident)
                if not src and ref.get("verified_at"):
                    src = ref
                if not all(ident) or not src or ident in conflicts:
                    reason = "missing_or_conflicting_current_source"
                if src and reason is None:
                    reason = source_reason(src, start, end, reviewed)
                    if not reason and (ident in accepted or canonical(src["canonical_url"]) in urls):
                        reason = "duplicate_id_or_permalink"
                if reason:
                    dropped.append({"platform":ident[0],"source_id":ident[1],"reason":reason})
                    continue
                old_ref = prior_sources.get(ident, {})
                # Preserve all fresh receipt fields. Only transfer a prior source role
                # when its original stable ID and canonical permalink are unchanged.
                merged = dict(src)
                if ref.get("role"):
                    merged["role"] = ref["role"]
                elif canonical(old_ref.get("canonical_url")) == canonical(src["canonical_url"]) and old_ref.get("role"):
                    merged.setdefault("role", old_ref["role"])
                context_only = ref.get("counts_for_topic_gate") is False or merged.get("source_scope") == "prospective_only"
                merged["counts_for_topic_gate"] = not context_only
                accepted[ident] = merged
                urls[canonical(src["canonical_url"])] = ident
        for ident in set(prior_sources)-linked:
            if not any((d["platform"],d["source_id"])==ident for d in dropped):
                dropped.append({"platform":ident[0],"source_id":ident[1],"reason":"prior_source_not_confirmed_for_this_slug"})
        primary = [r for r in accepted.values() if r["counts_for_topic_gate"]]
        roots = {(r["platform"], r["parent_thread_id"]) for r in primary}
        actors = {a for r in primary if (a := author_key(r))}
        if len(actors) < 2: notes.append("fewer_than_two_distinguishable_authors")
        if len(roots) < 2: notes.append("fewer_than_two_independent_roots")
        skip.update(distinct_parents=len(roots), verified_author_accounts=len(actors), supported_sources=len(accepted))
        copy = rev.get("editorial") or {}
        fields = ("player_question","decision","page_gap")
        if current_review and not all(isinstance(copy.get(k), str) and copy[k].strip() for k in fields):
            if rev.get("confirm_prior_text") is True and set(accepted)==set(prior_sources) and all(old.get(k) for k in fields):
                copy = {k: old[k] for k in (*fields, "title", "site_references", "existing_related_pages") if k in old}
            else:
                notes.append("current_editorial_wording_required")
        if notes:
            rejected.append(skip)
            continue
        bins = Counter()
        for row in accepted.values():
            lo, hi = source_interval(row)
            def age(t):
                h = (end-t).total_seconds()/3600
                return BINS[0] if h<24 else BINS[1] if h<48 else BINS[2]
            label = age(lo) if age(lo)==age(hi) else "unresolved"
            if row["counts_for_topic_gate"]:
                bins[label] += 1
            row["window_slice"] = label
            ident = key(row)
            if ident not in output_rows:
                output_rows[ident] = compact_source(row)
        card = {k:old[k] for k in ("slug","zh","species","ja","form") if k in old}
        card.update({k:v for k,v in copy.items() if k in (*fields,"title","form","limits","site_references","existing_related_pages","search_expressions_inferred")})
        card.update(priority=len(drafts)+1, intent=card["player_question"], title=card.get("title") or card["player_question"],target_url=gap["target_url"],
                    gap_check=gap,strict_eligible_count=len(primary),evidence_original_count=len(accepted),distinct_parents=len(roots),verified_author_accounts=len(actors),
                    author_count_scope="Platform-scoped distinguishable IDs or public names; generic anonymous labels excluded.",
                    sources=[reference(r) for r in accepted.values()],window_slices={k:bins[k] for k in BINS},removed_sources=dropped,
                    editorial_review={k:rev[k] for k in ("reviewer","reviewed_at","reason")})
        drafts.append(card)
    return {"schema_version":1,"artifact_type":"previous_topics_requalification_draft","draft_only":True,"discovers_new_topics":False,
            "run_id":run_id,"window":window,"as_of":as_of,"generated_at":as_of,"previous_topics_run_id":prior.get("run_id"),
            "candidates":drafts,"evidence_records":list(output_rows.values()),"withheld_topics":rejected,
            "unmatched_review_slugs":sorted(str(k) for k in approved.keys()-groups.keys()),"minimum":MINIMUM,
            "candidate_count":len(drafts),"candidate_goal_met":len(drafts)>=MINIMUM,"candidate_shortfall":max(0,MINIMUM-len(drafts))}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("prior","site","report","evidence","reviews","out"):
        ap.add_argument("--"+name,type=Path,required=name in {"prior","site"})
    for name in ("run-id","start","end","as-of"):
        ap.add_argument("--"+name)
    a = ap.parse_args(argv)
    def load(path):
        return json.loads(path.read_text(encoding="utf-8")) if path else {}
    try:
        report = load(a.report)
        if a.report and any((a.run_id,a.start,a.end)):
            raise ValueError("Use --report or the explicit run ID and window, not both.")
        run = report.get("run_id") if a.report else a.run_id
        window = report.get("window",{}) if a.report else {"start":a.start,"end":a.end,"hours":72}
        result = requalify(load(a.prior),load(a.site),load(a.evidence),load(a.reviews),run,window,
                           a.as_of or datetime.now(timezone.utc).isoformat())
        payload = json.dumps(result,ensure_ascii=False,indent=2)+"\n"
        if a.out:
            inputs = {p.resolve() for p in (a.prior,a.site,a.evidence,a.reviews,a.report) if p}
            if a.out.resolve() in inputs:
                raise ValueError("The draft output would overwrite an input.")
            a.out.parent.mkdir(parents=True,exist_ok=True)
            with tempfile.NamedTemporaryFile("w",encoding="utf-8",dir=a.out.parent,delete=False) as f:
                f.write(payload)
                name = f.name
            Path(name).replace(a.out)
        else:
            sys.stdout.write(payload)
    except (ValueError,TypeError,KeyError,OSError) as e:
        ap.exit(2, f"Cannot create topic draft: {e}\n")


if __name__ == "__main__":
    main()
