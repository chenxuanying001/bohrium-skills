"""Exercise real file outputs using invented research fragments. No network."""
import contextlib, csv, io, json, sys, tempfile
from pathlib import Path
HERE=Path(__file__).resolve().parents[1]
ROOT=Path(sys.argv[1]).resolve() if len(sys.argv)>1 else HERE
sys.path.insert(0,str(ROOT/"scripts"))
import folio

def read(path):
    return path.read_text(encoding="utf-8-sig")
def sliced(content,span):
    return content[slice(*span)]

def test(home):
    src,w,o=home/"src",home/"work",home/"out"
    src.mkdir()
    import alignment
    original=["# Response window",
              "The first pulse lasted 4 ms [3]. The following pulse lasted 9 ms [8].",
              "The device settled. The pulse lasted 12 ms [9].",
              "The last pulse used $k$ [12]. The first pulse used $n$ [15]."]
    revised=["# 响应时间窗",
             "后续脉冲持续 9 ms [8]。首个脉冲持续 4 ms [3]。",
             "设备稳定后，脉冲持续了 12 ms [9]。",
             "首个脉冲采用 $n$ [15]。末次脉冲采用 $k$ [12]。"]
    folio.save(src/"paper.md","\n\n".join(original))
    folio.inventory(src,w)
    rows=[dict(id=k,after=v,kind="translation",reason="按原始实验对象和引文定位。")
          for k,v in zip(folio.records(w),revised)]
    rows[2]["sentence_groups"]=[{"source":[1,2],"target":[1],"reason":"合并背景与观测两句"}]
    plan=dict(terms={"pulse":"脉冲"},rows=rows,sentences=False)
    def generate():
        folio.save(w/"plan.json",plan)
        alignment.build(folio.Audit(w,w/"plan.json",o),True)
        return [e["code"] for e in folio.load(o/"audit.json")["flags"]]
    flags=generate()
    result=folio.load(o/"alignment.json")
    target=read(o/"translation.md")
    facing=read(o/"bilingual.md")
    links=result[1].get("sentence_groups",[])
    exact=all("translation_span" in r and sliced(target,r["translation_span"])==r["after"] for r in result)
    nonpositional=len(links)==2 and links[0]["target"]==[2] and links[1]["target"]==[1]
    back=nonpositional and all(sliced(original[1],g["source_spans"][0]).strip().endswith(t)
         and t[:-1] in sliced(target,g["translation_spans"][0]) for g,t in zip(links,("4 ms [3].","9 ms [8].")))
    # Source and translation use different sentence punctuation.
    links2=result[3].get("sentence_groups",[])
    clean=target=="\n\n".join(revised)+"\n"
    rows[1]["after"]="后续脉冲持续 4 ms [8]。首个脉冲持续 9 ms [3]。"
    issue=generate()
    return dict(clean_translation=clean,correct_order_and_merge_no_flags=not flags,
                reversible_paragraphs=exact,reordered_sentence_lookup=back,
                formula_lookup=bool(links2 and links2[0]["target"]==[2]),
                bilingual_map="1 → 2" in facing and "合并背景与观测两句" in facing,
                switched_durations="review_sentence_evidence" in issue)

if __name__=="__main__":
    with tempfile.TemporaryDirectory(prefix="case ") as tmp,contextlib.redirect_stdout(io.StringIO()):
        result=test(Path(tmp))
    print(json.dumps(result,ensure_ascii=False))
    if ROOT==HERE:
        assert all(result.values()),result

