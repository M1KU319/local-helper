import sys; sys.path.insert(0,"scripts")
import memory_eval as m
from local_helper.secretary import remember, memory
named = lambda line: {"kind": memory.FACT, "line": line, "values": [{"value": x, "type": "人物"} for x in sorted(m.NAMED) if x in line]}
from collections import Counter; c=Counter()
for name,talk,new,old,want,wrong in m.SWAPS:
    a,b=remember.whose(named(new),named(old),talk[-1]),named(old)
    how="问他" if a is None else "程序" if remember.apart(a,b) else "模型"
    c[(name,how)]+=1
    if how=="问他" or a["line"]!=new or how=="程序" and want!="另记" or how=="模型" and name in("别人的","别处的"): print(name,how,new,"|",a and a["line"],"|",old)
print(len(m.SWAPS),c)
