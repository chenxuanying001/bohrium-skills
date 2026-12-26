"""Compare visible math, measurements and table cells across two reachable TeX source trees."""
from collections import Counter, defaultdict
from difflib import SequenceMatcher
from itertools import zip_longest
import re,json,hashlib
from pathlib import Path

MATH=re.compile(r"\\begin\s*\{(equation\*?|align\*?|gather\*?|multline\*?|displaymath|math|eqnarray\*?)\}.*?\\end\s*\{\1\}|\\\[.*?\\\]|\\\(.*?\\\)|(?<!\\)\$\$.*?(?<!\\)\$\$|(?<!\\)\$(?!\$).*?(?<!\\)\$",re.S)
TABLE=re.compile(r"\\begin\s*\{(tabular\*?|tabularx|longtable)\}(.*?)\\end\s*\{\1\}",re.S)
LABEL=re.compile(r"\\label\s*\{([^{}]+)\}")
def normalize(text):
    # Remove typesetting glue. Keep operator order, braces, signs and units.
    return re.sub(r"\s+","",re.sub(r"\\(?:[,;:!]|(?:left|right|quad|qquad|displaystyle)\b)","",text))

def skipspace(text,i):
    while i<len(text) and text[i].isspace():
        i+=1
    return i


def group_end(text,i):
    """Return exclusive end of one balanced argument or None. Escapes are atomic."""
    if i>=len(text) or text[i] not in "[{":
        return None
    stack=["}" if text[i]=="{" else "]"]
    i+=1
    while i<len(text):
        if text[i]=="\\":
            i+=2
            continue
        if text[i]==stack[-1]:
            stack.pop()
            if not stack:
                return i+1
        elif text[i]=="{":
            stack.append("}")
        elif text[i]=="[" and stack[-1]=="]":
            stack.append("]")
        i+=1
    return None


def args_end(text,i,spec):
    # [ is optional, { is mandatory. Do not consume the first braced data cell.
    for char in spec:
        pos=skipspace(text,i)
        if char=="[" and not text.startswith("[",pos):
            continue
        if not text.startswith(char,pos):
            return None
        i=group_end(text,pos)
        if i is None:
            return None
    return i


def strip_options(text,env="tabular"):
    spec="{[{" if env in ("tabular*","tabularx") else "[{"
    return text[args_end(text,0,spec) or 0:]


RULE=re.compile(r"\\(?:hline|toprule|midrule|bottomrule|endhead|endfirsthead|endfoot|endlastfoot|addlinespace)\b(?:\s*\[[^\]]*\])?|\\(?:cline|cmidrule)\s*(?:\([^)]*\))?\s*\{[^{}]*\}")
BREAK=re.compile(r"\\\\\*?|\\(?:tabularnewline|cr)\b")
def table_rows(raw):
    """Split only at top-level delimiters. Preserve each cell's own source offset."""
    row=[]
    start=i=0
    def cell(end):
        part=raw[start:end]
        part=RULE.sub(lambda m:" "*len(m[0]),part)
        return start+len(part)-len(part.lstrip()),part.strip()
    while i<len(raw):
        if raw[i]=="{":
            i=group_end(raw,i) or i+1
            continue
        if raw[i] in "$\\":
            math=MATH.match(raw,i)
            if math:
                i=math.end()
                continue
        if raw[i]=="&":
            row.append(cell(i))
            start=i=i+1
            continue
        if raw[i]=="\\":
            end=BREAK.match(raw,i)
            if end:
                row.append(cell(i))
                if len(row)>1 or row[0][1]:
                    yield row
                row=[]
                start=i=args_end(raw,end.end(),"[") or end.end()
                continue
            i+=2
            continue
        i+=1
    row.append(cell(len(raw)))
    if len(row)>1 or row[0][1]:
        yield row


