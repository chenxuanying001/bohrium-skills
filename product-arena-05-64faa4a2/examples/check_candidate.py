"""Offline synthetic manuscripts. Optional argument: a fresh directory for inspection."""
from pathlib import Path
from tempfile import TemporaryDirectory
from copy import deepcopy
import contextlib,io,json,sys,csv
here=Path(__file__).resolve().parent
sys.path.insert(0,str(here.parent/"scripts"))
import folio

def run(root,label,p,body):
    w=root/"work"
    d=root/label
    plan=root/(label+".json")
    folio.save(plan,p)
    with contextlib.redirect_stdout(io.StringIO()):
        build(folio.Audit(w,plan,d))
    audit=folio.load(d/"audit.json")
    text=(d/body).read_text(encoding="utf-8")
    for name,digest in audit["artifact_sha256"].items():
        assert folio.sha((d/name).read_bytes())==digest
    return text,audit,d

from methods import build

def check(root):
    mini=root/"compact-demo"
    with contextlib.redirect_stdout(io.StringIO()):
        folio.inventory(here/"input",mini/"work")
    text,a,_=run(mini,"compact",folio.load(here/"compact.json"),"methods.md")
    assert text and a["state"]=="checked",a["flags"]
    src=root/"input"
    src.mkdir(parents=True)
    folio.save(src/"a.log.txt","run=raw lr=0.004 seed=17 repeats=3\nrun=trim lr=0.002 seed=23 repeats=3\nrun=trim seed=23\n")
    folio.save(src/"b.txt","Sample v2 total 10, train 6, validation 2, test 2.\nTrain IDs a b c d e f. Validation IDs g h. Test IDs i j.\nRead each row, trim edge spaces and save the cleaned table. Preserve row order.\nCPU, Python 3.11. Training used the training set. Select checkpoints on validation, evaluate once on test.\nCompare the original table against trimmed rows. Same split and metric. Report mean accuracy across repeats. Learning rates and seeds differ, so the effect of trimming cannot be isolated.\nUse archive Sample v2 and code r5. Run python compare.py --config pair.yml\n")
    with contextlib.redirect_stdout(io.StringIO()):
        folio.inventory(src,root/"work")
    for en in [True,False]:
        def l(english,zh):
            return english if en else zh
        design=dict(
          steps=dict(input=l("each input row","原表的各行"),action=l("trimmed spaces at both ends","去除首尾空格并保留原顺序"),output=l("a cleaned table in the original row order","清理后的数据表"),refs="S00006"),
          setup=dict(environment="CPU (Python 3.11)",refs="S00007"),
          dataset=dict(allocation=l("We fit on training data, selected checkpoints on validation data and evaluated once on the test set","训练集用于拟合，验证集用于选择检查点，最后在测试集上评估一次"),refs=["S00004","S00007"]),
          controls=dict(baseline=l("the original table","未经清理的原表"),fixed=l("the split and metric","数据划分和评价指标"),varied=l("whitespace trimming, learning rate and seed","不同空格处理方式、学习率与随机种子的组合"),evaluation=l("We report mean accuracy across repeats","以重复实验的平均准确率为评价结果"),refs="S00008"),
          reproducibility=dict(procedure=l("Use the Sample v2 archive and code revision r5","使用 Sample v2 数据归档和 r5 版代码"),command="python compare.py --config pair.yml",refs="S00009"),
          limitations=dict(condition=l("the learning rates and seeds differed","两次运行采用不同的学习率与随机种子"),impact=l("the comparison cannot isolate the effect of trimming","不能将准确率差异单独归因于空格处理"),refs="S00008"))
        p=dict(language=l("en","zh"),design=design,keys=["lr","seed","repeats"],
               runs=[dict(source="S00001"),dict(source=["S00002","S00003"])],
               splits=[dict(dataset="Sample",version="v2",total=10,refs=["S00004","S00005"])])
        tag=p["language"]
        text,a,d=run(root,tag,p,"methods.md")
        assert a["state"]=="checked",a["flags"]
        assert text.count("## ")==7 and "python compare.py" in text and l("validation data","验证集用于") in text
        assert "0.004" in text and "0.002" in text and "29" not in text
        data=folio.load(d/"lineage.json")
        assert data["splits"][0]["ids"]["test"]==["i","j"] and data["splits"][0]["parts"]["validation"]==2
        with (d/"passage_evidence.csv").open(encoding="utf-8-sig",newline="") as f:
            entries=list(csv.DictReader(f))
        assert all(r["text"] in text for r in entries)
        assert [(r["scope"],r["source"]) for r in entries if r["section"]=="parameters"]==[("raw","S00001"),("trim","S00002"),("trim","S00003")]
        # Replay the editable draft and then change only its prose, preserving all evidence.
        expanded=folio.load(root/"work"/"expanded_methods.json")
        replay,check_a,_=run(root,tag+"-replay",expanded,"methods.md")
        assert replay==text and check_a["state"]=="checked",check_a["flags"]
        for scenario,code in (("run","passage_run_mismatch"),("command","passage_command_mismatch"),("split","passage_split_mismatch")):
            edited=deepcopy(expanded)
            for row in edited["passages"]:
                if scenario=="run" and row["section"]=="parameters":
                    actual=row["scope"]
                    row["text"]=row["text"].replace(actual,"trim" if actual=="raw" else "raw",1)
                if scenario=="command" and row["section"]=="reproducibility":
                    row["text"]=row["text"].replace("pair.yml","pairs.yml")
                if scenario=="split" and row["section"]=="dataset":
                    row["text"]=row["text"].replace(l("6 for training, 2 for validation","训练集为 6 条、验证集为 2 条"),
                                                    l("2 for training, 6 for validation","训练集为 2 条、验证集为 6 条"))
            changed,report,_=run(root,tag+"-edited-"+scenario,edited,"methods.md")
            assert changed!=text and report["state"]=="partial" and code in [f["code"] for f in report["flags"]],report["flags"]
        q=deepcopy(p)
        log=src/"a.log.txt"
        original=log.read_text(encoding="utf-8")
        folio.save(root/"conflict-source.txt",original.replace("run=trim seed=23","run=trim seed=29"))
        folio.save(log,original.replace("run=trim seed=23","run=trim seed=29"))
        with contextlib.redirect_stdout(io.StringIO()):
            folio.inventory(src,root/"work")
        q["runs"][1]["source"]=["S00002","S00003"]
        prose,a,out=run(root,tag+"-conflict",q,"methods.md")
        assert "0.002" in prose and "23" not in prose and "29" not in prose and "17" in prose
        assert "trim" in (out/"confirm.md").read_text(encoding="utf-8")
        assert "29" in (out/"parameters.csv").read_text(encoding="utf-8-sig")
        q=deepcopy(p)
        folio.save(log,original)
        with contextlib.redirect_stdout(io.StringIO()):
            folio.inventory(src,root/"work")
        q["splits"][0]["ids"]=dict(train=list("abcdef"),validation=list("gi"),test=list("hj"))
        _,a,_=run(root,tag+"-swap",q,"methods.md")
        assert "membership_disagrees_with_roster" in [f["code"] for f in a["flags"]]
        q=deepcopy(p)
        q["runs"].reverse()
        prose,a,_=run(root,tag+"-order",q,"methods.md")
        assert a["state"]=="checked" and prose.index("0.002")<prose.index("0.004")

if __name__=="__main__":
    if len(sys.argv)>1:
        check(Path(sys.argv[1]))
    else:
        with TemporaryDirectory() as t:
            check(Path(t))
    print("PASS · English and Chinese manuscripts, source links and perturbations")
