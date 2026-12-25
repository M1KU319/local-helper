from datetime import date
from test_secretary_remembered import rows, pick, nums
from local_helper.secretary import plain as p, remember as r
for text, line, *cut in rows("记一下"):
    some=p.parts(text); want=nums(cut[0]) if cut else pick(text,line)
    got=p.opened(p.joined(text,some,want))
    if not p.to_note(text): print("不问 ",text)
    if got!=p.undated(line): print("字   ",text,"|",line,"|",got)
    it={"kind":"chat.fact","line":p.undated(line),"values":None}
    class N: pass
    me=N(); me.text=text; me._names=lambda:set()
    out=r.Hear._in_his_words(me,[it])
    if [x["line"] for x in out]!=[p.undated(line)]: print("他的 ",text,"|",p.undated(line),"|",[x["line"] for x in out])