# Restrict bare quantities to recognizable written units. Layout lengths such
# as 0.4\linewidth are intentionally not a scientific observation.
NUM=r"(?<![A-Za-z0-9_.])[+\-−]?(?:\d+(?:\.\d+)?|\.\d+)(?:\(\d+\))?(?:[Ee][+\-−]?\d+)?"
GAP=r"(?:\s|~|\\[,;:! ])*"
ATOM=r"(?:[fpnumμµckMGT]?(?:mol|Hz|Pa|bar|min|rad|eV|Ohm|Ω|J|W|V|A|L|l|s|m|g|K|N|F|T)|°[CF]|℃|℉|dB|rpm|mmHg|h|ppm|ppb|kcal|cal|\\%|‰)"
UNIT=ATOM+r"(?:[²³]|\^(?:\{[-+]?\d+\}|[-+]?\d+))?(?:[/·]"+ATOM+r"(?:[²³]|\^(?:\{[-+]?\d+\}|[-+]?\d+))?)*(?![A-Za-z])"
QTY=re.compile(NUM+GAP+UNIT)
CMD=re.compile(r"\\(SIrange|SIlist|SI|qtyrange|qtylist|qty|complexqty|unit|si|numrange|numlist|num|ang|complexnum)\b")
LAYOUT=re.compile(r"\\(?:[hv]space\*?|[hv]skip|rule|setlength|addtolength|includegraphics\*?|geometry|documentclass|usepackage|raisebox|parbox|resizebox|makebox|framebox|label|ref|cite|input|include)\b")
def blank(chars,start,end):
    for i in range(start,end):
        if chars[i]!="\n":
            chars[i]="\x00"


def measurements(text):
    masked=list(text)
    begin=re.search(r"\\begin\s*\{document\}",text)
    end=re.search(r"\\end\s*\{document\}",text)
    if begin:
        blank(masked,0,begin.end())
    if end:
        blank(masked,end.start(),len(text))
    dim_counts={"setlength":2,"addtolength":2,"resizebox":2,"rule":2,"makebox":0,"framebox":0}
    for m in LAYOUT.finditer(text):
        name=m[0].lstrip("\\").rstrip("*")
        needed=dim_counts.get(name,1)
        off=m.end()
        if text.startswith("*",off):
            off+=1
        for _ in range(4):
            stop=group_end(text,skipspace(text,off))
            if stop is None:
                break
            if text[stop-1]=="}":
                if needed==0:
                    break
                needed-=1
            off=stop
            if needed==0 and text[off-1]=="}":
                break
        if name in ("vskip","hskip"):
            dimension=QTY.match(text,skipspace(text,off))
            if dimension:
                off=dimension.end()
        blank(masked,m.start(),off)
    for m in re.finditer(r"\\\\\*?\s*\[[^\]]+\]",text):
        blank(masked,m.start(),m.end())
    for m in CMD.finditer(text):
        if masked[m.start()]=="\x00":
            continue
        name=m[1]
        spec={"SI":"[{[{","SIrange":"[{[{[{","qtyrange":"[{{{","numrange":"[{{",
              "qty":"[{{","SIlist":"[{{","qtylist":"[{{","complexqty":"[{{"}.get(name,"[{")
        stop=args_end(text,m.end(),spec)
        if stop is not None and "\x00" not in text[m.start():stop]:
            yield name,m.start(),text[m.start():stop]
            blank(masked,m.start(),stop)
    for m in QTY.finditer("".join(masked)):
        yield "prose",m.start(),m[0]


