from local_helper.secretary import remember as r, plain as p
sec=""
for l in open("tests/remembered.txt"):
    l=l.strip()
    if l.startswith("## "): sec=l[3:12]
    elif l and not l.startswith("#") and "｜" in l and not sec.startswith(("改正","看不出","撤销","不动")):
        x=[y.strip() for y in l.split("｜")]
        class N: pass
        me=N(); me.text=x[0]; me._names=lambda:set()
        out=r.Hear._in_his_words(me,[{"kind":"chat.fact","line":p.undated(x[1]),"values":[]}])
        if out[0]["line"]!=p.undated(x[1]): print(sec,"|",x[0],"|",x[1],"→",out[0]["line"])
