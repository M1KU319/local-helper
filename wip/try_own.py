import sys
from types import SimpleNamespace as N
from local_helper.secretary import remember as r, memory
PEOPLE=("佟芷兮","苏念安","王芳","王方","小王","叶有才","Anna")
def own(text, line):
    me=N(text=text,_names=lambda:{*PEOPLE})
    it={"kind":memory.FACT,"line":line,"values":[{"value":p,"type":"人物"} for p in PEOPLE if p in line]}
    return r.Hear._in_his_words(me,[it])[0]["line"]
sec=None
for l in open("tests/remembered.txt"):
    l=l.strip()
    if l.startswith("## "): sec=l[3:]
    elif l and not l.startswith("#") and sec.startswith(("改正","看不出")):
        x=[y.strip() for y in l.split("｜")]
        got=own(x[1],x[2])
        if got!=x[2]: print(sec[:3],"|",x[1],"|",x[2],"→",got)
