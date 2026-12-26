"""Positioned bilingual alignment and conservative scientific editing checks."""
import argparse, difflib, re, sys
import roundtrip
from collections import Counter, defaultdict
from pathlib import Path
from folio import Audit, key, load, norm, numbers, records, run, save, sha, write_csv

# Protect mathematical spans before comparing textual facts. Preserve spelling inside math.
MATH=r"(?s)(?<!\\)\$\$.*?\$\$|(?<!\\)\$(?:\\.|[^$\n])+\$|\\\(.*?\\\)|\\\[.*?\\\]"
CITE=(r"[\[［][\d,\-–;，、\s]+[\]］]|"
      r"\\(?:cite[a-zA-Z]*|[a-zA-Z]*cite|eqref|ref|cref|Cref|autoref|pageref)\*?"
      r"(?:\s*\[[^]\n]*\]){0,2}\s*\{[^}\n]*\}|"
      r"[（(][^()（）]{0,90}?(?:19|20)\d\d[a-z]?[）)]")
NUM=r"[+−-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?"
UNIT=(r"(?:mmol|nmol|pmol|mol|μmol|mm|km|cm|nm|μm|pm|mL|ml|μL|μl|nL|mg|μg|ng|pg|kg|g|"
      r"kHz|GHz|MHz|Hz|mV|μV|V|mA|μA|mW|kW|W|MPa|GPa|Pa|kPa|J|kJ|mM|μM|nM|°C|K|"
      r"min|ms|μs|ns|s|h|%|‰|dB|MB|GB|m|L|A)")
POWER=r"(?:\^?\{?[+-]?[123]\}?|[⁻⁺]?[¹²³])"
PRODUCT=rf"{UNIT}(?:{POWER})?(?:(?:\s*[/·⋅]\s*{UNIT}(?:{POWER})?|\s+{UNIT}{POWER}))*"
UNITS=rf"(?<![A-Za-z0-9.])({NUM})\s*({PRODUCT})(?![a-zA-Z0-9])"
SIGNS=r"<=|>=|<|>|±|≈|≠|="
SYMBOLS=str.maketrans({"℃":"°C","µ":"μ","−":"-","≤":"<=","≥":">=","＜":"<","＞":">","＝":"=","％":"%","⋅":"·"})
PUNCT=str.maketrans("（），；［］","(),;[]")
EXPONENT=str.maketrans("⁻⁺¹²³","-+123")
RISK={"negation":r"\b(?:not|no|never|failed to|without|neither|cannot|didn't|unable)\b|无显著|未|并非|不能|没有|不(?:能|会|是|支持|足|显著|存在|包括|适用|代表)|禁止",
      "hedge":r"\b(?:may|might|could|possibly|probably|likely|suggest\w*|potentially|can|appears?|tends? to)\b|可能|或许|提示|有望|倾向|可以|推测|似乎",
      "certainty":r"\b(?:must|always|certainly|definitely|definitively|undoubtedly|clearly|conclusively|unequivocally|inevitably)\b|必然|肯定|毫无疑问|无疑|一定会|显然",
      "restriction":r"\b(?:only|at most|at least|except|unless|limited to|under|provided that)\b|仅|只在|至多|至少|除非|条件下|限于",
      "association":r"\b(?:correlat\w*|associat\w*|relationship)\b|相关|关联",
      "causality":r"\b(?:caus(?:e|es|ed|al)|leads? to|results? in|proves?|demonstrates?|guarantees?)\b|导致|引起|造成|证明|保证|必然",
      "contrast":r"\b(?:although|however|despite|whereas|nevertheless|but)\b|尽管|但是|然而|虽然|相比之下|但|(?<!因)而(?=方法|组|方案|样本|处理|条件|模型|[A-Za-z])",
      "direction_up":r"\b(?:increas\w*|higher|rise|rose|improve\w*|larger)\b|增加|升高|提高|更高|上升|改善",
      "direction_down":r"\b(?:decreas\w*|lower|reduc\w*|smaller|declin\w*)\b|降低|下降|减少|更低|缩小"}
