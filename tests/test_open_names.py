"""公开名字的大名单（open_names.py）：国家、城市、机关、部门、亲属称呼、药名不换；和它们写法相近的私人名字照换。例子是编的。"""

import pytest

from local_helper import open_names
from local_helper.public_names import CN_LATIN, NAMES, PEOPLE_TOO, PINYIN_PLAIN
from local_helper.pseudonym import CODE_RE, PUBLIC_KEYS, Codebook, Dictionary, Pseudonymizer, key, normalize, open_name, plain_name
from local_helper.secretary.names import below_city


def code(text, entities=(), dictionary=None, seen=()):
    p = Pseudonymizer(Codebook(), dictionary or Dictionary(), 1, entities, seen)
    text = p.final_check(p.apply(text))
    return CODE_RE.sub("#", p.settle([text], p.spots([text]), set())[0])        # 和平常的词同形的英文名：每一处都当人名


@pytest.mark.parametrize("text, entities", [
    ("去波兰、尼日利亚要签证，UAE 和沙特免签", [("地点", "波兰"), ("地点", "尼日利亚"), ("地点", "UAE"), ("地点", "沙特")]),
    ("Visa needed for Poland, Côte d'Ivoire and Czech Republic", [("地点", "Poland"), ("地点", "Côte d'Ivoire"), ("地点", "Czech Republic")]),
    ("Flights: Chengdu, Xi'an, Urumqi; factory in Shaanxi and Inner Mongolia",
     [("地点", n) for n in ("Chengdu", "Xi'an", "Urumqi", "Shaanxi", "Inner Mongolia")]),
    ("Born in Shaoxing, Zhejiang, China", [("地点", "Shaoxing, Zhejiang, China")]),
    ("Trains to Stoke-on-Trent, Preston and Newcastle upon Tyne", [("地点", "Stoke-on-Trent"), ("地点", "Preston"), ("地点", "Newcastle upon Tyne")]),
    ("经多哈飞 Kraków，再去加州和 Queensland", [("地点", "多哈"), ("地点", "Kraków"), ("地点", "加州"), ("地点", "Queensland")]),
    ("护照去杭州市公安局，落户问浙江省人民政府，学历找广东省教育厅", [("机构", "杭州市公安局"), ("机构", "浙江省人民政府"), ("机构", "广东省教育厅")]),
    ("社保问深圳市人力资源和社会保障局", [("机构", "深圳市人力资源和社会保障局")]),
    ("Leeds City Council, Kent County Council and Greater Manchester Police", [("机构", "Leeds City Council"), ("机构", "Kent County Council"), ("机构", "Greater Manchester Police")]),
    ("找中国驻英国大使馆，或者 British Embassy Beijing", [("机构", "中国驻英国大使馆"), ("机构", "British Embassy Beijing")]),
    ("护照丢了找中国驻英国大使馆，还是找派出所，或者市公安局", [("机构", "使馆"), ("机构", "派出所"), ("机构", "市公安局"), ("机构", "中国驻英国大使馆")]),     # 光是叫法的不是名字
    ("安大略省、不列颠哥伦比亚省和慕尼黑市都能办", [("地点", "安大略省"), ("地点", "不列颠哥伦比亚省"), ("地点", "慕尼黑市")]),
    ("Blue badges in Kent and Surrey go through the council", [("地点", "Kent"), ("地点", "Surrey"), ("机构", "council")]),
    ("Tell DWP, UKVI and Companies House; complain to Ofgem or the ICO", [("机构", n) for n in ("DWP", "UKVI", "Companies House", "Ofgem", "ICO")]),
    ("在国家移民管理局、学信网、交管12123 上查，美国的交给 USCIS", [("机构", n) for n in ("国家移民管理局", "学信网", "交管12123", "USCIS")]),
    ("Father: retired. Her mother and husband live nearby", [("人物", "Father"), ("人物", "mother"), ("人物", "Her mother"), ("人物", "husband")]),
    ("吃了奥希替尼、阿托伐他汀钙片 20mg 和 omeprazole 20 mg", [("其他", "奥希替尼"), ("其他", "阿托伐他汀钙片 20mg"), ("项目", "omeprazole")]),
    ("波兰签证和 UKVI account 都办好了", [("其他", "波兰签证"), ("账号", "Poland visa"), ("其他", "UKVI account")]),          # 列成项目、机构的照换：test_pseudonym.py
])
def test_left_alone(text, entities):
    assert code(text, entities) == normalize(text)


