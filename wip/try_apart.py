from local_helper.secretary import remember as r, plain as p
F=lambda line,*names,values=True: {"kind":"chat.fact","line":line,"values":[{"value":n,"type":"人物"} for n in names] if values else None}
T=[("爸爸的手机是 077","手机是 066",True),("公司 WiFi 密码是 x1","WiFi 密码是 y2",True),("眼镜店约在周五","牙医约在周三",True),("备用钥匙在姐姐那儿","备用钥匙在抽屉里",False),
("妈妈对花生过敏","对花生过敏",False),("妈妈对花粉过敏","对花生过敏",True),("老婆的生日是 8 月 2 日","生日是 3 月 9 日",True),("住在利兹","住在布里斯托",False),
("车停在 C4","车停在 B2",False),("我的车停在 C4","车停在 B2",False),("自行车停在 A1","车停在 B2",True),("在国贸上班","公司在望京",False),("现在的老板是李总","老板叫王总",False),
("房东换成老周了","房东是老李",False),("楼下那家的房东电话是 1","房东的电话是 2",True),("我妈的车停在 B2","车停在 C4",True),("我姐对虾过敏","姐姐对花生过敏",False),
("母亲的电话是 1","妈妈的电话是 2",False),("老徐的女儿叫糖糖","老徐叫徐建国",True),("车子停在 C4","车停在 B2",False),("my sister is allergic to shrimp","my sister is allergic to peanuts",False),
("my phone number is 077","my mum's phone number is 066",True),("allergic to shrimp","my sister is allergic to peanuts",True),("体检在周五","体检是周三",False),("猫叫咪咪","狗叫旺财",True),("新手机号是 077","手机号是 066",False),
("妈妈生日是 3 月 9 日","生日是 3 月 9 日",False),("表姐住在利兹","姐姐住在布里斯托",True),("现在住在利兹","住在布里斯托",False),("妈妈住在河边街","住在港口路",True),("老徐搬到河边街了","住在港口路",True)]
for a,b,w in T:
    g=r.apart(F(a),F(b))
    if g!=w: print("✗ ",a,"|",b,g, r._parted(a,[],[]), r._parted(b,[],[]))
print(r.apart(F("佟芷兮对虾过敏",values=False),F("佟芷兮对花生过敏","佟芷兮")), r.apart(F("芷兮对虾过敏","芷兮"),F("佟芷兮对花生过敏","佟芷兮")), r.apart(F("苏念安对虾过敏","苏念安"),F("佟芷兮对花生过敏","佟芷兮")))
for x,w in {"我妈住在河边街":"妈","她对虾过敏":"她","我现在住利兹":"","把车停到 C4":"车","昨天我妈住院了":"妈","医生说我对青霉素过敏":"","我车停在 C4 了":"车","我们公司在望京":"公司","my sister is allergic to nuts":"sister","I'm allergic to nuts":"","I have a cat":"","以后我都住利兹":"","5 月 3 号生日":"","新手机号是 077":"","老徐搬到河边街了":"老徐","现在车停 C4":"车","我的猫叫咪咪":"猫","我对虾也过敏":"","对虾过敏":"","我老家在成都":"老家","Priya 对虾过敏":"priya","我自己住":"","不过我对虾过敏":"","不过敏了":""}.items():
    if r.led(x)!=w: print("✗ ",repr(r.led(x)), x)
