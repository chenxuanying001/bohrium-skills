"""Native OOXML round-trip on invented measurements; no formal cases or remote tools."""
from pathlib import Path
import argparse, copy, json, subprocess, sys, tempfile, zipfile
from pptx import Presentation
from pptx.util import Inches, Pt
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.dml.color import RGBColor
from pptx.oxml.ns import qn

def make_sample(folder,root):
    from self_benchmark import _build_institutional_16x9_template
    _build_institutional_16x9_template(folder/"target.pptx")
    prs=Presentation()
    notes=[]
    def slide(title,statement,comment,first=False):
        s=prs.slides.add_slide(prs.slide_layouts[0 if first else 1])
        s.shapes.title.text=title
        obj=s.placeholders[1]
        obj.text=statement
        if not first:
            obj.height=Inches(.9)
            obj.top=Inches(1.65)
            for p in obj.text_frame.paragraphs:p.font.size=Pt(18)
        s.notes_slide.notes_text_frame.text=comment
        notes.append(comment)
        return s
    slide("薄膜表面缺陷与透光率","两组样品的同条件比较 · 合成数据演示","本次练习仅说明计量单位和取样范围如何影响结果解读。数据为虚构样例。",True)
    s=slide("两组采用相同的观测面积","在相同照明条件下，各观察一个固定区域。","测量对象是两个指定区域。面积上标代表平方，材料下标表示组成，均应保留。")
    shape=s.shapes.add_table(4,3, Inches(.5), Inches(3.1), Inches(9), Inches(2.1))
    tbl=shape.table
    tbl.cell(0,1).merge(tbl.cell(0,2))
    for i,row in enumerate([["字段","观测条件",""],["组别","A 组","B 组"],["材料","氧化膜","氧化膜"],["面积","",""]]):
        for j,text in enumerate(row):
            if text:tbl.cell(i,j).text=text
    def rich(cell,*parts):
        tf=cell.text_frame;tf.clear()
        p=tf.paragraphs[0]
        for item in parts:
            if item is None:
                p=tf.add_paragraph();continue
            txt,baseline,style=item
            r=p.add_run();r.text=txt
            if baseline:r._r.get_or_add_rPr().set("baseline",str(baseline))
            if style=="i":r.font.italic=True
            if style=="b":r.font.bold=True
            if style=="link":r.hyperlink.address="https://example.org/optics/protocol"
    rich(tbl.cell(1,0),("观测方案",0,"link"))
    for col in (1,2):
        rich(tbl.cell(2,col),("SiO",0,""),("2",-25000,""))
        rich(tbl.cell(3,col),("S",0,"i"),(" = 1 mm",0,""),("2",30000,""))
    rich(tbl.cell(3,0),("采样区",0,"b"),None,("固定面积",0,""))
    s=slide("B 组透光率为 92%，高于 A 组的 88%","B 组观测区内的表面缺陷也更少。","同条件下两组的透光率相差 4 个百分点。这个差异不代表同一材料的总体分布。")
    cdata=CategoryChartData()
    cdata.categories=["A 组","B 组"]
    cdata.add_series("透光率（%）",(88,92))
    chart=s.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(5.3), Inches(3.0), Inches(4.2), Inches(3.3), cdata).chart
    chart.value_axis.minimum_scale=0;chart.value_axis.maximum_scale=100
    chart.has_title=True;chart.chart_title.text_frame.text="透光率（%）"
    chart.plots[0].has_data_labels=True
    ser=chart.series[0];ser.format.fill.solid();ser.format.fill.fore_color.rgb=RGBColor(16,113,117)
    tab=s.shapes.add_table(3,2, Inches(.5), Inches(3.1), Inches(4.1), Inches(2)).table
    for i,row in enumerate([["组别","缺陷数"],["A 组","7"],["B 组","4"]]):
        for j,x in enumerate(row):tab.cell(i,j).text=x
    slide("从两个区域不能推断整体趋势","下一步应覆盖更多独立样品，分别记录取样位置与误差。","目前只能比较这两个观测区。在追加独立重复前，不据此归纳缺陷与透光率的因果关系。")
    prs.save(folder/"starting_deck.pptx")
    spec={"case_id":"optics-local","starting_deck":"starting_deck.pptx","template_pptx":"target.pptx",
          "constraints":{"slide_count":4,"language":"zh","duration_minutes":4},
          "task":"迁移完整的四页初稿，保留原表、原生图表、可编辑上下标和测量范围。",
          "output_contract":{"required":["case_id","status"]}}
    (folder/"case.json").write_text(json.dumps(spec,ensure_ascii=False),encoding="utf-8")
    return notes

