"""Two synthetic SQLite examples. No downloads or official cases required."""
from contextlib import closing
import sqlite3,random,json,sys,subprocess,tempfile,os
from pathlib import Path
import numpy as np
from scipy import stats
tool={'s':Path(__file__).resolve().parents[1]/'scripts'/'stats_toolkit.py'}
def read(p):return json.loads(p.read_text(encoding='utf8'))
def write(p,o):p.write_text(json.dumps(o,ensure_ascii=False,indent=2),encoding='utf-8')
def prepare(mode):
    folder=q/mode; data=folder/'input';data.mkdir(parents=True,exist_ok=True)
    def case(prompt):
        props={'case_id':'string','status':'string','summary':'string','sources':'array','uncertainty':'array','change_records':'array'}
        write(data/'case.json',dict(case_id='synthetic-'+mode,dataset='data.sqlite',prompt=prompt,output_contract=dict(type='object',required=list(props),additionalProperties=False,properties={k:dict(type=t) for k,t in props.items()})))
        (data/'task.md').write_text(prompt,encoding='utf-8')
    rd=random.Random(19)
    conn=sqlite3.connect(data/'data.sqlite');c=conn.cursor()
    c.execute("drop table if exists samples")
    if mode=='groups':
        c.execute("CREATE TABLE samples(id INTEGER PRIMARY KEY,cultivar INTEGER, phenols REAL,magnesium REAL,proline REAL,malic_acid REAL,ash REAL,color_intensity REAL)")
        for i in range(70):
            g=(i%3)+1
            c.execute("INSERT INTO samples VALUES(?,?,?,?,?,?,?,?)",(i,g,rd.gauss(2+.1*g,.4),rd.gauss(70+g*3,9),rd.gauss(600+g*100,45),None if i%19==0 else rd.gauss(4,.7),rd.gauss(2,.12),rd.gauss(5,.7)))
        case('Compare all continuous variables across cultivars in SQLite samples. Report all group contrasts and effect sizes, uncertainty and missing values; create a publication quality figure comparing the groups. No regression.')
    if mode=='reg':
        c.execute('CREATE TABLE samples(id INTEGER PRIMARY KEY, cement REAL, water REAL, slag REAL, age_days INTEGER, compressive_strength_mpa REAL)')
        for i in range(60):
            ce,wa,sl=(rd.gauss(300,50),rd.gauss(140,10),rd.choice([0,50,110]))
            for day in (7,28):
                c.execute('INSERT INTO samples VALUES(?,?,?,?,?,?)',(i*2+int(day==28),ce,wa,sl,day,40+0.06*ce-0.1*wa+0.1*sl+day*.25+rd.gauss(0,2)))
        case('Create a publication-quality relationship figure; quantify association of each predictor with compressive_strength_mpa in SQLite samples; fit multivariable regression and check model assumptions. No group tests.')
    conn.commit();conn.close()
def run(t,mode):
    folder=q/mode;data=folder/'input';o=folder/(t+'out');w=folder/(t+'work')
    base=['--case',data/'case.json','--work',w,'--output',o]
    def go(cmd,args):
        r=subprocess.run([sys.executable,'-B',tool[t],cmd,*base,*args],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,encoding='utf-8',errors='replace',env={**os.environ,'PYTHONIOENCODING':'utf-8'})
        (folder/(t+cmd+'.log')).write_text(r.stdout,encoding='utf-8')
        print(mode,t,cmd,r.returncode,r.stdout[-260:],flush=True)
        assert r.returncode==0,r.stdout[-900:]
    if t=='s':
        extra={'groups':['--group-col','cultivar','--features','phenols,magnesium,proline,malic_acid,ash,color_intensity'],'reg':['--target-col','compressive_strength_mpa','--features','cement,water,slag,age_days']}.get(mode,[])
        go('run',extra)

def verify(q):
    for mode in ['groups','reg']:
        prepare(mode)
        run('s',mode)
        out=q/mode/'sout'
        result=read(out/'result.json')
        assert result['status'] in ('completed','success')
        with closing(sqlite3.connect(q/mode/'input/data.sqlite')) as db:
            ar=np.asarray(db.execute("SELECT * FROM samples ORDER BY id").fetchall(),dtype=float)

        dsa=read(out/'statistical_results.json')['datasets'][0]
        if mode=='groups':
            groups=dsa['group_comparisons']
            assert len(groups)==6
            assert sum(len(rec['posthoc_pairwise']) for rec in groups)==18
            p=next(rec for rec in groups if rec['target_col']=='proline')
            samples=[ar[ar[:,1]==i,4] for i in (1,2,3)]
            assert np.isclose(stats.f_oneway(*samples).statistic,p['statistic'],rtol=1e-5)
            missing=next(rec for rec in groups if rec['target_col']=='malic_acid')
            assert sum(missing['n_per_group'].values())==66
        else:
            reg=dsa['multiple_regression']
            X=np.column_stack([np.ones(len(ar)),ar[:,1:-1]])
            y=ar[:,-1]
            coeff=np.linalg.lstsq(X,y,rcond=None)[0]
            assert np.allclose(coeff,[v['estimate'] for v in reg['coefficients']],atol=1e-6)
            comp=reg['age_curvature_companion']
            folds=comp['out_of_fold_audit']
            assert len(folds)==5 and sum(f['n_validation'] for f in folds)==120
            assert not any(f['cluster_overlap'] for f in folds)
            assert comp['n_age_levels']==2 and abs(comp['delta_adj_r2'])<1e-6
            assert 'improves in-sample' not in result['summary']
            assert 'kg/m^3' not in result['summary']
            ci=comp['supported_age_contrast']['raw_age_contrast_ci_95_hc3']
            assert np.allclose(ci,np.asarray(reg['coefficients'][-1]['ci_95_hc3_reference'])*21,atol=1e-4)

        print("Independent checks passed:",mode)
if __name__=='__main__':
    with tempfile.TemporaryDirectory() as tmp:
        q=Path(tmp)
        verify(q)
