"""Compare named graphs, metadata, qualified predicates and selectors. Offline RDFLib 7."""
from pathlib import Path
from collections import Counter
import json, sys
from urllib.parse import quote
from rdflib import Dataset, URIRef, RDF, Namespace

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