LABELS={"figure":r"(?:fig(?:ure)?s?\.?|图)\s*([A-Z]?\d+[a-z]?)",
        "table":r"(?:tables?|表)\s*([A-Z]?\d+[a-z]?)",
        "equation":r"(?:eq(?:uation)?\.?|式)\s*[\(（]?(\d+)"}

def section_bounds(t):
    """Candidate sentence spans. Preserve source whitespace for exact edits."""
    hidden=list(re.finditer(MATH+"|"+CITE,t))
    cuts=[0]
    ix=0
    for m in re.finditer(r"[。！？!?](?:[”’」])?|[.](?=\s+[A-Z0-9])",t):
        while ix<len(hidden) and hidden[ix].end()<=m.start():
            ix+=1
        if ix<len(hidden) and hidden[ix].start()<=m.start()<hidden[ix].end():
            continue
        if re.search(r"(?:\b(?:[A-Z]|Dr|Prof|Mr|Ms|al|Figs?|Eqs?|Tab|Sec|Refs?|vs)|e\.g|i\.e)\.$",t[max(0,m.end()-14):m.end()]):
            continue
        if re.fullmatch(r"\s*(?:Fig(?:ure)?\.?|Table|图|表)\s*[A-Z]?\d+[a-z]?\.",t[cuts[-1]:m.end()],re.I):
            continue
        cuts.append(m.end())
    if cuts[-1]<len(t):
        cuts.append(len(t))
    return [(i,j) for i,j in zip(cuts,cuts[1:]) if t[i:j].strip()]

def units(src,scope,sentence):
    out=[]
    for sid in scope:
        if sid not in src:
            raise ValueError("unknown scope id "+sid)
        t=src[sid]["text"]
        spans=section_bounds(t) if sentence else [(0,len(t))]
        for ix,(start,end) in enumerate(spans,1):
            out.append({"id":sid+(f".{ix}" if sentence else ""),"source":sid,"start":start,"before":t[start:end]})
    return out

def protected(t):
    math=re.findall(MATH,t)
    plain=re.sub(MATH," ",t)
    cites=re.findall(CITE,plain)
    plain=re.sub(CITE," ",plain).translate(SYMBOLS)
    plain=re.sub(r"(?<=\d)\s+(?=%)","",plain)
    def compact(v):
        return re.sub(r"\s+","",v)
    def canonunit(s):
        return re.sub(r"\s+","·",re.sub(r"\s*([/·])\s*",r"\1",s.translate(EXPONENT))).replace("^","").replace("{","").replace("}","")
    pairs=re.findall(rf"({SIGNS})\s*({NUM})",plain)
    return {"math":math,"citations":[compact(x.translate(PUNCT)) for x in cites],
            "numbers":numbers(plain),"units":[v+canonunit(u) for v,u in re.findall(UNITS,plain)],
            "inequality":re.findall(SIGNS,plain),"comparisons":[op+n for op,n in pairs],
            **{k:re.findall(rx,plain,re.I) for k,rx in LABELS.items()}}

def prose(t):
    # Leave offsets intact. Glossary terms in equations and citation keys are not prose.
    return re.sub(MATH+"|"+CITE,lambda m:" "*len(m[0]),t)

def lexicon(tokens):
    """Longest at a position wins. Each translation occurrence is counted once."""
    def pattern(term):
        word=re.escape(term).replace(r"\ ",r"\s+")
        if re.match("[A-Za-z0-9]",term):
            word=r"(?<![A-Za-z0-9])"+word
        if re.search("[A-Za-z0-9]$",term):
            word=word+r"(?![A-Za-z0-9])"
        return word if term.isupper() else "(?i:"+word+")"
    words=sorted(dict.fromkeys(tokens),key=lambda t:-len(t))
    if not words:
        return lambda t:{}
    rx=re.compile("|".join("("+pattern(w)+")" for w in words))
    def find(t):
        matches=defaultdict(list)
        for m in rx.finditer(t):
            matches[words[m.lastindex-1]].append(list(m.span()))
        return matches
    return find