def readback(file,notes):
    data=Presentation(str(file))
    assert len(data.slides)==4
    tables=[s.table for page in data.slides for s in page.shapes if s.has_table]
    charts=[s.chart for page in data.slides for s in page.shapes if s.has_chart]
    assert len(tables)==2 and len(charts)==1
    tbl=tables[0]
    locations=[];italic=0;links=[]
    for r,row in enumerate(tbl.rows):
        for c,cell in enumerate(row.cells):
            for p in cell.text_frame.paragraphs:
                for run in p.runs:
                    props=run._r.find(qn("a:rPr"))
                    if props is not None and props.get("baseline"):
                        locations.append([r,c,run.text,int(props.get("baseline"))])
                    if run.font.italic:italic+=1
                    if run.hyperlink.address:links.append(run.hyperlink.address)
    with zipfile.ZipFile(file) as package:
        assert package.testzip() is None
        workbooks=sum(x.endswith(".xlsx") for x in package.namelist())
    return dict(slides=len(data.slides),tables=len(tables),charts=len(charts),
       notes=sum(t in s.notes_slide.notes_text_frame.text for t,s in zip(notes,data.slides)),
       merged=tbl.cell(0,1).is_merge_origin and tbl.cell(0,1).span_width==2,baselines=locations,
       italic_variables=italic,links=links,paragraphs=len(tbl.cell(3,0).text_frame.paragraphs),
       chart_values=list(charts[0].series[0].values),workbooks=workbooks)

def sample(root,home):
    s=root/"scripts"
    sys.path.insert(0,str(s.resolve()))
    inp=home/"input";inp.mkdir()
    notes=make_sample(inp,root)
    src=readback(inp/"starting_deck.pptx",notes)
    out=home/"out";work=home/"work"
    for op in ["inspect","build"]:
        run=subprocess.run([sys.executable,"-B",s/"ppt_toolkit.py",op,"--case",inp/"case.json","--work-dir",work,"--out-dir",out,"--pptx-name","presentation.pptx"] if op=="build" else [sys.executable,"-B",s/"ppt_toolkit.py",op,"--case",inp/"case.json","--work-dir",work,"--out-dir",out],capture_output=True,encoding="utf8",errors="replace",timeout=140)
        assert run.returncode==0,(op,run.stdout[-300:],run.stderr[-300:])
    result=readback(out/"presentation.pptx",notes)
    answer={"source":src,"adapted":result}
    from template_adapter import _place_styled_table
    trial=Presentation()
    page=trial.slides.add_slide(trial.slide_layouts[6])
    plan=json.loads((work/"slide_plan.json").read_text(encoding="utf8"))
    probe=copy.deepcopy(plan["slides"][1]["tables"][0])
    probe["rows"][2][1]="Revised"
    source=Presentation(inp/"starting_deck.pptx")
    kwargs=dict(source_slides={2:source.slides[1]}) if "source_slides" in _place_styled_table.__code__.co_varnames else {}
    record=_place_styled_table(page,probe,0,0,Inches(8),Inches(5),trial.slide_width,trial.slide_height,
        "Calibri","Microsoft YaHei","#18505D","#142634",False,**kwargs)
    test_table=next(s.table for s in page.shapes if s.has_table)
    assert test_table.cell(2,1).text=="Revised"
    answer["edited_cell_flagged"]=any(x.get("row")==3 and x.get("column")==2 for x in
        record.get("source_cell_styles",{}).get("manual_review",[]))
    return answer

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--keep",type=Path)
    ap.add_argument("--compare",type=Path)
    opt=ap.parse_args()
    root=opt.compare or Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix="tables ") as tmp:
        home=opt.keep or Path(tmp)
        if opt.keep:home.mkdir(parents=True,exist_ok=False)
        answer=sample(root,home)
        print(json.dumps(answer,ensure_ascii=False))
        if not opt.compare:
            assert answer["source"]==answer["adapted"]
            assert answer["edited_cell_flagged"]
            assert len(answer["adapted"]["baselines"])==4 and answer["adapted"]["workbooks"]==1
if __name__=="__main__":main()
