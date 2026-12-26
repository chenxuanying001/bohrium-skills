"""Compare named graphs, metadata, qualified predicates and selectors. Offline RDFLib 7."""
from pathlib import Path
from collections import Counter
import json, sys
from urllib.parse import quote
from rdflib import Dataset, URIRef, RDF, RDFS, Namespace

np=Namespace("http://www.nanopub.org/nschema#")
ex=Namespace("urn:folio:v1:")
prov=Namespace("http://www.w3.org/ns/prov#")


def urn(name):
    return URIRef("urn:folio:"+quote(name,safe=":._-"))


def single(graph,node,predicate):
    values=list(graph.objects(node,predicate))
    if len(values)!=1:
        raise ValueError((node,predicate,len(values)))
    return values[0]


def verify(folder):
    doc=json.loads((folder/"claims.json").read_text(encoding="utf8"))
    data=Dataset()
    data.parse(data=(folder/"claims.trig").read_text(encoding="utf8"),format="trig")
    claims=doc["claims"]
    assert claims
    ids=set()
    for c in claims:
        paper=doc["papers"][c["paper"]]
        node=urn(c["uid"])
        head=data.graph(urn(c["uid"]+":head"))
        assert (node,RDF.type,np.Nanopublication) in head
        assertion,provenance,info=[data.graph(single(head,node,rel)) for rel in
                                   (np.hasAssertion,np.hasProvenance,np.hasPublicationInfo)]
        for graph in (head,assertion,provenance,info):
            assert len(graph)>0 and graph.identifier not in ids
            ids.add(graph.identifier)
        statement=urn(c["uid"]+":statement")
        pre="entity:"+paper["record_uid"]+":"
        assert single(assertion,statement,RDF.subject)==urn(pre+c["subject"])
        assert single(assertion,statement,RDF.predicate)==urn("relation:"+c["predicate"])
        assert single(assertion,statement,RDF.object)==urn(pre+c["object"])
        for field in ("text","polarity","condition","modality","value","unit","comparator","population","time"):
            if c.get(field) is not None:
                assert str(single(assertion,statement,ex[field]))==str(c[field])
        source=single(provenance,assertion.identifier,prov.wasDerivedFrom)
        assert source==urn("source:"+paper["record_uid"])
        assert str(single(info,node,ex.sourceSha256))==paper["digest"]
        for field in ("title","year","version","authors","doi","file","source_id"):
            if paper.get(field):
                assert str(single(provenance,source,ex[field]))==str(paper[field])
        for field,rel in (("support",ex.evidenceType),("basis",ex.justification),("confidence",ex.confidence)):
            assert str(single(provenance,assertion.identifier,rel))==c[field]
        authors=paper.get("authors") or []
        expected_names=authors if isinstance(authors,list) else [authors]
        actual_names=sorted((int(single(provenance,n,ex.position)),str(single(provenance,n,RDFS.label)))
                            for n in provenance.objects(source,ex.author))
        assert actual_names==list(enumerate(map(str,expected_names),1))
        assert str(single(provenance,source,ex.sourceSha256))==paper["digest"]
        focus=c.get("comparison_focus")
        for i,pin in enumerate(c["anchors"]):
            sel=urn(c["uid"]+":e"+str(i+1))
            assert (assertion.identifier,ex.selector,sel) in provenance
            assert single(provenance,sel,prov.wasDerivedFrom)==source
            assert str(single(provenance,sel,ex.sourceSha256))==pin["source_sha256"]
            assert str(single(provenance,sel,ex.part))==pin["id"]
            assert str(single(provenance,sel,ex.exact))==pin["quote"]
            for field in ("source_id","paragraph_id"):
                if pin.get(field):
                    assert str(single(provenance,sel,ex[field]))==pin[field]
            points=list(provenance.objects(sel,ex.comparisonFocus))
            if focus and focus["anchor_index"]==i:
                assert len(points)==1 and focus["id"]==pin["id"]
                assert pin["start"]<=focus["start"]<focus["end"]<=pin["end"]
                assert pin["quote"][focus["start"]-pin["start"]:focus["end"]-pin["start"]]==focus["quote"]
                for k,prop in (("start",ex.start),("end",ex.end),("quote",ex.exact)):
                    assert str(single(provenance,points[0],prop))==str(focus[k])
            else:
                assert not points
        for subject,link,text,rows in (
            (assertion.identifier,ex.selector,ex.exact,c["anchors"]),
            (source,ex.metadataSelector,ex.metadataText,paper["metadata_anchors"])):
            def actual(pin):
                return tuple(str(single(provenance,pin,f)) for f in
                             (ex.part,ex.file,ex.location,ex.start,ex.end,text))
            read=Counter(actual(sel) for sel in provenance.objects(subject,link))
            expected=Counter((r["id"],r["file"],json.dumps(r["loc"],ensure_ascii=False,sort_keys=True),
                              str(r["start"]),str(r["end"]),r["quote"]) for r in rows)
            assert read==expected,(node,read,expected)
    populated={g.identifier for g in data.graphs() if len(g)}
    assert populated==ids
    print("TriG readback passed",len(claims),"nanopublications",len(ids),"named graphs")


if __name__=="__main__":
    verify(Path(sys.argv[1]))