BREAKS=re.compile(r"[,，;；。！？!?]|(?<!\d)\.(?=\s+[A-Z])|(?<=\d)\.(?!\d)|\b(?:whereas|but|while)\b|但(?:是)?|而",re.I)
def assignment(text,span):
    start,end=0,len(text)
    plain=prose(text)
    for match in BREAKS.finditer(plain):
        if match.end()<=span[0]:
            start=match.end()
        elif match.start()>=span[1]:
            end=match.start()
            break
    part=text[start:end]
    facts={k:sorted(v) for k,v in protected(part).items() if v}
    for name,rx in RISK.items():
        if name!="contrast" and re.search(rx,prose(part),re.I):
            facts[name]=True
    return {"span":[start,end],"facts":facts}

# Compare the scope of thresholds and explicitly parallel lists. Ambiguous
# correspondence remains a review item, never an automatic correction.
BOUND_SIGNS={
    ">=":r"\b(?:at least|no (?:less|fewer) than|not (?:less|fewer) than)\b|不少于|不低于|至少(?:为)?|不小于|>=",
    "<=":r"\b(?:at most|no (?:more|greater) than|not (?:more|greater) than|up to)\b|不超过|至多(?:为)?|不高于|不大于|<=",
    ">":r"\b(?:more than|greater than|above|over)\b|超过|大于|多于|高于|>",
    "<":r"\b(?:less than|fewer than|below|under)\b|小于|少于|低于|<"
}
BOUND_RE=re.compile("(?:"+"|".join("("+p+")" for p in BOUND_SIGNS.values())+rf")\s*({NUM})",re.I)
PARALLEL_MARK=re.compile(r"\brespectively\b|分别|依次",re.I)

def bound_pairs(text):
    pairs=[]
    for found in BOUND_RE.finditer(text.translate(SYMBOLS)):
        groups=found.groups()
        sign=next(sig for sig,piece in zip(BOUND_SIGNS,groups) if piece)
        pairs.append(sign+groups[-1])
    return sorted(pairs)

def bound_neutral(text):
    # Remove a bound phrase only when tied to a number. "No evidence" and
    # "not supported" must continue to trigger the ordinary negation checks.
    return BOUND_RE.sub(lambda m:" "+m.groups()[-1],text.translate(SYMBOLS))

def ordered_values(text,anchors):
    # Use the shared source names as keys even when the target words differ.
    # Skip rows with other numerals, repeated terms or unlabeled list items.
    if len(anchors)<2:
        return None
    ordered=sorted(anchors.items(),key=lambda entry:entry[1][0])
    masked=list(text)
    for _,(lo,hi) in ordered:
        masked[lo:hi]=" "*(hi-lo)
    plain=re.sub(r"(?<=\d)\s+(?=%)","", "".join(masked).translate(SYMBOLS))
    values=numbers(plain)
    if len(values)!=len(ordered):
        return None
    return {term:value for (term,_),value in zip(ordered,values)}

def scope_checks(a,unit,before,after,terms,left,right,expected):
    lhs=bound_pairs(before)
    rhs=bound_pairs(after)
    if lhs!=rhs:
        a.issue(unit,"review_bound_direction",{"before":lhs,"after":rhs},"review")
    markers=[bool(PARALLEL_MARK.search(text)) for text in (before,after)]
    if not any(markers):
        return
    anchors={s:spans[0] for s,spans in left.items() if
             len(spans)==1 and expected[terms[s]]==1 and len(right.get(terms[s],[]))==1}
    if len(anchors)!=len(left) or len(anchors)<2:
        return
    translated={s:right[terms[s]][0] for s in anchors}
    own,their=ordered_values(before,anchors),ordered_values(after,translated)
    if own and their and (own!=their or markers[0]!=markers[1]):
        a.issue(unit,"review_parallel_binding",{"before":own,"after":their,
            "explicit_pairing":markers},"review")

