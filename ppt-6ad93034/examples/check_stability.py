"""Create editable slides, update a point and exercise unsafe or ambiguous edits offline."""
import sys,json,io,tempfile
from pathlib import Path
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.util import Inches,Pt
from openpyxl import load_workbook

def sample(duplicate=False):
    prs=Presentation()
    slide=prs.slides.add_slide(prs.slide_layouts[5])
    slide.shapes.title.text='Mean response by time point'
    data=CategoryChartData()
    data.categories=['Baseline','Week 2','Week 2' if duplicate else 'Week 4']
    data.add_series('Control',(2.5,3.1,3.6))
    data.add_series('Control' if duplicate else 'Treatment',(2.5,3.3,4.5))
    chart=slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED,Inches(.8),Inches(1.7),Inches(8.2),Inches(4.4),data).chart
    chart.has_legend=True
    caption=slide.shapes.add_textbox(Inches(.9),Inches(6.4),Inches(8),Inches(.6))
    caption.text='Synthetic paired time points. Source: illustrative workbook, rows 2–4.'
    caption.text_frame.paragraphs[0].font.size=Pt(14)
    slide.notes_slide.notes_text_frame.text='Compare the two trajectories. Synthetic editable chart for review.'
    return prs,slide,chart.part

def run(folder,strict=True):
    from deck_editor import _apply_native_chart_updates as apply
    tested={}
    for case in ('duplicate_series','duplicate_category','conflicting_selectors','stale_workbook','formula','nan','partial_batch','outside_range','ok'):
        deck,slide,part=sample(case.startswith('duplicate'))
        op=dict(series='Treatment',category='Week 2',expected_old_value=3.3,new_value=3.7)
        ops=[op]
        if case=='duplicate_series': op.update(series='Control',category='Baseline',expected_old_value=2.5)
        if case=='duplicate_category': op.update(series='Control',series_index=1)
        if case=='conflicting_selectors': op.update(point_index=1,category='Week 4')
        if case=='partial_batch': ops.append(dict(series='Control',category='absent',new_value=9))
        if case=='nan': op.update(new_value='NaN')
        book=part.chart_workbook.xlsx_part
        if case in ('stale_workbook','formula'):
            wb=load_workbook(io.BytesIO(book.blob))
            wb.active['C3']='=1+2.3' if case=='formula' else 8
            stream=io.BytesIO()
            wb.save(stream)
            book._blob=stream.getvalue()
        if case=='outside_range':
            elem=part._element.xpath(".//*[local-name()='ser']")[1]
            elem.xpath(".//*[local-name()='val']//*[local-name()='f']")[0].text="Sheet1!$C$2:$C$2"
        before=(part.blob,book.blob)
        try:
            log=apply(slide,ops)
        except (ValueError,RuntimeError,OverflowError):
            tested[case]='rejected' if (part.blob,book.blob)==before else 'changed_on_error'
        else:
            tested[case]='accepted'
            if case=='ok':
                name=folder/'chart-review.pptx'
                deck.save(name)
                prs=Presentation(name)
                saved=next(x.chart for x in prs.slides[0].shapes if x.has_chart)
                ws=load_workbook(io.BytesIO(saved.part.chart_workbook.xlsx_part.blob)).active
                assert tuple(saved.series[1].values)==(2.5,3.7,4.5) and ws['C3'].value==3.7
                assert tuple(saved.series[0].values)==(2.5,3.1,3.6) and ws['B3'].value==3.1
                assert log[0]['workbook_synced']
    if strict:
        from figure_pipeline import replot_chart
        source=json.loads((Path(__file__).parent/'minimal_build_spec.json').read_text(encoding='utf8'))['figures'][0]
        source['y_lim']=[80,100]
        report=replot_chart(source,folder/'zero.png')
        assert report['value_axis']['rendered']==[0.0,100.0]
        custom=replot_chart(dict(source,preserve_axis_limits=True),folder/'zoom.png')
        assert custom['value_axis']['rendered']==[80.0,100.0] and custom['value_axis']['warning']
        trend=replot_chart(dict(source,chart_type='line_trend'),folder/'trend.png')
        assert trend['value_axis']['rendered']==[80.0,100.0]
        print('Axis checks: zero baseline, marked exception, non-bar limits.')
    print(json.dumps(tested))
    if strict:
        assert tested.pop('ok')=='accepted' and set(tested.values())=={'rejected'}
if __name__=='__main__':
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
    with tempfile.TemporaryDirectory() as tmp: run(Path(tmp))
