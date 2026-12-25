import ast
from local_helper.secretary import remember as r
src=open("tests/test_secretary_remembered.py").read()
P=lambda x:{"kind":"chat.fact","line":x,"values":[]}
for f in ast.parse(src).body:
    if isinstance(f,ast.FunctionDef) and f.name=="test_whose_and_what_two_lines_are_about":
        for a,b,w in ast.literal_eval(f.decorator_list[0].args[1]):
            for x,y in ((a,b),(b,a)):
                if r.apart(P(x),P(y))!=w: print("✗",x,"|",y,w,r._parted(x,[],[]),r._parted(y,[],[]))
    if isinstance(f,ast.FunctionDef) and f.name=="test_where_the_value_starts":
        for l,v,w in ast.literal_eval(f.decorator_list[0].args[1]):
            g=r._name(l, v and [{"value":a,"type":t} for a,t in v])
            if g!=w: print("✗",l,repr(g),w)