def checkpair(a,unit,before,after,terms,counts,matches):
    old,new=protected(before),protected(after)
    bp,ap=prose(before),prose(after)
    bound_source=bound_pairs(bp)
    equivalent=bool(bound_source) and bound_source==bound_pairs(ap)
    for field in old:
        if equivalent and field in ("inequality","comparisons"):
            if Counter(protected(bound_neutral(bp))[field])==Counter(protected(bound_neutral(ap))[field]):
                if Counter(old[field])!=Counter(new[field]):
                    a.issue(unit,"review_bound_notation",{"field":field,"bounds":bound_source},"review")
                continue
        if Counter(old[field]) != Counter(new[field]):
            a.issue(unit,"changed_"+field,{"from":old[field],"to":new[field]})
    for name,pattern in RISK.items():
        b,aft=(bound_neutral(bp),bound_neutral(ap)) if equivalent and name in ("negation","restriction") else (bp,ap)
        n1,n2 = len(re.findall(pattern,b,re.I)),len(re.findall(pattern,aft,re.I))
        if n1!=n2:
            a.issue(unit,"review_"+name,[n1,n2],"review")
    left,right=matches[0](bp),matches[1](ap)
    expected=Counter()
    for s,locations in left.items():
        expected[terms[s]]+=len(locations)
    scope_checks(a,unit,bp,ap,terms,left,right,expected)
    for t,n in expected.items():
        found=len(right.get(t,[]))
        if found<n:
            a.issue(unit,"term_drift",{"sources":[s for s in left if terms[s]==t],"required":t,"expected":n,"found":found})
    evidence=[]
    for s,locs in left.items():
        t=terms[s]
        rlocs=right.get(t,[])
        n=len(locs)
        counts[s][0]+=n
        confirmed=max(0,min(n,len(rlocs)-(expected[t]-n)))
        counts[s][1]+=confirmed
        item={"term":s,"preferred":t,"source_spans":locs,"candidate_target_spans":rlocs,
              "matched_lower_bound":confirmed,"demand_for_target":expected[t]}
        if len(left)>1 and n==expected[t]==len(rlocs)==1:
            lhs,rhs=assignment(before,locs[0]),assignment(after,rlocs[0])
            if lhs["facts"]!=rhs["facts"]:
                a.issue(unit,"review_claim_assignment",{"term":s,"before":lhs,"after":rhs},"review")
        evidence.append(item)
    if any(m in after for m in ["⟦","[TODO]","{{TERM","待翻译","[MISSING]"]):
        a.issue(unit,"unfilled_marker")
    return evidence

DEGREE={"all":r"\b(?:all|every|each)\b|全部|所有|每个",
        "some":r"\b(?:some|several)\b|部分|一些",
        "most":r"\b(?:most|majority)\b|大多数|多数",
        "few":r"\b(?:few|minority)\b|少数",
        "required":r"\b(?:shall|must|required)\b|必须",
        "recommended":r"\b(?:should|recommended)\b|建议|应当"}
RELATION=re.compile(r"\b(inhibit|activate|predict|suppress|block|stimulate|induce|increase|reduce|cause|exceed)(?:s|d|ed)?\b|抑制|激活|刺激|高于|低于|诱导|阻断|导致",re.I)

