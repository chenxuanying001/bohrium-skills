"""Exercise real PDF cells. Run with PyMuPDF from any directory."""
import json,sys,tempfile
from pathlib import Path
try:
    import pymupdf as fitz
except ImportError:
    import fitz

def sample(file, unit, marked):
    with fitz.open() as d:
        for i in range(2):
            pg=d.new_page(width=540,height=540)
            y=380 if i==0 else 75
            pg.insert_text((55,y-12),'Table 7 '+('(continued)' if i and marked else 'Timing'),fontsize=10)
            for j in range(5):
                pg.draw_line((200 if j==1 else 50,y+30*j),(470,y+30*j))
            for x in [50,200,335,470]:
                pg.draw_line((x,y+(30 if x==335 else 0)),(x,y+120))
            for x,dy,t in [(60,28,'Group'),(209,19,'Latency'),(209,49,'Base (ms)'),(345,49,'Test ('+(unit if i else 'ms')+')')]:
                pg.insert_text((x,y+dy),t,fontsize=10)
            for j in (0,1):
                for x,t in zip([60,209,345],['ABCD'[2*i+j],str(10+2*i+j),str(21+2*i+j)]):
                    pg.insert_text((x,y+79+30*j),t,fontsize=10)
        d.save(file)

def run(folder, strict=True):
    import preflight,structures_ocr
    caps=preflight.probe_environment()
    rows=[]
    for unit,marked in [('ms',True),('s',True),('ms',False)]:
        file=folder/f'p{len(rows)}.pdf'
        sample(file,unit,marked)
        tables,joined,_=structures_ocr.extract_tables_from_pdf(file,preflight.inspect_pdf(file,caps),folder,caps)
        rows.append(dict(unit=unit,continued=marked,parts=len(tables),data=[x['total_data_rows'] for x in joined]))
        assert len(tables)==2
        if strict and unit=='ms':
            assert len(joined)==1 and joined[0]['total_data_rows']==4
            st=joined[0]
            assert st['header_depth']==2 and 'Latency / Test (ms)' in st['markdown']
            real=[r for r in st['rows_with_provenance'] if not r['is_header']]
            assert [(r['page'],r['row_index_in_part']) for r in real]==[(1,2),(1,3),(2,2),(2,3)]
            assert [r['values'][2] for r in real]==['21','22','23','24']
        elif strict:
            assert not joined and any('header' in str(t['warnings']) for t in tables)
    print(json.dumps(rows))

if __name__=='__main__':
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
    with tempfile.TemporaryDirectory() as tmp:
        run(Path(tmp))