def scan(file,text):
    """The caller supplies comment- and verbatim-masked source via texcheck.syntax."""
    seen=Counter()
    result={}
    def add(kind,key,offset,value):
        value=" ".join(value.split())
        seen[(kind,key)]+=1
        tag=(file,kind,key,seen[(kind,key)])
        result[tag]={"file":file,"line":1+text.count("\n",0,offset),"value":value}
    prose=list(text)
    for num,m in enumerate(TABLE.finditer(text),1):
        blank(prose,m.start(),m.end())
        prefix=text[:m.start()]
        anchor=re.split(r"\\(?:begin|end)\s*\{table\*?\}",prefix)[-1]
        labels=LABEL.findall(anchor)
        table=labels[-1] if labels and re.search(r"\\begin\s*\{table\*?\}\s*$",prefix[:-len(anchor)]) else f"table-{num}"
        raw=strip_options(m[2],m[1])
        offset=m.end(2)-len(raw)
        headers=None
        for row in table_rows(raw):
            if headers is None:
                headers=[v for _,v in row]
                add("header",table,offset+row[0][0]," & ".join(headers))
                continue
            if len(row)==1:
                add("cell",table+"/standalone",offset+row[0][0],row[0][1])
                continue
            name=normalize(row[0][1])
            for col,(pos,value) in enumerate(row[1:],1):
                label=normalize(headers[col]) if col<len(headers) else str(col+1)
                add("cell",f"{table}/{name}/{label}",offset+pos,value)
    for m in MATH.finditer("".join(prose)):
        label=LABEL.search(m[0])
        name=label[1] if label else (m[1] or ("inline" if m[0].startswith(("$","\\(")) else "display"))
        add("math",name,m.start(),LABEL.sub("",m[0]))
        blank(prose,m.start(),m.end())
    for name,offset,value in measurements("".join(prose)):
        add("measurement",name,offset,value)
    return result


def comparable(tag,item):
    value=item["value"]
    if tag[1]=="measurement":
        value=value.replace("~","")
    return normalize(value)


def candidates(before,after):
    """Align inserted readings to unchanged neighbors. Never sort by magnitude."""
    groups=defaultdict(lambda:[[],[]])
    for tag in sorted(set(before)|set(after)):
        if tag[1]!="measurement":
            yield tag,before.get(tag),after.get(tag)
            continue
        pair=groups[tag[:3]]
        for i,items in enumerate((before,after)):
            if tag in items:
                pair[i].append(tag)
    for left,right in groups.values():
        if len(left)==len(right) or len(left)*len(right)>1_000_000:
            # Preserve swaps as two separate issues and bound work on large inputs.
            spans=[("replace",0,len(left),0,len(right))]
        else:
            spans=SequenceMatcher(None,[comparable(t,before[t]) for t in left],
                                   [comparable(t,after[t]) for t in right],autojunk=False).get_opcodes()
        for kind,i,j,k,h in spans:
            if kind=="equal":
                continue
            for a,b in zip_longest(left[i:j],right[k:h]):
                yield b or a,before.get(a),after.get(b)


def compare(before,after,reviews):
    known={x["id"]:x["basis"].strip() for x in reviews if isinstance(x,dict) and x.get("id") and
           isinstance(x.get("basis"),str) and x["basis"].strip()}
    changes=[]
    for tag,a,b in candidates(before,after):
        if a and b and comparable(tag,a)==comparable(tag,b): continue
        key=json.dumps([tag,a,b],ensure_ascii=False,sort_keys=True,separators=(",",":"))
        ident=hashlib.sha256(key.encode()).hexdigest()[:20]
        changes.append(dict(id=ident,kind=tag[1],key=tag[2],occurrence=tag[3],
                            before=a,after=b,basis=known.pop(ident,None)))
    pending=sum(not r["basis"] for r in changes)
    return {"changes":changes,"pending":pending,"stale":sorted(known),
            "checked_before":len(before),"checked_after":len(after)}

def markdown(data):
    lines=["# 公式、表格与正文量值复核","",f"待复核 {data['pending']} 项。逐条对照任务要求与原文，确认保留或改回。",""]
    for x in data['changes']:
        lines.extend([f"## {x['kind']} · {x['key']} · {x['id']}",""])
        for label,name in (("原稿","before"),("修订","after")):
            row=x[name]
            lines.append(f"- {label} `{row['file']}:{row['line']}`　`{row['value']}`" if row else f"- {label} 无此项")
        lines.extend(["","依据　"+(x["basis"] or "待核"),""])
    lines.append("仅覆盖可解析的公式、常规表格与部分正文量值。复杂合并、宏展开和无标签内容移动须结合 PDF 与完整差异检查。")
    return "\n".join(lines)+"\n"