def claim_scope(a,unit,before,after,term_map):
    """Keep the connection between one named subject and its observations."""
    anchors=[t for t in term_map if len(t["source_spans"])==len(t["candidate_target_spans"])==t["demand_for_target"]==1]
    def read(text,key):
        plain=prose(text)
        extent={}
        # Conjunctions in math, citations and protected terms cannot split a claim.
        named=sorted((t[key][0],t["term"]) for t in anchors)
        cuts=[(0,0)]+[m.span() for m in re.finditer(r"\b(?:and|but|whereas|while)\b|[;；。！？]|并且|而且",plain,re.I)
                         if not any(l<=m.start()<r for (l,r),_ in named)]+[(len(text),len(text))]
        roles=[]
        for (_,l),(r,_) in zip(cuts,cuts[1:]):
            participants=[(span,name) for span,name in named if l<=span[0] and span[1]<=r]
            if len(participants)==1:
                facts={k:sorted(v) for k,v in protected(text[l:r]).items() if v}
                for name,rx in {**RISK,**DEGREE}.items():
                    count=len(re.findall(rx,plain[l:r],re.I))
                    if count:
                        facts[name]=count
                extent[participants[0][1]]={"span":[l,r],"facts":facts}
            if len(participants)==2:
                ((_,start),subject),((end,_),obj)=participants
                bridge=plain[start:end]
                verbs=list(RELATION.finditer(bridge))
                if len(verbs)!=1 or re.search(r"[,，:：]",bridge):
                    continue
                verb=verbs[0]
                if re.search(r"\bby\s*$",bridge[verb.end():],re.I) or "被" in bridge[:verb.start()]:
                    subject,obj=obj,subject
                roles.append({"agent":subject,"verb":(verb[1] or verb[0]).lower(),"object":obj,"span":[start,end]})
        degrees={k:[list(m.span()) for m in re.finditer(rx,plain,re.I)] for k,rx in DEGREE.items()}
        return {"clauses":extent,"roles":roles,"scope_words":{k:v for k,v in degrees.items() if v}}
    x=read(before,"source_spans")
    y=read(after,"candidate_target_spans")
    for term in sorted(x["clauses"].keys() & y["clauses"].keys()):
        left,right=x["clauses"][term],y["clauses"][term]
        if left["facts"]!=right["facts"] and len(x["clauses"])>1 and len(y["clauses"])>1:
            a.issue(unit,"review_predicate_scope",{"term":term,"from":left,"to":right},"review")
    def triples(z):
        return sorted((r["agent"],r["verb"],r["object"]) for r in z["roles"])
    if triples(x)!=triples(y):
        a.issue(unit,"review_claim_roles",{"from":x["roles"],"to":y["roles"]},"review")
    if {k:len(v) for k,v in x["scope_words"].items()}!={k:len(v) for k,v in y["scope_words"].items()}:
        a.issue(unit,"review_scope_words",{"from":x["scope_words"],"to":y["scope_words"]},"review")
    return {"before":x,"after":y}

def patches(old,new):
    return [{"op":op,"before":[i,j],"after":[p,q],"removed":old[i:j],"inserted":new[p:q]}
            for op,i,j,p,q in difflib.SequenceMatcher(None,old,new,autojunk=False).get_opcodes() if op!="equal"]

def join_polished(source,segments):
    # Blank lines break Markdown tables and start new paragraphs in TeX.
    previous=None
    pieces=[]
    for sid,revision in segments:
        src=source[sid]
        if previous:
            sep="\n\n"
            prev=previous["loc"].get("line")
            line=src["loc"].get("line")
            if (src["file"]==previous["file"] and Path(src["file"]).suffix.casefold() in
                    {".md",".rst",".tex",".ltx",".org",".html",".xml"} and
                    isinstance(prev,int) and isinstance(line,int) and line==prev+1):
                sep="\n"
            pieces.append(sep)
        pieces.append(revision)
        previous=src
    return "".join(pieces)

def structural_tokens(text):
    heading=re.match(r"^\s*(#{1,6})(?=\s)",text)
    return {"tex":re.findall(r"\\(?:label|begin|end|includegraphics|url)(?:\[[^]\n]*\])?\{[^{}\n]*\}",text),
            "links":re.findall(r"\]\(([^)\n]+)\)",text),
            "heading":heading[1] if heading else None,
            "pipes":len(re.findall(r"(?<!\\)\|",text))}

