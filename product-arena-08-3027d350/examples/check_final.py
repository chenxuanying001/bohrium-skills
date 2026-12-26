"""Exercise real text-layer PDFs with column-count changes and an in-column heading."""
import json, re, sys, tempfile
from pathlib import Path
try:
    import pymupdf as fitz
except ImportError:
    import fitz

def fixture(path):
    expected=[]
    with fitz.open() as doc:
        page=doc.new_page(width=600,height=800)
        for band, cols in enumerate(((40,320),(40,222,404),(40,320))):
            top=90+band*208
            if band:
                title=("Results","Discussion")[band-1]
                width=fitz.get_text_length(title,fontname="hebo",fontsize=14)
                page.insert_text((300-width/2,top-45),title,fontname="hebo",fontsize=14)
                expected.append((title,0))
            # Write the rightmost text first, alternate by row.
            for row in range(6):
                for col,x in reversed(list(enumerate(cols,1))):
                    token=f"R{band}{col}{row}"
                    tail="replicate signal was recorded." if len(cols)==3 else "value measured over a fixed interval per sample."
                    page.insert_text((x,top+row*19),f"{token} {tail}",fontsize=9)
            expected.extend((f"R{band}{col}{row}",col) for col in range(1,len(cols)+1) for row in range(6))
        # A heading in just the first column must not end the other column.
        page=doc.new_page(width=600,height=800)
        for row in range(9):
            for col,x in ((2,320),(1,40)):
                label="Methods" if (col,row)==(1,4) else f"R3{col}{row} control text for an independent observation."
                big=label=="Methods"
                page.insert_text((x,105+20*row),label,fontname="hebo" if big else "helv",fontsize=13 if big else 9)
        expected.extend(("Methods" if (col,row)==(1,4) else f"R3{col}{row}",col) for col in (1,2) for row in range(9))
        doc.save(path)
    return expected

def run(directory,strict=True):
    import preflight, layout_engine
    join=layout_engine._join_lines_dehyphenate
    for left,right,whole in [("cross-","section","cross-section"),("co-","author","co-author"),("devel-","opment","development")]:
        merged,raw=join([{"text":left},{"text":right}])
        assert merged==whole and raw==[left,right]
    path=directory/"bands.pdf"
    expected=fixture(path)
    layout=layout_engine.extract_document_layout(path,preflight.inspect_pdf(path,preflight.probe_environment()))
    blocks=layout["blocks"]
    actual=[(word,b["column"]) for b in blocks for word in re.findall(r"R\d{3}|Results|Discussion|Methods",b["text"])]
    correct=sum(a==e for a,e in zip(actual,expected))
    ok=all(b["bbox"][2]>b["bbox"][0]>=0 and b["page"]==b["pdf_page_index"]+1 and b["raw_lines"] for b in blocks)
    distinct=len({b["block_id"] for b in blocks})==len(blocks)
    checks={"positions_correct":correct,"total":len(expected),"tokens_once":sorted(actual_word for actual_word,c in actual)==sorted(w for w,c in expected),
            "spanning":[w for w,c in actual if not c],"local_heading":("Methods",1) in actual,"anchors":ok and distinct}
    print(json.dumps(checks))
    if strict:
        assert actual==expected and ok and distinct, (actual,expected)

if __name__=="__main__":
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
    with tempfile.TemporaryDirectory() as tmp:
        run(Path(tmp))
