import ast
from local_helper.secretary import remember as r, plain as p
src=open("tests/test_secretary_remembered.py").read()
for f in ast.parse(src).body:
    if isinstance(f,ast.FunctionDef) and f.name=="test_what_got_lost_is_taken_from_his_own_words":
        for text,heard,want in ast.literal_eval(f.decorator_list[0].args[1]):
            class N: pass
            me=N(); me.text=text; me._names=lambda:set()
            out=r.Hear._in_his_words(me,[{"kind":"chat.fact","line":heard,"values":[]}])
            if [x["line"] for x in out]!=[want]: print("✗",text,heard,want,out)