def build(a,translation):
    p=a.p
    scope=p.get("scope",list(a.src))
    if not scope or len(set(scope))!=len(scope):
        a.issue("scope","empty_or_repeated_id")
    if not isinstance(scope,list) or not all(isinstance(x,str) for x in scope):
        raise ValueError("scope must contain source ids")
    valid=[]
    for sid in dict.fromkeys(scope):
        if sid not in a.src:
            a.issue(sid,"unknown_source")
        else:
            valid.append(sid)
    source=units(a.src,valid,p.get("sentences",not translation))
    if len(scope)<len(a.src) and not p.get("scope_reason"):
        a.issue("scope","explain_omissions",len(a.src)-len(scope),"review")
    todo={x["id"]:x for x in source}
    plan={}
    for r in p.get("rows",[]):
        i=r["id"]
        if i in plan or i not in todo:
            a.issue(i,"duplicate_or_extra_row")
        else:
            plan[i]=r
    terms=p.get("terms",{})
    if not terms:
        a.issue("terms","confirm_no_terms",None,"review")
    if any(not k.strip() or not v.strip() for k,v in terms.items()):
        raise ValueError("term entries require two nonempty strings")
    counts=defaultdict(lambda:[0,0])
    matchers=lexicon(terms.keys()),lexicon(terms.values())
    aligned=[]
    targets={}
    body, appendices, changes = [],[],[]
    for unit in source:
        i,sid,before=unit["id"],unit["source"],unit["before"]
        r=plan.get(i,{})
        raw=r.get("after","")
        if not raw.strip():
            a.issue(i,"missing_target",r.get("uncertainty"))
            raw="[待核原文]" if translation else before.strip()
        if r.get("before") is not None and r["before"]!=before:
            a.issue(i,"source_changed")
        kind,reason=r.get("kind",""),r.get("reason","")
        if before.strip()!=raw.strip() and not (reason and (translation or kind)):
            a.issue(i,"missing_rationale")
        if translation and norm(before)==norm(raw) and not r.get("verbatim_reason"):
            a.issue(i,"untranslated_or_literal",None,"review")
        if translation and key(raw) in targets and targets[key(raw)]!=key(before):
            a.issue(i,"same_translation_for_distinct_inputs",None,"review")
        targets[key(raw)]=key(before)
        evidence=a.pins(i,{"id":sid,"quote":before,"start":unit["start"]})[0]
        prefix=before[:len(before)-len(before.lstrip())]
        suffix=before[len(before.rstrip()):]
        after=prefix+raw.strip()+suffix
        term_map=checkpair(a,i,before,after,terms,counts,matchers)
        if not translation:
            original_structure,edited_structure=structural_tokens(before),structural_tokens(after)
            if original_structure!=edited_structure:
                a.issue(i,"review_document_structure",{"before":original_structure,"after":edited_structure},"review")
        original_sentences=section_bounds(before)
        edited_sentences=section_bounds(after)
        if len(original_sentences)!=len(edited_sentences):
            a.issue(i,"review_sentence_count",[len(original_sentences),len(edited_sentences)],"review")
        diff=[] if translation else patches(before,after)
        row=dict(id=i,source=evidence,before=before,after=after,kind=kind,reason=reason,uncertainty=r.get("uncertainty"),diff=diff)
        row.update(term_map=term_map,before_sentences=original_sentences,after_sentences=edited_sentences)
        if r.get("decision_note"):
            row["decision_note"]=r["decision_note"]
        if r.get("reverted"):
            row["reverted"]=r["reverted"]
        if row["uncertainty"]:
            a.issue(i,"author_review",row["uncertainty"],"review")
        row["claim_scope"]=claim_scope(a,i,before,after,term_map)
        aligned.append(row)
        if translation:
            body.append(f"### {i} · {evidence['file']} {evidence['loc']}\n\n{before.strip()}\n\n{after.strip()}\n\n> {reason or r.get('verbatim_reason','')} {row['uncertainty'] or ''}")
        else:
            if body and body[-1][0]==sid:
                body[-1][1]+=after
            else:
                body.append([sid,after])
            changes.append([i,before,after,kind or "unchanged",reason,row["uncertainty"] or ""])
        a.changes.append({"id":i,"kind":kind or ("translation" if translation else "unchanged"),"reason":reason,"diff":diff})
        if "decision_note" in row:
            a.changes[-1]["decision_note"]=row["decision_note"]
        if "reverted" in row:
            a.changes[-1]["reverted"]=row["reverted"]
    if not translation:
        body=[join_polished(a.src,body)]
        seen=set()
        for row in aligned:
            for token in re.findall(r"\b[A-Z][A-Z0-9-]{1,10}\b",row["after"]):
                if token not in seen and token not in p.get("allow_acronyms",[]) and not re.search(r"[(（]"+re.escape(token)+r"[)）]",row["after"]):
                    a.issue(row["id"],"check_first_use",token,"review")
                seen.add(token)
        write_csv(a.out/"changes.csv",["id","original","revision","category","reason","review"],changes)
        save(a.out/"choices.json",roundtrip.choices(a,aligned))
        appendices.extend(["changes.csv","choices.json"])
    else:
        clean=defaultdict(list)
        for row in aligned:
            clean[row["source"]["id"]].append(row["after"])
        # Preserve the order and spacing of the selected units. Preserve adjacent
        # source lines in structured text without inserting blank table rows.
        text=""
        previous=None
        for sid,parts in clean.items():
            src=a.src[sid]
            sep="\n\n"
            if previous and src["file"]==previous["file"]:
                prev=previous["loc"].get("line")
                if isinstance(prev,int) and prev+1==src["loc"].get("line"):
                    sep="\n"
            text+=(sep if text else "")+"".join(parts)
            previous=src
        save(a.out/"translation.md",text+"\n")
        appendices.append("translation.md")
    main="bilingual.md" if translation else "manuscript.md"
    save(a.out/main,"\n\n".join(body)+"\n")
    save(a.out/"alignment.json",aligned)
    write_csv(a.out/"terms.csv",["source","target","expected_hits","matched_hits"],[[s,t,*counts[s]] for s,t in terms.items()])
    data={"required":len(source),"filled":sum(bool(plan.get(u["id"],{}).get("after","").strip()) for u in source),
          "term_counts":dict(counts),"scope_reason":p.get("scope_reason"),"scope":scope}
    data.update(missing_ids=[u["id"] for u in source if not plan.get(u["id"],{}).get("after","").strip()],
                changed_units_count=sum(row["before"]!=row["after"] for row in aligned),
                excluded_sources=sorted(a.src.keys()-set(valid)))
    return a.done(data,[main,"alignment.json","terms.csv"]+appendices)

