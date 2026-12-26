"""Static, conservative checks for explicit key/value pairs in records and prose."""
from decimal import Decimal, InvalidOperation
import re
from folio import key, norm, numbers

ALIASES={"lr":"learning_rate","learningrate":"learning_rate","eta":"learning_rate","bs":"batch_size",
         "batch":"batch_size","random_seed":"seed","num_epochs":"epochs","n_epochs":"epochs","epoch_count":"epochs",
         "eval_batch_size":"eval_batch_size","optimizer_name":"optimizer","随机种子":"seed","种子":"seed",
         "批大小":"batch_size","批量大小":"batch_size","学习率":"learning_rate","重复次数":"repeats","轮数":"epochs"}
NUM=r"[+−-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[Ee][+-]?\d+)?%?"
UNIT=r"(?:[uµμ]s|ms|s|[uµμ]m|mm|cm|m|kHz|MHz|Hz|[uµμ]g|mg|kg|g|GiB|MiB|GB|MB|KB|分钟|毫秒|秒|小时|次|轮|个)"
TOKEN=re.compile(r"(?<![A-Za-z0-9_.+−-])("+NUM+r")(?:"+UNIT+r")?(?![A-Za-z0-9_%]|\.\d)")
UNIT_DIM=(("s","ms","μs","秒","毫秒","分钟","小时"),("μm","mm","cm","m"),
          ("μg","mg","g","kg"),("Hz","kHz","MHz"),("GiB","MiB","GB","MB","KB"))
PHASE_ALIAS={"train":"train","training":"train","training set":"train","训练":"train","训练集":"train",
             "test":"test","testing":"test","test set":"test","测试":"test","测试集":"test",
             "valid":"validation","val":"validation","validation":"validation","validation set":"validation",
             "dev":"validation","验证":"validation","验证集":"validation"}
PHASE=r"(?<![A-Za-z_])(?P<phase>train(?:ing)?(?:\s+set)?|test(?:ing)?(?:\s+set)?|validation(?:\s+set)?|valid|val|dev|训练集?|测试集?|验证集?)(?![A-Za-z_])"
COUNT=r"(?<![A-Za-z0-9.])(?P<amount>\d+)(?!\d|\.\d|\s*%|[A-Za-z])"
PHASE_FIRST=re.compile(PHASE+r"""\s*["']?\s*(?:(?:[:=：]|contains?|has|includes?|of|comprised|含有|包含|为|有|共)\s*|\b|(?<=集))"""+COUNT,re.I)
COUNT_FIRST=re.compile(COUNT+r"\s*(?:for\s+|(?:rows?|records?|samples?)\s+(?:for|in)\s+|(?:条|行|项|个)(?:用于|用作|列为)?)?"+PHASE,re.I)
RUN=re.compile(r'''(?<![A-Za-z0-9_])run(?:[_ -]?id)?["']?\s*[:=]\s*["']?([A-Za-z0-9_.-]+)''',re.I)

def field(s):
    k=key(s).strip("-").replace("-","_").replace(" ","_")
    return ALIASES.get(k,k)

def numeric(x):
    try:
        value=Decimal(str(x).replace("−","-"))
        return value if value.is_finite() else None
    except (ValueError,InvalidOperation,TypeError):
        return None

def equivalent(a,b):
    sa,sb=norm(a),norm(b)
    if sa==sb:
        return True
    if sa.endswith("%") and sb.endswith("%"):
        sa,sb=sa[:-1],sb[:-1]
    return numeric(sa) is not None and numeric(sa)==numeric(sb)

def text_has(value,text):
    s=norm(value)
    if not s:
        return False
    if numeric(s.removesuffix("%")) is not None:
        return any(equivalent(t[1],s) for t in TOKEN.finditer(text))
    return bool(re.search(r"(?<![A-Za-z0-9_.])"+re.escape(s)+r"(?![A-Za-z0-9_]|\.\d)",text))

def check_numbers(a,item,claim,pins):
    """Preserve signs and percent marks, allow decimal/scientific spelling variants."""
    actual=set(numbers(claim))
    if not actual:
        return
    evidence=set(numbers(" ".join(p["quote"] for p in pins)))
    missing=sorted(x for x in actual-evidence if not any(equivalent(x,y) for y in evidence))
    if missing:
        a.issue(item,"unlinked_number",missing)

def literal_pattern(name):
    keys={name}|{k for k,v in ALIASES.items() if v==name}
    names="|".join(re.escape(k).replace("_",r"[-_ ]") for k in sorted(keys,key=lambda s:(-len(s),s)))
    # Recognize direct forms only, e.g. 'seed=7', 'seed of 7', '学习率为0.02'.
    return re.compile(r'''(?<![A-Za-z0-9_.])(?:--)?(?:'''+names+r''')(?![A-Za-z_])["']?\s*(?:(?:is|of|was|set to|fixed at|equals|[:=：]|设为|设置为|为|取)\s*)?["']?(?P<literal>'''+NUM+
                      r''')(?![\d%]|\.\d)\s*(?P<unit>'''+UNIT+r''')?(?![A-Za-z0-9_])''',re.I)

