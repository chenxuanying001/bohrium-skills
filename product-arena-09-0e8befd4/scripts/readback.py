"""Optional independent parse with rdflib 7. No remote lookups."""
from pathlib import Path
import json,sys
from rdflib import Dataset,URIRef,RDF,Namespace
folder=Path(sys.argv[1])
data=Dataset()
data.parse(data=(folder/"claims.trig").read_text(encoding="utf8"),format="trig")
claims=json.loads((folder/"claims.json").read_text(encoding="utf8"))["claims"]
np=Namespace("http://www.nanopub.org/nschema#")
ex=Namespace("urn:folio:v1:")
assert claims
for c in claims:
    node=URIRef("urn:folio:"+c["uid"])
    head=data.graph(URIRef(str(node)+":head"))
    assert (node,RDF.type,np.Nanopublication) in head
    graphs=[]
    for rel in (np.hasAssertion,np.hasProvenance,np.hasPublicationInfo):
        ids=list(head.objects(node,rel))
        assert len(ids)==1
        graphs.append(data.graph(ids[0]))
    assert all(len(g) for g in graphs)
    assert len(set(x.identifier for x in graphs))==3
    assert list(map(str,graphs[0].objects(None,ex.polarity)))==[c["polarity"]]
    assert sorted(map(str,graphs[1].objects(None,ex.exact)))==sorted(x["quote"] for x in c["anchors"])
print("TriG readback passed",len(claims),"nanopublications",4*len(claims),"named graphs")