def main(translation):
    if sys.argv[1:2] and sys.argv[1] in ("next","merge","decide"):
        roundtrip.main(translation)
    elif sys.argv[1:2]==["seed"]:
        cli=argparse.ArgumentParser()
        cli.add_argument("work",type=Path)
        cli.add_argument("output",type=Path)
        cli.add_argument("scope",type=Path,nargs="?")
        cli.add_argument("--sentences",action=argparse.BooleanOptionalAction,default=not translation)
        opts=cli.parse_args(sys.argv[2:])
        work,output=opts.work,opts.output
        if output.exists() and any(r.get("after","").strip() for r in load(output).get("rows",[])):
            cli.error("refusing to overwrite completed edits, choose a new plan path")
        src=records(work)
        scope=load(opts.scope) if opts.scope else list(src)
        if not isinstance(scope,list) or not scope or not all(isinstance(s,str) and s in src for s in scope) or len(set(scope))!=len(scope):
            cli.error("scope must contain known, unique source ids")
        rows=units(src,scope,opts.sentences)
        for i,x in enumerate(rows):
            def context(j):
                if 0<=j<len(rows) and src[rows[j]["source"]]["file"]==src[x["source"]]["file"]:
                    return rows[j]["before"]
                return ""
            x.update(after="",reason="",kind="",previous=context(i-1)[-120:],following=context(i+1)[:120],locks=protected(x["before"]))
        save(output,{"scope":scope,"terms":{},"sentences":opts.sentences,"source_snapshot":sha((work/"sources.jsonl").read_bytes()),"rows":rows})
    else:
        run(lambda a:build(a,translation))