def comparable_units(u,v):
    def canonical(s):
        return (s.replace("µ","μ").replace("u","μ").replace("毫秒","ms").replace("秒","s"))
    left,right=canonical(u),canonical(v)
    return left!=right and any(left in group and right in group for group in UNIT_DIM)

def verify_pair(a,item,name,selected,pins,text=None):
    value=str(selected.get("value",""))
    unit=norm(selected.get("unit",""))
    scope=norm(selected.get("scope",""))
    pattern=literal_pattern(name)
    pairs=[]
    runs=set()
    lines=[text] if text is not None else [p["quote"] for p in pins]
    for line in lines:
        runs.update([x.rstrip(".") for x in RUN.findall(line)])
        for m in pattern.finditer(line):
            pairs.append((m["literal"],m["unit"] or ""))
    if text is None:
        for pin in pins:
            pointer=pin["loc"].get("pointer")
            if pointer and field(pointer.rsplit("/",1)[-1])==name:
                pairs.append((pin["quote"],""))
        if len(runs)==1 and re.fullmatch(r"[A-Za-z0-9_.-]+",scope) and scope not in runs:
            a.issue(item,"observation_run_mismatch",{"declared":scope,"mentioned":sorted(runs)})
        if len(runs)>1:
            a.issue(item,"narrow_run_quote",sorted(runs),"review")
    if not pairs or numeric(value.removesuffix("%")) is None:
        return
    linked=[u for v,u in pairs if equivalent(value,v)]
    if not linked:
        a.issue(item,"passage_key_mismatch" if text is not None else "observation_key_mismatch",
                {"key":name,"declared":value,"seen":[v for v,u in pairs]})
    elif unit and all(u and comparable_units(u,unit) for u in linked):
        a.issue(item,"parameter_unit_mismatch",{"key":name,"declared":unit,"seen":linked,"where":"passage" if text is not None else "record"})
    elif any(not equivalent(value,v) for v,u in pairs):
        a.issue(item,"separate_multiple_values",{"key":name,"declared":value,"seen":[v for v,u in pairs]},"review")

def check_splits(a,item,parts,pins,text=None):
    """Recognize unambiguous named counts. Unknown conventions remain for review."""
    matches={}
    lines=[text] if text is not None else [pin["quote"] for pin in pins]
    for line in lines:
        occupied=[]
        for pattern in (PHASE_FIRST,COUNT_FIRST):
            for m in pattern.finditer(line):
                if any(start<m.end() and m.start()<end for start,end in occupied):
                    continue
                occupied.append(m.span())
                phase=PHASE_ALIAS.get(key(m["phase"]))
                if phase:
                    matches.setdefault(phase,set()).add(int(m["amount"]))
    if text is None:
        for pin in pins:
            pointer=pin["loc"].get("pointer","")
            stage=PHASE_ALIAS.get(key(pointer.rsplit("/",1)[-1]))
            if stage and pin["quote"].strip().isdigit():
                matches.setdefault(stage,set()).add(int(pin["quote"]))
    for label,count in parts.items():
        phase=PHASE_ALIAS.get(key(label))
        found=matches.get(phase)
        if not found:
            continue
        if numeric(count) not in found:
            a.issue(item,"passage_split_mismatch" if text is not None else "source_split_mismatch",
                    {"partition":label,"declared":count,"seen":sorted(found)})
        elif len(found)>1:
            a.issue(item,"ambiguous_split_counts",{"partition":label,"seen":sorted(found)},"review")
    return {k:sorted(v) for k,v in matches.items()}


def written_run(text):
    """Recognize only labelled run sentences. Do not assign arbitrary prose to a run."""
    m=re.match(r"^\s*(?:Run\s+([A-Za-z0-9_.-]+)\s+used\b|运行\s*([A-Za-z0-9_.-]+)\s*的)",text,re.I)
    return (m[1] or m[2]) if m else None

def written_command(text,expected):
    """Extract standalone commands as plain text, with no shell parsing or execution."""
    if not isinstance(expected,str) or not expected.strip():
        return []
    base=expected.strip().split(maxsplit=1)[0]
    commands=[]
    for paragraph in re.split(r"\r?\n\s*\r?\n",text):
        lines=paragraph.splitlines()
        if not lines:
            continue
        fence=lines[0].lstrip().startswith(("\x60\x60\x60","~~~")) and len(lines)>2
        indented=lines[0].startswith(("    ","\t"))
        if fence:
            lines=lines[1:-1]
        if indented:
            lines=[line[4:] if line.startswith("    ") else line.removeprefix("\t") for line in lines]
        command="\n".join(lines).strip()
        if not command:
            continue
        # An indented block after the generator's heading is the recorded invocation.
        generated=indented and ("The recorded invocation was" in text or "记录中的运行命令为" in text)
        if generated or ((fence or indented or len(lines)==1) and command.split(maxsplit=1)[0]==base):
            commands.append(command)
    return commands
