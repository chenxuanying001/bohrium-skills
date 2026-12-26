"""Compare visible math and simple table cells across two reachable TeX source trees."""
from collections import Counter
import re,json,hashlib
from pathlib import Path

MATH=re.compile(r"\\begin\s*\{(equation\*?|align\*?|gather\*?|multline\*?|displaymath|math|eqnarray\*?)\}.*?\\end\s*\{\1\}|\\\[.*?\\\]|\\\(.*?\\\)|(?<!\\)\$\$.*?(?<!\\)\$\$|(?<!\\)\$(?!\$).*?(?<!\\)\$",re.S)
TABLE=re.compile(r"\\begin\s*\{(tabular\*?|tabularx|longtable)\}(.*?)\\end\s*\{\1\}",re.S)
LABEL=re.compile(r"\\label\s*\{([^{}]+)\}")
def normalize(text):
    # Remove typesetting glue. Keep operator order, braces, signs and units.
    return re.sub(r"\s+","",re.sub(r"\\(?:[,;:!]|(?:left|right|quad|qquad|displaystyle)\b)","",text))

def strip_options(text):
    # Skip width and column template if present, including nested p{...} specs.
    for _ in range(3):
        t=text.lstrip()
        if not t or t[0] not in "[{": break
        end="}" if t[0]=="{" else "]"
        depth=0
        for i,c in enumerate(t):
            if c==t[0]: depth+=1
            elif c==end: depth-=1
            if not depth:
                text=t[i+1:]
                break
        else: break
    return text

def scan(file,text):
    seen=Counter()
    result={}
    def add(kind,key,offset,value):
        value=" ".join(value.split())
        seen[(kind,key)]+=1
        tag=(file,kind,key,seen[(kind,key)])
        result[tag]={"file":file,"line":1+text.count("\n",0,offset),"value":value}
    for m in MATH.finditer(text):
        label=LABEL.search(m[0])
        name=label[1] if label else (m[1] or ("inline" if m[0].startswith(("$","\\(")) else "display"))
        add("math",name,m.start(),LABEL.sub("",m[0]))
    for num,m in enumerate(TABLE.finditer(text),1):
        prefix=text[:m.start()]
        anchor=re.split(r"\\(?:begin|end)\s*\{table\*?\}",prefix)[-1]
        labels=LABEL.findall(anchor)
        table=labels[-1] if labels and re.search(r"\\begin\s*\{table\*?\}\s*$",prefix[:-len(anchor)]) else f"table-{num}"
        raw=strip_options(m[2])
        offset=m.end(2)-len(raw)
        headers=None
        for row in re.finditer(r".+?(?=\\\\(?:\[[^]]*\])?|\Z)",raw,re.S):
            s=re.sub(r"^(?:\\\\(?:\[[^]]*\])?)?","",row[0])
            s=re.sub(r"\\(?:hline|toprule|midrule|bottomrule|endhead|endfirsthead)\b|\\(?:cline|cmidrule)\s*\{[^{}]*\}","",s)
            cells=[x.strip() for x in re.split(r"(?<!\\)&",s)]
            if len(cells)<2: continue
            pos=raw.find(cells[0],row.start()) if cells[0] else row.start()
            pos=offset+(pos if pos>=0 else row.start())
            if headers is None:
                headers=cells
                add("header",table,pos," & ".join(cells))
                continue
            name=normalize(cells[0])
            for col,value in enumerate(cells[1:],1):
                label=normalize(headers[col]) if col<len(headers) else str(col+1)
                add("cell",f"{table}/{name}/{label}",pos,value)
    return result

def compare(before,after,reviews):
    known={x["id"]:x["basis"].strip() for x in reviews if isinstance(x,dict) and x.get("id") and
           isinstance(x.get("basis"),str) and x["basis"].strip()}
    changes=[]
    for tag in sorted(set(before)|set(after)):
        a,b=before.get(tag),after.get(tag)
        if tag[1] not in ("citation","reference") and a and b and normalize(a["value"])==normalize(b["value"]): continue
        key=json.dumps([tag,a,b],ensure_ascii=False,sort_keys=True,separators=(",",":"))
        ident=hashlib.sha256(key.encode()).hexdigest()[:20]
        changes.append(dict(id=ident,kind=tag[1],key=tag[2],occurrence=tag[3],
                            before=a,after=b,basis=known.pop(ident,None)))
    pending=sum(not r["basis"] for r in changes)
    return {"changes":changes,"pending":pending,"stale":sorted(known),
            "checked_before":len(before),"checked_after":len(after)}

def markdown(data):
    lines=["# 公式、表格与引用目标复核","",f"待复核 {data['pending']} 项。逐条对照任务要求与原文，确认保留或改回。",""]
    for x in data['changes']:
        lines.extend([f"## {x['kind']} · {x['key']} · {x['id']}",""])
        for label,name in (("原稿","before"),("修订","after")):
            row=x[name]
            lines.append(f"- {label} `{row['file']}:{row['line']}`　`{row['value']}`" if row else f"- {label} 无此项")
        lines.extend(["","依据　"+(x["basis"] or "待核"),""])
    lines.append("另核对两版同文件同类命令等量且键均可解析的引用目标与页码。重排或增删引用时须查看完整差异。复杂合并、宏展开和无标签内容移动须结合 PDF 与完整差异检查。")
    return "\n".join(lines)+"\n"
