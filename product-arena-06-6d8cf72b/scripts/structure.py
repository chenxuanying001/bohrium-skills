"""Lookup paths from the original JSON tree. Never propagate a sibling section."""
import re, json
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from folio import norm, key, write_csv


def structured(src,manual):
    nodes=defaultdict(dict)
    for sid,r in src.items():
        if "pointer" in r["loc"]:
            container,_,field=r["loc"]["pointer"].rpartition("/")
            nodes[r["file"],container][field.lower()]=(sid,r["text"])
    index={}
    for sid,r in src.items():
        pointer=r["loc"].get("pointer")
        if not pointer:
            continue
        record={"file":r["file"],"path":[],"headings":[]}
        index[sid]=record
        parent=""
        for part in pointer.split("/")[1:]:
            obj=nodes.get((r["file"],parent),{})
            for k,names in [("source_id",("paper_id","source_id","article_id","document_id")),
                            ("paragraph_id",("paragraph_id","para_id","jats_id"))]:
                match=next((obj[n] for n in names if n in obj),None)
                if match:
                    record[k]=norm(match[1])
            is_section=re.search(r"/(?:section|subsection|chapter|parts?|sections|subsections|chapters)(?:/[^/]+)?$",parent,re.I)
            keys=["section_title","heading","section"]+(["title","name"] if is_section else [])
            title=next((obj[k] for k in keys if k in obj),None)
            if title:
                ident,value=title
                override=manual.get(ident,{})
                if override is not False:
                    record["path"].append(override.get("title",norm(value)))
                    record["headings"].append(ident)
            parent+="/"+part
    return index


def number(value):
    try:
        value_dec=Decimal(str(value).replace("−","-"))
        if value_dec.is_finite():
            return value_dec
    except InvalidOperation:
        pass
    return str(value)


def describe(card):
    parts=[card["id"],card.get("status","anchored" if card["anchors"] else "unverified"),card.get("source_id"),
           card["text"],card.get("conditions"),card.get("reason")]
    if card.get("value") is not None:
        parts.append(" ".join(str(card[k]) for k in ("metric","value","unit") if k in card))
    parts.append(", ".join(a["id"] for a in card["anchors"]))
    return " · ".join(str(x) for x in parts if x)


def evidence(folder,cards):
    data=[]
    for card in cards:
        for r in card["anchors"]:
            data.append([card["paper"],card["id"],card["field"],r.get("source_id",""),r.get("paragraph_id",""),
                         " › ".join(r["path"]),r["file"],r["id"],json.dumps(r["loc"],ensure_ascii=False),
                         r["start"],r["end"],r["quote"]])
    write_csv(folder/"evidence.csv",["paper","card","field","source_id","paragraph_id","section",
              "file","selector","location","start","end","quote"],data)


def lookup(data,term,source=None,field=None,related=False):
    """Search content and exact locator IDs. Related evidence stays within the paper."""
    wanted={key(term)}
    groups=[set(map(key,[tag]+words)) for tag,words in data["aliases"].items()]
    matches=[g for g in groups if g & wanted]
    if len(matches)==1:
        wanted.update(matches[0])
    def contains(t,s):
        if not t:
            return False
        if t.isascii() and re.fullmatch(r"[\w.-]+",t):
            return re.search(r"(?<![a-z0-9_])"+re.escape(t)+r"(?![a-z0-9_])",key(s))
        return t in key(s)
    def matched(card):
        if field and card["field"]!=field:
            return False
        fields=[card.get(k,"") for k in ("id","text","paper","field","metric","conditions","unit","reason","status")]
        fields+=card.get("tags",[])+card.get("path",[])
        for r in card["anchors"]:
            if term in (r["id"],r.get("source_id"),r.get("paragraph_id")):
                return True
            fields.extend([r["quote"],*r.get("path",[])])
        return any(contains(t,x) for x in fields for t in wanted)
    cards=[x for x in data["cards"] if source is None or source==x.get("source_id",x["paper"])]
    def group(c):
        return c["paper"],c.get("source_id")
    direct=[x for x in cards if matched(x)]
    for x in direct:
        yield x
    if related:
        related_ids={(group(x),str(y)) for x in direct for y in x.get("links",[])}
        for c in cards:
            if c not in direct and (group(c),c["id"]) in related_ids:
                yield c