@pytest.mark.parametrize("text, entities, out", [
    ("Lin Yi booked Linyi", [("人物", "Lin Yi"), ("地点", "Linyi")], "# booked #"),                    # 他的名字连着写就是它：照换
    ("Victoria drives, Chester pays", [("人物", "Victoria"), ("人物", "Chester")], "# drives, # pays"),
    ("去西湖区税务局、桐庐县公安局", [("机构", "西湖区税务局"), ("机构", "桐庐县公安局")], "去#、#"),
    ("Stockport Council called", [("机构", "Stockport Council")], "# called"),
    ("Poland Street Dental 的预约", [("机构", "Poland Street Dental")], "# 的预约"),
    ("「使馆」群里说：丢了护照找中国驻英国大使馆", [("账号", "使馆"), ("机构", "中国驻英国大使馆")], "「#」群里说:丢了护照找中国驻英国大#"),     # 群名是公开名字的一截：公开的名单压不过列出来的
    ("玉林说这周在广西玉林出差", [("人物", "玉林"), ("地点", "广西玉林")], "#说这周在广西#出差"),                    # 认得的人压过名单
    ("Kent rang about the keys", [("人物", "Kent")], "# rang about the keys"),
    ("去桥头派出所，问瓶窑镇政府", [("机构", "桥头派出所"), ("机构", "瓶窑镇政府")], "去#,问#"),
    ("Father Brendan has the key", [("人物", "Father Brendan")], "# has the key"),
    ("王波兰说他到了", [("人物", "王波兰")], "#说他到了"),
    ("登录名 weifang", [("账号", "weifang")], "登录名 #"),
    ("住在 14 Alder Lane, Leicester", [("地址", "14 Alder Lane, Leicester")], "住在 #, Leicester"),
    ("寄到 14 Alder Lane, Preston", [("地址", "14 Alder Lane, Preston")], "寄到 #, Preston"),
    ("寄给 Victoria, 14 Alder Lane, Leeds", [("地址", "Victoria, 14 Alder Lane, Leeds")], "寄给 #, Leeds"),     # 打头的是收件人
])
def test_private_ones_are_still_coded(text, entities, out):
    assert code(text, entities) == out


def test_drugs_listed_as_people():
    """一页药名，Qwen 偶尔全列成人物：不换。"""
    text = "With food: naproxen, metformin 500mg, doxycycline. Ask Sabine."
    assert code(text, [("人物", x) for x in ("naproxen", "metformin", "doxycycline", "Sabine")]) == text.replace("Sabine", "#")


def test_dictionary_comes_first():
    """词典里写了的照换，大名单里有也换。"""
    d = Dictionary([("人物", ["Georgia"]), ("机构", ["Companies House"])])
    assert code("Georgia went to Companies House", [("地点", "Georgia")], d) == "# went to #"


def test_same_spelling_as_a_person():
    """和人名同一个写法的地名：没说是什么（屏幕上认出的）就换；这一轮列成了地点、没列成人物的，按地点看。"""
    assert not open_name("Georgia") and open_name("Georgia", "地点") and not open_name("Georgia", "人物") and not open_name("Georgia", "公司")
    assert code("Georgia is closed", (), seen=["Georgia"]) == "# is closed"
    assert code("Georgia is closed", [("地点", "Georgia")], seen=["Georgia"]) == "Georgia is closed"
    assert code("Georgia is closed", [("地点", "Georgia"), ("人物", "Georgia")], seen=["Georgia"]) == "# is closed"
    assert plain_name("Georgia") and not plain_name("Poland") and not plain_name("杭州市公安局") and plain_name("西湖区税务局")


@pytest.mark.parametrize("place", ["杭州", "杭州市", "浙江省杭州市", "长沙", "朝阳市"])
def test_offices_are_the_other_side_of_below_city(place):
    """同一个机关的叫法：公开的地方的是公开，前面是县区的是隐私，两边不会都认。"""
    for tail in ("公安局", "税务局", "人民政府", "教育局"):
        assert open_names.office(place + tail) and not below_city(place + tail)
        for below in ("西湖区", "昆山市", "桐庐县"):
            assert not open_names.office(below + tail) and below_city(below + tail) == "机构"
    assert below_city("杭州市公安局西湖区分局") == "机构" and not open_names.office("杭州市公安局西湖区分局")
    assert not open_names.office("朝阳公安局")                   # 朝阳市、北京朝阳区：分不出


@pytest.mark.parametrize("name", ["April", "Sabine", "Tanvir", "Ranavir", "Son", "Sonny", "Ma Li", "An Yang", "Li Ma", "Ico", "Motherwell", "王西林", "卡斯特罗", "伊丽莎贝特", "北京路",
                                  "杭州第二中学", "Leeds Road", "Reading Council", "Preston Dental", "Georgia Smith"])
def test_near_misses(name):
    for cat in ("", "人物", "公司", "机构", "地点"):
        assert not open_name(name, cat), cat


def test_lists_hold_together():
    """名单自己对得上：同形的地名都在大名单里、不在老名单里；生成的地区文件中英文都有；拼音没有算错的。"""
    known = open_names.PLACES
    assert not [n for n in PEOPLE_TOO if open_names.plain(n) not in known or key(n) in PUBLIC_KEYS and n in NAMES]
    assert len(open_names.REGIONS) > 500 and {"波兰", "Poland", "Turkey", "UK"} <= set(open_names.REGIONS)
    assert set(PINYIN_PLAIN) <= set(open_names._CN) and set(CN_LATIN) <= set(open_names._CN)
    for zh, latin in {"重庆": "Chongqing", "长治": "Changzhi", "朝阳": "Chaoyang", "西安": "Xi'an", "漯河": "Luohe", "蚌埠": "Bengbu", "台州": "Taizhou", "六安": "Lu'an"}.items():
        assert open_names.place(latin), zh
