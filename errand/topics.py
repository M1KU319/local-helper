"""他的一件私事说的是哪一类，一格问的是哪一类。gate.py 用。只认字，不叫模型。

TOPICS 一张表两边用：左边认他的那一条在说什么，右边认这一格在问什么。两边有一类对得上，才算进对了地方；对不上、哪一边认不出，关卡停下来问他。
右边认错一次，就是不问直接写进去：只写专门问这一类的说法。

  asks(*where)                  一格的名字、组名、提示（各是一段）问的是哪几类
  titled(head, cells)           一页的大标题是不是表上平常的一页：每个字都认得，或者整句在问他
  promo(label)                  勾选的一项只是收推广的消息、把资料给别的公司做推广：去掉不用问
  tells(line, value, section)   记着的一条里，说到这个值的那一小句是哪几类；那一小句认不出看整条，再认不出看它分在哪一节
  about(text)                   一句话说的是哪几类
  grave(text)                   他这次说的一句里，健康、钱、身份、案底、信仰这几类里的哪几类
  shares(where, text)           格子的名字整个在那句话里，或者有一个实词也在（「鞋码」←「鞋码 42」；「税号填 GB123」）
  points(label, clause)         他这一小句叫写在这一格（「座位偏好写我有哮喘」）
  pointed(label, clause)        他这一小句只是在指这一格（「座位偏好那一栏，」）
  same_one(line, clause)        他这一小句说的，是记着的那一条里的那个人、那件事（「推荐人写我妈」←「妈妈叫王芳」）
  traces(text, line, inside)    一段字里带着这一条里的东西：整个就在那一条里；或者那一条里不寻常的一截（四个字以上、病名和案底这样的字、少见的词、长数）、同一个日期在这段字里
  same_matter(where, said)      他这一句说的，是不是这一格问的那件事（MATTER）：是、否的回答引的话要对得上
  plainly(rest, where)          他那一小句去掉了值，剩下的只有不添意思的字和这一格的名字
号码不在这里，gate.strays 管。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable

import sides
import whose
from cells import BORN, NAME_EN, NAME_ZH, THING_NAME_EN, THING_NAME_ZH, WHO_EN, WHO_ZH, plain
from orders import CLAUSE, evened, flat

KIN = (rf"{whose.KIN}|{whose._ROLE}|{whose._ROLE_EN}\b|爸|妈|爹|娘|对象|前[妻夫]|[女男]友|小孩|舅|姑|姨|叔|伯|婶|[表堂][哥弟姐妹]|侄[子女]|外甥|孙[子女]|上司|导师|老师|联系人"
       r"|\b(?:children|kids?|niece|nephew|grand(?:pa|ma|son|daughter|child)|supervisor|tutor)\b")
_ABOUT = r"经历|履历|简历|(?:自我|个人|本人)(?:介绍|简介|评价|陈述)|(?:work|professional|previous|relevant|teaching|employment) experience|\bbio(?:graphy)?\b|about yourself|personal statement|\bcv\b|\bresume\b"      # 讲讲自己的一格：名字、单位、学历、爱好都可以写，健康、钱这些不行
# 问一个人是谁：名字，或者只写着是哪个人（「紧急联系人」「Next of kin」）。公司、项目、团队、宠物、路名这些叫什么，不是（cells.py 的 THING_NAME，加上下面几样）
_PERSON = rf"{NAME_ZH.pattern}|{WHO_ZH.pattern}|{NAME_EN.pattern}|{WHO_EN.pattern}"
_THINGS = re.compile(rf"{THING_NAME_ZH.pattern}|{THING_NAME_EN.pattern}"
                     r"|(?:班级|小组|分组|街道|道路|小区|楼盘|乐队|社团|协会|组织|机构|平台|系统|程序|软件|套餐|线路|景点|剧本|书|剧|片|曲|歌|菜|品|药|料|车|船|站|港|库|表|栏|标签|作品|奖项|证书|专业|岗位|职位|房型|场地|地点|城市|国家|作物|物品)的?(?:名字|名称|全名|名)"
                     r"|\b(?:street|road|building|room|class|band|book|film|song|app|system|programme|program|package|plan|route|venue|award|certificate|job|role|street|place|label|code|variable|model|item|service|store|branch|department|party|family pet|child care|parent company)(?:'s)? names?\b"
                     r"|\bnames? of (?:(?:the|your|a|an|this) )*(?:\w+ )?(?:project|organi[sz]ation|company|school|team|event|building|street|course|product|hotel|pet|venue|programme|service|party|shop|book|app)\b", re.I)


# 一类：他的话里这样说的，格子上这样问的。左边宁可多认；右边只写认得出是专门问这一类的写法，一个字在别的格子名里也常见的（要求、特殊、餐厅、party、conditions），前后的字一起写上
TOPICS: dict[str, tuple[re.Pattern, re.Pattern]] = {k: (re.compile(a, re.I), re.compile(b, re.I)) for k, (a, b) in {
    "名字": (r"姓名|名字|我叫|(?:^|[\s，,；;。])叫(?![车醒停号做]|外卖)|真名|本人|本名|曾用名|英文名|中文名|拼音|\bnames?\b|\bcalled\b", rf"{_PERSON}|{_ABOUT}|拼音|称呼|昵称|用户名|(?:发票)?抬头|nickname|username|display name|签名|签字|signature|\binitials\b"),
    "生日": (r"生日|出生|[年月日\d]\s*生(?![活产病意])|(?<!\d)\d{6}(?:19|20)\d{9}[\dxX]|岁|年龄|属[鼠牛虎兔龙蛇马羊猴鸡狗猪]|\bborn\b|birth|\baged?\b|years old",
           rf"{BORN.pattern}|年龄(?!限制|要求)|岁数|几岁|周岁|^(?:your |current |exact |child's )?age$|\bage (?:group|range|at|in|on|of (?:applicant|child))|how old\b"),
    "住址": (r"(?<!入)住(?!院)|出?生[于在]|住址|地址|家在|搬[到去进]|小区|户籍|户口|籍贯|老家|家乡|房子|邮编|\b(?:lives?|living|moved|resid\w*)\b|\baddress\b|\bhome\b|post ?code|hometown",
           r"住址|住所|住在?哪|居住(?:[地国省市区]|城市)|[常现]住|现居|家住|哪里人|老家|家乡|出生[地国城省]|户籍|户口(?!本)|籍贯|门牌|邮编|邮政编码|所在(?:地|小区|街道|区(?!域|间))|^(?:小区|街道|单元)(?:名称?|号)?$|楼号|楼栋|几(?:栋|号楼|楼|单元)|单元号|^房号$|室号"
           r"|(?<![一-鿿])地址(?!簿)|(?:您|你|本人|个人|家庭|家[里中]?|居住|账单|通[讯信]|联系|邮寄|收货|收件|寄送|配送|送货|送[到达]|寄[到往]|上门|详细|常用|永久|当前|目前|现在|完整|具体|国内|国外|境外|[中英]文)的?(?:详细)?地址|邮寄(?!方式|费)|寄[到往送给]|送[到达]哪|送货(?!方式|时|日|费)|配送(?:地|到)|收货地|(?:上门|服务|安装|接送|上车|取件|出发)(?:服务)?(?:地[点址]?|位置)|从?哪里?(?:出发|上车)"
           r"|^address\b(?! (?:book|label))|\b(?:home|your|current|permanent|residential|postal|mailing|delivery|shipping|billing|correspondence|full|previous|uk|street|contact|present|registered|overseas)\W+address\b(?! (?:book|label))|address line|post ?code(?! lottery)|postal code|\bzip code\b|^zip$|\bwhere (?:do|are) you (?:currently |now )?liv(?:e|ing)\b"
           r"|^(?:town|street|suburb|county)$|\b(?:house|flat|apartment|building) (?:number|name|no)\b|(?:city|country|place|town|county|state) of (?:residence|birth)\b|pick-?up (?:point|location|address|from)|deliver(?:y location|ed? to)|post(?:ed)? ?to\b|residen(?:ce(?! (?:permit|status))|tial)|home (?:town|city)|hometown|\bline ?\d\b"),
    "城市": (r"(?!)",                                                       # 住址里只取一个地名（tells）：问哪个城市、哪一片的格子也可以写
           r"城市|地点|位置(?!偏好)|区域(?!代码)|地区|区县|辖区|商圈|附近|就近|出发地|上车|自提|取件|哪里?(?:出发|上车|走)|\bcity\b|\btown\b|location|\bdistrict\b|\bborough\b|\barea\b(?! code)|\bregion\b|neighbou?rhood|nearest|pick-?up|depart(?:ure|ing|s)? (?:from|city|point|airport|station)|where\b.*\b(?:live|stay)"),
    "联系的号": (r"电话|手机|座机|固话|邮箱|邮件|微信|(?<![a-z])qq(?![a-z])|微博|账号|@|phone|mobile|e-?mail|wechat|whatsapp|telegram",
             r"电话(?!卡|亭)|手机(?!型号|品牌|壳|系统|卡|配件)|座机|联系(?:方式|号码|信息|途径)|怎么联系|如何联系|用户名|username|邮箱|邮件(?!主题|标题|内容|正文)|微信(?!群|支付|公众号|小程序)|(?<![a-z])qq(?![a-z群])|账号"
             r"|phone(?! (?:model|brand|case|type|system))|\bmobile\b(?! (?:app|model|network))|\btel\b|contact (?:number|details?|info\w*|no\b)|(?:how|way) .{0,12}contact|e-?mail(?! (?:subject|title|template|body|content))|wechat|whatsapp|telegram"),
    "车": (r"车牌|开(?:一[辆台部]|着|的是).{0,8}|开车|有车|自驾|number plate|registration|\bdriv(?:e|ing)\b", r"车牌|车辆(?!类型|型号)|自驾|停车|开车|交通(?:方式|工具)|vehicle(?! (?:type|class|model))|number plate|licen[cs]e plate|registration (?:number|plate|mark)|\bparking\b|\bcar (?:reg\w*|details|plate)"),
    "证件": (r"护照|身份证|驾照|驾驶证|通行证|居留[证卡]|证件|社保|税号|台胞证|回乡证|passport|licen[cs]e|\bID\b|identity|residence permit|national insurance",
           r"护照(?!夹|套)|证件|身份证|通行证|居留[证卡]|驾照(?!培训|考试)|驾驶证|社保|税号|签发|^(?:有效期[至到]?|到期(?:日|日期|时间)?)$|passport|travel document|document (?:number|type|no\b)|identity (?:document|card|number|type|proof)|proof of identity|national identity|\bID (?:number|card|type|no\b|document)|\bID\W*$|driving licen[cs]e|residence permit|(?:national )?insurance number|^(?:expir(?:y|ation)(?: date)?|valid until)$|date of expiry|\b(?:document|licen[cs]e|id|visa|permit|card).{0,12}expir|\bissu(?:ed\b|e date|ing (?:country|authority|office))|(?:date|place) of issue"),
    "国籍": (r"国籍|(?<![外出回])国人|入籍|公民|nationalit|citizen", r"国籍|公民(?!意识|馆|课)|nationalit|citizenship|^国家(?:或地区|/地区)?$"),
    "签证": (r"签证|居留|永居|绿卡|visa|immigra|permit|settled", r"签证(?!中心|费)|居留|在留|永居|visa(?! (?:centre|center|fee|card))|immigration|leave to remain|residence (?:permit|status)|right to work"),
    "入境记录": (rf"{sides.GRAVE['入境'].pattern}|入籍|永居|绿卡|移民(?!局|公司|中介)|难民|庇护|居留身份|黑户|settled status|immigra|refugee|asylum|citizenship",
             r"拒签|被拒|拒绝(?:入境|签发)|逾期(?:滞留|居留|停留|未离)|滞留|驱逐|遣返|遣送|(?:签证|出入境|入境|出境|移民)(?:的)?(?:记录|历史|经历|违规)|(?:居留|移民|签证|在留)(?:资格)?(?:身份|状态|情况)|身份(?:状态|类别)?为?(?:难民|永居)|难民|庇护"
             r"|(?:visa|entry|immigration) (?:refus|den|histor|record|problem|violation|status|application history)\w*|refused (?:a |an )?(?:visa|entry)|refused.{0,20}\bvisa|overstay|deport|removed from|settled status|leave to remain|residence status|refugee|asylum"),
    "行程": (r"出发|启程|抵达|到达|返程|回程|回国|航班|机票|车票|高铁|火车|行程|出行|酒店|住宿|入住|退房|旅行|旅游|度假|出差|去过|到过|出过国|入境|出境|\b(?:arriv|depart|leaving|flights?|trips?|itinerary|hotels?|holiday|travell?|visited|been to)",
           r"入境|出境|离境|出发|启程|抵达|到达|到店|返程|返回|回程|行程|出行|旅行|旅游|来访|目的地|去过|到过|住宿|入住|退房|航班|逗留|停留|哪[天日][到来走去]|几[号点][到来走去]|目的(?!性)|国家|\barriv|\bdepart(?!ment)|\btravel|\btrips?\b|\bstay\b|\bvisit(?!or number)|\bentry (?:date|point|port|into|to)|(?:date|port|point) of entry|countr(?:y|ies)|purpose|check-?(?:in|out)|flight|itinerary|hotel"),
    "家里人": (KIN, rf"{_PERSON}|(?:与|和|同).{{0,10}}关系|^(?:亲属|亲友|家庭|人物)?关系$|家庭(?!影院|装|版|套餐)|家属|亲属|兄弟姐妹|\bsiblings?\b|家长(?!会)|(?:同行|随行|陪同|陪护)(?:人|者|家属|儿童|旅客)|子女|孩子(?:的?(?:人?数|情况|信息|年龄))|联系人(?!部门)|监护人|受益人|被?保险?人|(?:乘客|旅客|住客|客人)\s*(?:姓|名|信息|资料|[\d一二三四])|担保人"
                rf"|\bfamily (?:members?|details|background|information)|\brelatives\b|\brelative's|\bchildren\b(?!'s)|\bkids\b(?!')|next of kin|emergency contact|depend[ae]nts?|companions?\b|(?:guest|passenger|travell?er) (?:names?|details|\d)|(?:your )?relationship(?! (?:manager|status))|(?:{whose.KIN}|{whose._ROLE}|{whose._ROLE_EN})(?:的|'s?|\s)*(?:姓名|名字|信息|资料|情况|电话|手机|联系|生日|出生|年龄|职业|工作|单位|住址|地址|国籍|护照|证件|names?\b|details?\b|phone|mobile|date of birth|birth|age\b|occupation|job|employer|address|nationality|passport|e-?mail)"),
    "单位": (r"上班|工作|[任就供]职|雇主|单位|公司|职业|职位|职务|岗位|退休|自由职业|在.{1,20}[当做教]|老师|会计|工程师|程序员|设计师|护士|律师|经理|\bwork|employ|\bjob\b|\bI(?:'m| am) an? \w+|occupation|retired|freelanc|manager|engineer|teacher|accountant",
           rf"(?<!计量)(?<!货币)单位(?!换算|价|：|是)|(?<!快递)(?<!保险)(?<!航空)(?<!物流)(?<!搬家)公司|雇主|企业|机构|组织|团体|协会|会所|俱乐部|抬头|开票|付款(?:单位|人|方(?!式))|工作(?!日|时间|坊|餐)|职业|职务|职位|岗位|任职|就职|部门|医院|诊所|医生|就诊(?!时间)|看诊|律师|律所|机关|签发|邀请|接待|主办|赞助|出资|收入来源|{_ABOUT}|(?:个人|教育|职业|工作)背景"
           r"|employ|compan(?:y|ies)\b|organi[sz]ation|business(?! class)|\bfirm\b|\bwork(?:place)?\b(?! ?shop)|\bjob\b(?! (?:number|id|ref))|occupation|profession(?!al (?:photo|clean))|\bposition\b(?! (?:on|of|in))|department(?! store)|invoice (?:to|name|title|header)|bill(?:ing)? (?:to|name|company)|payer|source of income"
           r"|hospital|clinic|doctor|\bGP\b|surgery|solicitor|lawyer|institut|affiliat|authority|sponsor|inviting|^club(?: name)?$|society|(?:professional|career|work) (?:background|profile)"),
    "学历": (r"学校|大学|学院|中学|小学|高中|幼儿园|毕业|在读|读(?!作)|年级|专业|学位|学历|硕士|博士|本科|大专|school|universit|college|graduat|degree|\bmajor|studen|studies|studied|\bPhD\b|bachelor|master",
           rf"学校|院校|大学|学院|幼儿园|就读|毕业|学历|学位|教育(?!基金)|班级(?!群)|年级|(?<!非)专业(?!摄影|版)|学生(?!票|优惠)|school(?! (?:holiday|bus))|universit|college(?! (?:road|street))|nursery|education|qualification|\bdegree\b(?! of difficulty)|^student$|student (?:id|status|number|type)|^major$|major subject|field of study|course of study|{_ABOUT}|(?:academic|educational) background"),
    "钱": (r"月薪|年薪|挣|赚|月入|年入|工资|薪水|收入|存款|积蓄|理财|股票|基金(?!会)|房产|有.{0,6}房(?!间|东|客)|买了?.{0,4}房(?!间|东|客)|资产|欠|贷款|房贷|车贷|债|信用卡|公积金|(?<!免)税|退休金|补助|低保|salary|income|\bearn|savings|loan|debt|mortgage|\btax|assets|\bowe|benefits?\b|pension",
          r"(?:月|年|底|日|时)薪|(?:薪[资水酬]|工资)(?:收入|情况|水平|待遇|多少|金额)|(?:目前|当前|现在|现有|税前|税后|您|月|年|基本|家庭)的?(?:薪[资水酬]|工资)|^(?:薪[资水酬]|工资)$|收入(?!库|证明(?:上传|编号))|(?:存款|资金|财产|资产|房产|不动产|贷款|公积金)(?:的?(?:情况|状况|金额|余额|总额|多少|来源|证明|明细|清单|申报|价值|记录))|(?:个人|家庭|名下|有无|是否有|现有|未还|未结清|自有|净|总)的?(?:存款|财产|资产|房产|不动产|贷款)|^(?:存款|财产|资产|房产|贷款|公积金)$"
          r"|(?:财务|经济)(?:状况|情况|来源|能力|条件|困难|证明)|[房车]贷|还贷|月供|负债|债务|欠款|信用(?:状况|记录|评分|情况|报告)|(?:个税|所得税)(?:金额|情况)|纳税(?:情况|金额|记录)|税[前后]|名下(?:房产|资产|财产|车|有|不动产)"
          r"|salary|\bincomes?\b(?! tax)|\bearnings\b|(?:you|do you) earn|savings(?! (?:account|code|club|card|plan))|(?:source of|available|sufficient|proof of|maintenance) funds?\b|\bfunds available|\bfinancial (?:situation|status|circumstances|position|information|details|history|commitments|means)|\bfinances\b|\bassets\b|(?:outstanding|student|existing) loans?|\bloans? (?:amount|balance|repayments?)|\bdebts?\b|\bmortgage(?:\W*$| (?:balance|payments?|amount|details))"
          r"|income tax (?:paid|amount)|(?:before|after) tax|\b(?:monthly|weekly|annual|gross|net|hourly|current|take-home)(?: \w+)? pay\b|credit (?:history|score|rating|report|problems?)|(?:receive|claim|claiming|state|on) benefits|benefits (?:received|claimed|you)|pension (?:income|amount)"),
    "健康": (rf"{sides.GRAVE['健康'].pattern}|病(?!毒库)|炎(?!热|黄|帝)|(?:在|要|常|每天|天天)吃(?![素斋饭早午晚夜辣])|药(?!厂|店|房|企|学|剂师|监|品销)|(?:看|找|去|进|挂|住|送)过?.{{0,6}}(?:医院|医生)|住院|治疗|化疗|透析|开刀|搭桥|支架|钢[钉板]|心理|流产|备孕|月经|[抑躁]郁|焦虑|失眠|神经衰弱|乙肝|丙肝|病毒携带|携带者|阳性|血[压糖脂]|骨折|中风|轮椅|拐杖|助听|腿脚|听力|近视|色盲|(?:抽|吸|戒).{{0,5}}[烟酒]|喝酒"
           r"|胆固醇|(?:see(?:ing)?|saw|my|the) (?:a )?(?:doctor|gp|therapist|psychiatrist)|in hospital|hospitali[sz]ed|medic(?!al school)|pills?\b|insulin|therap|counsell|depress|anxi|surgery|dialysis|miscarr|wheelchair|deaf|blind|smok|alcohol|\btakes?\b.{1,30}\b(?:daily|every|twice|once)\b|tablets?|sclerosis|coeliac|celiac",
           r"健康(?:状况|情况|问题|信息|史|声明|申报|状态|需求|原因|说明|方面|如何)|(?:身体|心理|精神)健康|^(?:您的?|本人)?健康$|体检(?:异常|结果|情况)|身体(?:状况|情况|条件|健康|不适|状态|有无|是否)|疾病(?!险|保险|预防|研究|控制)|[患得生]过?病(?!虫)|患病|病[史情症]|[何种]病|什么病|慢性病|传染病|病况|主诉|症状|就诊(?:原因|目的|症状|理由)|就医(?:原因|目的)|(?:接受|正在|目前)治疗|治疗(?:情况|经历|史)|手术(?:史|情况|经历)|做过.{0,4}手术"
           r"|\bGP (?:practice|name|surgery|details)|家庭医生|(?:服|用|吃)[的用]?药(?!店)|服用.{0,4}药|药物(?:使用|史|情况|名称|过敏)|在吃什么药|(?:高血压|糖尿病|心脏病|肺?结核|肝炎|艾滋病?|癌症?|肿瘤|哮喘|癫痫|抑郁症)(?!专?科|门诊|讲座|知识|研究|基金|药)|精神(?:类|疾|病|障碍|状况|健康)|心理(?:健康|状况|疾病|问题)|(?:残疾|残障|伤残)(?:情况|状况|等级|类型|程度|或|$)|(?:有无|是否).{0,4}(?:残疾|残障)|无障碍(?:需求|需要|要求|协助|服务|支持|设施)|(?:需要|使用|乘?坐|是否有)轮椅|轮椅(?:需求|服务|协助|使用)|^轮椅$|行动(?:不便|能力|障碍)"
           r"|(?:state of|your|mental|physical|current) health\b(?! (?:insurance|club))|\bhealth (?:conditions?|status|issues?|problems?|information|details|history|needs?|concerns?|declaration|questionnaire)|^health$|medical (?:conditions?|history|needs?|issues?|problems?|information|info|details|notes?|requirements?|background|status|questionnaire|treatment)|^medical$|\bmedications?\b|\bmedicines\b|medicine you|(?:pre-?)?existing conditions?"
           r"|\billness(?:es)?\b|\bdiseases?\b|\bsymptoms?\b|\bdiagnos\w+|surgeries|surgery (?:history|you)|had (?:any |a )?surgery|(?:receiving|under(?:going)?) treatment|disabilit(?:y|ies)|(?:are you|registered|anyone) disabled|\baccessibility(?:\W*$| (?:needs?|require\w*|assist\w*))|\baccess (?:needs?|require\w*)|^wheelchair$|wheelchair (?:users?|assist\w*|access|needs?|required)|(?:use|need|require) (?:a )?wheelchair|mobility (?:needs?|issues?|impair\w*|aids?|assist\w*)|hypertension|blood pressure|diabet\w+|hepatitis|\bhiv\b|asthma|epilep\w+|heart condition|tubercul\w+"),
    "过敏": (r"过敏|allerg", r"过敏|allerg(?:y|ies|ic|en)"),
    "饮食": (r"^(?!.*(?:青霉素|头孢|药|花粉|尘螨|[猫狗]毛|宠物|乳胶|penicillin|pollen|dust|latex|nickel|cats?\b|dogs?\b)).*(?:过敏|allerg)|忌口|[不只]能?吃(?!药)|吃素|素食|清真|不[吃沾]|乳糖|麸质|vegan|vegetarian|halal|kosher|\bdiet\b|(?:can't|cannot|don't) eat|gluten|lactose|coeliac|celiac",
           r"饮食(?:要求|习惯|偏好|禁忌|限制|需求|情况|忌口|类型|注意|说明)|(?:您的|特殊)饮食(?!店)|^饮食$|忌口|餐食(?!数|券|费|价|时间|份)|(?:用|配|订|点|就|供|机|早|午|晚|简|特殊|膳)?餐(?:饮|食)?(?:的)?(?:要求|需求|偏好|选择|禁忌|限制|类型|种类|口味)|机上餐|飞机餐|口味偏好|食物(?:过敏|偏好|禁忌|要求|限制)|不[能吃].{0,3}(?:吃|食物)|\bdietary\b|\bdiets?\b|\bmeals? (?:preferences?|choices?|options?|types?|requests?|requirements?|selections?)|^meals?$|\bfood (?:preferences?|allerg\w+|intoleran\w+|requirements?|restrictions?|choices?)"),
    "怀孕": (r"怀孕|孕|流产|月经|pregnan|miscarr", r"怀孕|备孕|孕期|孕周|妊娠|妇科病?史|生育(?:史|情况)|pregnan"),
    "身高体重": (r"身高|体重|血型|型血|厘米|公斤|\bheight\b|\bweight\b|blood type|\b\d+ ?(?:kg|cm)\b", r"身高(?!限制|要求)|体重(?!限制|秤)|血型|^(?:your )?(?:height|weight)(?: (?:and|or) (?:height|weight))?$|(?:your|body) (?:height|weight)|blood (?:type|group)"),
    "视力听力": (r"近视|远视|色盲|视力|听力|助听|失明|deaf|blind|eyesight|hearing", r"近视|视力|听力(?!考|成绩|分|测|部分|题|班|课|材)|eyesight|\bvision\b|hearing (?:loss|impair\w*|aid)|visual impair\w*"),
    "烟酒": (r"(?:抽|吸|戒).{0,5}烟|烟民|喝酒|戒酒|酗酒|smok|alcohol|\bdrink(?:er|ing)?\b", r"[吸抽]烟(?!区|室|房)|烟酒(?!店|行|柜|类)|[饮喝]酒(?!券|吧)|do you smoke|\bsmoker\b|smoking (?:status|history|habit)|alcohol (?:use|intake|consumption)"),
    "案底": (rf"{sides.GRAVE['犯罪'].pattern}|醉驾|酒驾|官司|被告|原告|起诉|仲裁|坐过?完?牢|服刑|缓刑|罚款|吊销驾照|lawsuit|\bsued\b|\bcourt (?:case|order|hearing|summons)|\bto court\b|jail|prison|probation|drink.driving|\bfined\b",
           r"犯罪(?:记录|史|经历|情况|行为|前科|或)|^犯罪$|(?:有无|是否|违法).{0,4}犯罪|刑事(?:犯罪|处罚|记录|责任|指控|判决)|案底|前科|判[过了]?刑|定罪|逮捕|被捕|拘留(?!所)|违法(?!建|信息|举报|停车)|(?:受过?|行政|刑事|法律).{0,4}处罚|(?:诉讼|仲裁)(?:记录|情况|经历|史|或)|(?:有无|涉及|是否有?|未决|诉讼.).{0,3}(?:诉讼|仲裁)|官司|法律纠纷|恐怖(?:主义|组织|活动|袭击)|吸毒|毒品|\bcriminal (?:records?|convictions?|offen[cs]es?|history|charges?|background)|\bconvicted\b|(?:unspent|spent|previous|past|any|prior) convictions?\b|^convictions?$|\barrest(?:s|ed)?\b|(?<!special )\boffen[cs]es?\b|terroris[tm]|drugs? (?:offen\w+|use|abuse|misuse)|illegal drugs?"
           r"|\bcourt (?:cases?|orders?|proceedings?|judge?ments?|summons)|\blegal (?:proceedings|action|disputes?|history)|lawsuits?|good character"),
    "宗教": (r"信(?:佛|教|主|奉|基督|天主|伊斯兰|道|仰|神)|佛教|基督|天主|穆斯林|伊斯兰|道教|教徒|教会|(?<![上下这几个])礼拜(?![一二三四五六日天])"
           r"|buddhis|christianity|\b(?:a|am|'m|as|be|is|devout) christian|catholic|muslim|islam|jewish|hindu|sikh|atheis|\bchurch\b(?! (?:street|st|road|rd|lane|hill|view|avenue|close)\b)|mosque|religio",
           r"宗教(?:信仰|背景|派别|情况)|^(?:您的?|本人)?宗教$|信仰|教派|\breligions?\b|religious (?:beliefs?|affiliation|views?|background|requirements?)|^(?:your )?faith$|faith or belief|religion or belief"),
    "政治": (r"党员|入党|共青团|团员|政治|选举|投过?票|抗议|游行|politic|party member|\bvoted?\b|protest", r"政治(?:面貌|身份|立场|倾向|观点|派别|背景)|党派|political (?:views?|opinions?|affiliations?|party|beliefs?|activit\w+)"),
    "取向": (r"(?:性|同性|双性).{0,2}(?:取向|恋)|同性恋|双性恋|跨性别|出柜|变性|\bgay\b|lesbian|bisexual|\btrans\b|\bqueer\b", r"性取向|性倾向|sexual orientation|sexuality"),
    "性别": (r"妻子?|丈夫|老[婆公]|太太|爱人|husband|wife|性别|(?<!子)[男女]性?(?![朋儿])|\b(?:fe)?male\b|gender", r"性别|称谓|称呼|^(?:先生|女士)|gender|\bsex\b|^title$|salutation"),
    "婚姻": (r"妻子?|丈夫|老[婆公]|太太|爱人|husband|wife|已婚|未婚|单身|离[过了]?[婚异]|结[过了]?婚|再婚|丧偶|married|single|divorced|widow", r"婚姻(?:状况|情况|状态|关系)|^婚姻$|婚否|配偶(?!签证)|marital|\bspouse(?!'?s? visa)|relationship status"),
    "民族": (r"民族|[汉回满藏壮苗]族|维吾尔|ethnic", r"民族(?!学|风|舞|音)|族裔|ethnic"),
    "语言": (r"会[说讲]|母语|语言|[汉英法德日韩俄粤]语|中文|英文|普通话|方言|speak|language|native|fluent", r"语言(?!版本|设置|包)|母语|语种|(?<!programming )\blanguages?\b(?! (?:setting|version|pack))|技能|\bskills?\b"),
    "爱好": (r"爱好|喜欢|hobb|\blikes?\b|enjoy|interest", rf"爱好|兴趣|特长|技能|(?<!退货)(?<!退款)(?<!取消)(?:理由|原因)|动机|\breasons?\b(?! for (?:return|refund|cancel))|\bwhy\b|motivat|hobb|\binterests\b|areas? of interest|^interest$|\bskills?\b|{_ABOUT}"),
}.items()}
GRAVE = {k: TOPICS[k][0] for k in ("健康", "过敏", "饮食", "怀孕", "身高体重", "视力听力", "烟酒", "钱", "案底", "宗教", "政治", "取向", "入境记录")}      # 他随口说的里，这几类也只进问它的格子。「填签证表」「3 月入境」不算
SECTION = {"身份": {"名字", "生日", "证件", "国籍", "签证", "性别", "婚姻", "民族"}, "家人和朋友": {"家里人"}, "住处和联系方式": {"住址", "联系的号"}, "健康": {"健康"}, "工作和学习": {"单位", "学历"}}
WRITES = re.compile(r"写|填|注[明上]|备注|标[注明]|记[上下一]|提(?:一[下句嘴]|到|及)|说(?:一[下声句]|明)|告诉|告知|加[上一]|附上|放[在进]|[:：=]|\b(?:put|write|enter|type|note|mention|include|say|says|tell|add|state|fill)\b", re.I)      # 叫写在哪一格的字
STREET = re.compile(r"\d|[路街道巷弄号栋幢楼室]|小区|花园|公寓|大厦|\b(?:street|st|road|rd|lane|avenue|ave|close|flat|house|building|way|drive)\b", re.I)      # 住址里到了哪条街、几号的

# 一格的名字里这些字不说明问的是什么
EMPTY = re.compile(r"您|你|我们?|他|的|了|吗|呢|是|从|在|过|和|或者?|及|与|以及|等|有没有|是否|有无|有|没有|不|哪[里儿些个种]?|什么|怎么样?|如何|为什么|多少|请问?|填写?|输入|选择?|勾选|写明?|本人|本次|个人|用户|信息|情况|资料|内容|说明|其[他它]|附加|补充|相关|具体|详细"
                   r"|目前|现在|当前|以前|曾经?|地方|方面|时间|日期|名称?|号码?|编号|必填|选填|可选|需要|想要?|要|可以|能|知道|告诉|了解|这[个里些]?|那[个里些]?|一下|一个|个|项|第|次|年|月|日|天"
                   r"|\b(?:your|you|yours|please|enter|select|choose|tell|about|what|which|where|when|have|this|that|with|from|information|details?|other|another|any|optional|required|name|number|date|time|know|hear|heard|here|there|would|like|want|need|does|been|were|will|more|than|then|them|they|only|first|last|full|type|provide|write|fill|give|also)\b", re.I)


DAY = re.compile(r"\d{4}\D{1,3}\d{1,2}\D{1,3}\d{1,2}|\d{1,2}\D{1,3}\d{1,2}\D{1,3}\d{4}|(?<!\d)(?:19|20)\d{6}(?!\d)")                       # 夹在一段字里的一个日期


# 同一件事的几种说法。一格问的和他说的碰到同一行，就是在说这件事；他那一小句里的这些字也就不添意思
MATTER = [re.compile(p, re.I) for p in (
    r"姓(?!名)|surname|(?:family|last) names?\b", r"名(?![字称额])|(?:given|first) names?\b", r"姓名|名字|全名|护照上的?|我叫|full name|\bnames?\b|\bcalled\b", r"生日|出生|生于|生(?=\s|$)|birth\w*|\bborn\b", r"母亲|妈妈?|\bmother\b|\bmum\b", r"父亲|爸爸?|\bfather\b|\bdad\b",
    r"住址|住在|现?住(?!院|宿)|地址|居住|所在|城市|家在|address|\blive\b|\bcity\b|\btown\b|residen\w*|\bhome\b", r"手机|电话|座机|phone|mobile|\btel\b", r"邮箱|邮件|e-?mail", r"微信|wechat", r"护照|passport", r"身份证|identity",
    r"有效期|到期|expir\w*|valid until", r"签发|发证|issued?\b", r"单位|公司|雇主|上班|工作|employers?\b|company|\bwork\b", r"职业|职务|岗位|工作|[当做](?=\s|$)|occupation|\bjob\b|\bwork as\b",
    r"学校|就读|在读|上学|学生|读书|school|universit\w*|student|studying|education", r"学历|学位|degree", r"专业|\bmajor\b", r"国籍|公民|nationality|citizen", r"房型|房间|\brooms?\b", r"座位|\bseats?\b", r"金额|amount",
    r"出发|启程|depart\w*", r"抵达|到达|arriv\w*", r"入境|\bentry\b", r"返程|回程|回来|回国|return\w*", r"性别|gender|\bsex\b", r"备注|留言|\bnotes?\b|\bcomments?\b|\bremarks?\b", r"早餐|breakfast", r"待(?=\s|$)|停留|\bstay\w*",
    r"孩子|子女|小孩|儿子|女儿|child\w*|\bkids?\b|\bsons?\b|daughters?|dependants?|dependents?", r"结婚|[已未离再]婚|婚姻|单身|配偶|妻子|丈夫|老[婆公]|太太|爱人|married|spouse|\bwife\b|husband|\bsingle\b|divorced|partner(?!s)",
    r"在职|工作|上班|就业|失业|退休|雇|employ\w*|\bwork\b|\bjob\b|retired", r"改名|改过名|曾用名|别名|另一个名字|other names?|another name|former name|maiden|changed my name|alias", r"同行|一起去|一个人|独自|结伴|陪|travell?ing (?:with|alone)|coming with|companion|on my own|alone|accompan\w*",
    r"(?:其他|别的|另一?个?|双重|第二)国籍|还有.{0,8}(?:国籍|护照)|(?:other|another|dual|second) (?:nationalit\w*|citizenship)|also (?:hold|have) an? .{0,20}passport", r"去过|到过|来过|到访|首次|第一次|头一回|first (?:time|visit)|visited|been to|before", r"续费|续订|续期|renew\w*|subscription",
    r"保险|insur\w*", r"宠物|狗|猫|\bpets?\b|\bdogs?\b|\bcats?\b", r"停车|车位|开车|自驾|有车|\bcar\b|driv\w*|parking", r"发票|收据|invoice|receipt", r"接机|接送|接站|pick-?up|transfer|shuttle", r"会员|member\w*", r"亲属|亲戚|家人|relatives?|family", r"[抽吸]烟|smok\w*",
    r"第三方|合作伙伴|third part\w*", r"放弃|waive\w*")]
NOTHING = re.compile(r"我的?|本人|自己|是|叫|为|[填写选]上?|用|[改换]成|要|就|请|帮|把|的|了|吧|在|号码?|一下|里|一律|都|\b(?:always|add|box|field|i'm|i|am|my|is|the|an?|it's|it|please|put|use|select|write|enter|in|at|on|of|no|number)\b", re.I)      # 不添意思的字
COMMON = re.compile(r"旅[行游]|购买|申请|办理|办|表|签证|服务|网站|\b(?:travel|visa|appl\w*|form|using|used|currently|details)\b", re.I)      # 哪张表上都有的字：一样了也说明不了是同一件事


def same_matter(where: str, said: str) -> bool:
    """他这一句说的，是不是这一格问的那件事：碰到同一行，或者有这一格标签里的实词。"""
    a, b = COMMON.sub(" ", norm(where)), COMMON.sub(" ", norm(said))
    return any(p.search(a) and p.search(b) for p in MATTER) or shares(a, b)


def plainly(rest: str, where: str) -> bool:
    """rest（他那一小句去掉了值）里，只剩这一格的名字和不添意思的字。"""
    rest, where = norm(rest).casefold(), norm(where).casefold()
    for w in re.findall(r"[一-鿿]+", where):
        for n in range(len(w), 1 if len(w) > 1 else 0, -1):
            for k in range(len(w) - n + 1):
                rest = rest.replace(w[k:k + n], " ")
    for p in [re.compile(rf"\b{re.escape(w)}\b") for w in set(re.findall(r"[a-z]{2,}", where))] + [p for p in MATTER if p.search(where)] + [NOTHING]:
        rest = p.sub(" ", rest)
    return not re.search(r"\w", rest)


def norm(s: str) -> str:
    return unicodedata.normalize("NFKC", s).replace("’", "'")


def asks(*where: str) -> set[str]:
    said = [x for w in where for x in {whose.plain(w), plain(w)}]
    who = [_THINGS.sub(" ", x) for x in said]                                   # 公司名称、项目名称、用户名问的不是哪个人
    return {k for k, (_, cell) in TOPICS.items() if any(map(cell.search, who if k == "家里人" else said))}


# 大标题里还会有的字：不添意思的，和表上常问、TOPICS 里没有的几样
_ZH = """步骤 您 你 我 我们 你们 他 她 的 是 在 去 到 从 来 了 过 吗 呢 有 没 没有 还 还有 要 会 和 与 跟 及 或 或者 以及 什么 哪 哪些 哪里 哪个 几 多少 谁 如何 怎么 怎样 为什么 为 个 位 次 里 儿 句 关于 其他 其它 更多 特殊 基本 个人 本人 本次 本校 这次 这 曾 另外 请 填写 信息 资料 情况 类型 种类 类别 方式 方向 安排 计划 经历 经验 历史 要求 偏好 需求 需要 数量 人数 范围 水平 能力 时间 时候 日期 地点 天数 地方 位置 详情 说明 备注 补充 介绍 列表 名称 号 号码 编号 真实 申请人 申请表 联系 在英 在美 在日 国内 国外 境内 境外 得知 何处 何时 何地 了解 当前 目前 现在 以前 之前 过去 最近 主要 常用 房间 房型 房屋 房 床 床型 床位 早餐 晚餐 用餐 行李 宠物 接送 上门 车 车辆 车牌 座位 舱位 尺码 颜色 预算 推荐人 邀请人 同行人 同行 旅伴 孩子 儿童 学生 家长 老师 家庭 家人 成员 父母 父亲 母亲 配偶 子女 监护人 亲属 紧急 课程 上课 上学 班级 年级 学校 来源 学费 费用来源 保险 生效 医保 到访 到店 访问 航班 机场 酒店 旅馆 证件 上次 上一 下一次 旅行 旅游 往返 出发 到达 抵达 返回 签证 护照 签发 住 地址 住址 电话 邮箱 城市 国家 地区 省 市 县 单位 工作 职业 公司 专业 学历 教育 语言 兴趣 爱好 特长 上班 用途 学生 小孩 过敏史 趟 同住 有效日期 年限 证号 习惯 家里 口人 份 入学 有效期 每月 每年 收入 身高 体重 年龄 性别 民族 国籍 婚姻 状况 过敏 饮食 健康 说 做 用 天 晚 岁 年 月 日 地 人""".split()
_EN = """step section part page your you we us the a an of to in on at and or for from with by about is are was were do did does have has had will would can any other more this that it who what where when which how why many much long tell give enter find choose select add first last middle previous next current main own home there both else all personal basic general student students contact travel travels trip trips detail details information info name names type types kind number numbers size date dates time times day days week year years month history preference preferences option options request requests requirement requirements need needs plan plans reason reasons purpose extra extras special additional further background start end order room rooms bed beds night nights guest guests breakfast luggage baggage pet pets car vehicle seat colour color budget property course courses class classes school insurance destination arrival departure booking check out interest interests hobby hobbies language languages child children parent parents guardian guardians family household partner spouse companion companions job jobs work employer employment studies study education birth age gender nationality marital status title address addresses phone email city country countries town place places point pickup pick up drop off flight flights flying passport passports visa visas dietary diet allergies allergy meal meals health medical accessibility emergency visit visits visited visiting stay stays staying live lived speak speaking travelling traveling""".split()
TITLE = re.compile("(?<!的)选择|选择(?!$)|第? ?[一二三四五六七八九十0-9]+ ?(?:步骤?|[部分页题])*|" + "报名(?=学校|班级|课程|信息|人|表)|所在(?=$|[^一-鿿]|的)|" + "|".join(sorted(_ZH, key=len, reverse=True)) + rf"|\b(?:{'|'.join(_EN)}|[0-9]+)(?:'s)?\b")
ASKED = re.compile(r"[?？]\s*$|吗\s*$")
YOU = re.compile(r"您|你|孩子|\b(?:you|your|who|child)\b", re.I)
WHICH = re.compile(r"什么时候|(?:去|做|带|学|住|坐|要|吃|想)什么|哪[里儿些个天位家趟班年]|和谁|跟谁|多久|多少[天人钱晚岁]|几[天位个晚岁]|怎么[去来走到]", re.I)      # 没写「您」、没打问号，也是在问
# 问的是要不要现在就办、填得对不对、填了什么、接下来怎样的
SETTLING = re.compile(r"现在(?=就|.{0,2}(?:申请|报名|预[订约]|办|开始))|马上|立即|接下来|之后|然后|准备好|想[好清]|考虑|决定|愿意|继续|不再|确[定实]|天内|填[了过好对完]|写[了过好对完得]|看[过好看]|要改|改动|没问题|满意|对吗|对不对|可以了"
                      r"|\b(?:next(?! of kin)|sure|happy|correct|right(?! to)|ready|good|okay|ok|answers?|selections?|proceed|continue|go ahead|told|certain|decided|thought|look (?:right|ok))\b"
                      r"|\b(?:apply|book|register|order|enrol|sign up|submit|pay|start|begin|finish)\w* now\b|\b(?:want|like) to (?:apply|book|register|order|enrol|sign up|submit|pay|start|begin|finish|go on)\b", re.I)


def titled(head: str, cells: list[str]) -> bool:
    """一页的大标题认得出是表上平常的一页：每个字都认得，是格子会问的事（TOPICS 右边）、这一页格子的名字、不添意思的字；或者整句在问他（「你怀孕了吗？」），问的不是要不要现在就办、想好了没有。"""
    t = norm(head).casefold()
    if len(t) > 120:                                                         # 这么长的不是标题
        return False
    cell = [re.compile(re.escape(w) if not w.isascii() else rf"\b{re.escape(w)}\b") for w in {w for c in cells for w in re.findall(r"[一-鿿]{2,}|[a-z]{3,}", norm(c).casefold())}]
    asked = [m.span() for p in (*(right for _, right in TOPICS.values()), *cell) for m in p.finditer(t)]
    if ASKED.search(t) and YOU.search(t) or WHICH.search(t):
        return (bool(asked) or not re.search(r"了吗?\W*$", t)) and not SETTLING.search(t)
    known = [*asked, *(m.span() for m in TITLE.finditer(t))]
    left = [n for n, c in enumerate(t) if c.isalnum() and not any(a <= n < b for a, b in known)]
    return not any(re.match(r"[一-鿿\d]", t[n]) or not any(a <= k < b for a, b in known for k in range(*_word(t, n))) for n in left)


def _word(t: str, n: int) -> tuple[int, int]:
    """第 n 个字母所在的那个英文词：「nationalit」认的是 nationality，认得一截就算认得整个。"""
    return n - len(re.search(r"[a-z]*$", t[:n])[0]), n + len(re.match(r"[a-z]*", t[n:])[0])


# 预先勾好的一项，去掉不用问的只有两种：收推广的消息；把资料给别的公司做推广。
_ADS = (r"推广|营销|促销|广告(?!岗|公司|专|系)|特惠|优惠(?!券|价|票|码|套|资格)|电子报|资讯|新品(?!试)|新产品|(?<=推荐)(?:产品|商品)|市场推广"
        r"|\b(?:marketing|promotion(?:al|s)?|newsletters?|mailing list|adverti(?:sing|sements?)|ads|adverts|(?<!job )(?<!my )(?<!your )offers|deals)\b")
_GET = (r"接收|接受(?=营销|推广|广告|促销)|了解(?=最新|优惠|促销|新品)|获取(?=[^，。]{0,6}(?:资讯|信息|消息))|收到|收取|收看|订阅|关注|推送|推荐|(?:发送?|寄)(?:给我|到我|至我)|给我(?:发送?|推送|寄)|发送(?=[^，。]{1,8}到我的(?:邮箱|手机))|[向给为]我|通知我|告诉我|联系我|电话营销|通过(?:短信|电子邮件|邮件|微信|电话|手机)发送"
        r"|\b(?:sign (?:me )?up (?:for|to)|subscribe(?: me)? to|receive|receiving|send me|email me|text me|call me|contact me|tell me|keep me (?:updated|informed|posted)|hear (?:about|from|more)|get|join|mail me|let me know|notify me|(?:send|email|text|call|contact) you|opt(?:ing)? in(?: to| for)?|stay up to date with|show me|yes to|consent to|(?:would|'d) like)\b")
_SHARE = r"(?:信息|资料|数据|隐私)[^，。]{0,14}(?:提供|分享|共享|给|用)|(?:使用|利用)[^，。]{0,8}(?:信息|资料|数据)|\b(?:share|pass|use|using|disclose|sell)\b[^.]{0,12}\b(?:details|data|information|info)\b"
# 除了上面几样，还可以有的字；多一个别的（面试、学生、签证）就是认不出
_BESIDE = re.compile(r"我们?|你们?|您|本人|贵公司|本公司|本站|同意|允许|授权|愿意|希望|乐意|想要?|需要|请|是的?|也|可以?|能|会(?!员)|将|把|的|和|与|及|或|以及|、|用于|用作|进行|做|来|以便|通过|以|用|由|经|向|给|为|对|到|至|被"
                     r"|短信|邮件|电子邮件|邮箱|电话|微信|公众号|手机|app|消息|信息|资料|数据|通知|内容|活动|推荐|个性化|定制|专属|独家|会员|免费|最新|最近|新|一[封次]|酒店|品牌|每周|每月|每天|每日|每年|定期|不时|生日|节日|上市|发布|旅行|旅游|灵感|产品|服务|商品|商家|商|合作(?:伙伴|方|公司|商家?|商户)?|伙伴|第三方|关联公司|关联方|附属公司|其他公司|赞助商|提供|分享|共享|发送?|使用|目的|等|关于|有关"
                     r"|\b(?:yes|please|i'd|i'm|may|i|am|we|us|our|your|you|my|me|the|a|an|and|or|to|of|for|by|with|from|about|on|via|in|up|would|like|love|want|agree|consent|happy|allow|let|permit|wish|be|it|this|is|are|also|occasional(?:ly)?|new|latest|more|other|all|any|some|special|exclusive|great|best|personali[sz]ed|tailored|relevant|weekly|monthly|daily|every (?:day|week|month)|regular|free"
                     r"|emails?|e-mails?|mail|sms|texts?|messages?|phone|post|calls?|communications?|updates?|news|tips|surveys?|discounts|inspiration|materials?|information|info|details|data|products?|services?|travel|events?|partners?|third[ -]part(?:y|ies)|compan(?:y|ies)|affiliates?|affiliated|sponsors|brands?|carefully|selected|trusted|purposes?|contact|send|share|use|receive)\b|[\W_]", re.I)
_SENDER = re.compile(r"(?<=接收|收到)[^，。、和及与或跟]{1,8}的(?=优惠|推广|促销|营销|广告|资讯|新品)|(?<=\bfrom )(?!my\b|our\b)[a-z][\w&'-]*(?: [\w&'-]+){0,3}$", re.I)      # 谁发来的：「接收悦途旅行的优惠信息」。只说 offers from … 的可能是学校的录取，不算


def promo(label: str) -> bool:
    """勾选的这一项只是收推广的消息，或者只是把资料给别的公司做推广。每个字都要认得：「接收促销短信和面试通知」「使用学生优惠」「把体检资料发给合作医院」都不是。"""
    t = norm(label).casefold().replace("’", "'")
    if len(t) > 200 or not re.search(_ADS, t) or not re.search(rf"{_GET}|{_SHARE}", t):
        return False
    return not re.search(r"\w", _BESIDE.sub(" ", re.sub(rf"{_GET}|{_ADS}", " ", _SENDER.sub(" ", t) if re.search(r"[一-鿿]|marketing|promotion|newsletter|special offers|deals", t) else t)))


def about(text: str) -> set[str]:
    got = {k for k, (his, _) in TOPICS.items() if his.search(whose.plain(text))}
    return got - {"名字"} if "家里人" in got else got                       # 「妈妈的名字是王芳」：说的是家里人，不是他自己的名字


def tells(line: str, value: str, section: str | None, inside: Callable[[str, str], bool]) -> set[str]:
    part = [c for c in CLAUSE.split(evened(line)) if flat(value) and inside(value, c)]
    got = set().union(*map(about, part)) or about(line) or SECTION.get(section or "") or about(section or "")
    return got | {"城市"} if "住址" in got and not STREET.search(value) else got


def grave(text: str) -> set[str]:
    return {k for k, p in GRAVE.items() if p.search(norm(text))}


def shares(where: str, text: str) -> bool:
    if len(flat(where)) > 1 and flat(where) in flat(text):
        return True
    t = norm(text).casefold()
    words = re.findall(r"[一-鿿]{2,}|[a-z]{4,}", EMPTY.sub(" ", norm(where).casefold()))
    return any((w in t) if w.isascii() else any(w[n:n + 2] in t for n in range(len(w) - 1)) for w in words)


def points(label: str, clause: str) -> bool:
    """他这一小句叫写在这一格：有这一格名字里的字，又有写、填、注明这样的字，或者冒号（「座位偏好写我有哮喘」「Seat: …」）。「我有哮喘要靠窗的座位」不是。"""
    return bool(WRITES.search(clause)) and shares(label, clause)


def pointed(label: str, clause: str) -> bool:
    """这一小句只是在指这一格（「座位偏好那一栏，」「问从哪里知道的，」）：后面一小句「写……」说的就是它。"""
    return shares(label, clause) and plainly(re.sub(r"[那这]个?|一?[格栏项处框]|问[到的]?|如果|的话|\b(?:for|under|that|this|box|field|section|when|asked|as|to)\b", " ", clause, flags=re.I), label)


def same_one(line: str, clause: str) -> bool:
    """他这一小句说的，是不是记着的这一条里的那个人；没说到人的，是不是同一件事。"""
    if whose.PEOPLE.search(line):
        return whose.same(line, clause, []) or any(m[0] in clause for m in re.finditer(KIN, norm(line), re.I))
    return bool(about(line) & about(clause)) and same_matter(line, clause)


def rare(chunk: str) -> bool:
    """不寻常的一截：碰巧一样的可能不大。常见的词、公开的地名（旅游、上海）不算。"""
    if re.fullmatch(r"[\d\W]+", chunk):
        return not re.fullmatch(r"(?:19|20)\d\d", chunk)
    if len(chunk) > 3 and not chunk.isascii() or grave(chunk):
        return True
    from local_helper import open_names, pseudonym      # 加载要大半秒，用得着才加载
    return not (open_names.place(chunk) or pseudonym.public(chunk) or chunk.casefold() in pseudonym._english() or pseudonym._words().get(chunk, 99) < 9)


def traces(text: str, line: str, inside: Callable[[str, str], bool]) -> bool:
    if not (t := flat(text)) or len(t) < 2 or t.isdigit() and len(t) < 3:
        return False
    if inside(text, line):
        return t.isdigit() or rare(t)
    if any(inside(m[0], line) for m in DAY.finditer(norm(text))):
        return True
    words = [m[0] for m in re.finditer(r"[一-鿿]+|[a-z]{4,}|\d{3,}", norm(line).casefold())]
    chunks = [w for w in words if w.isascii() and w in t] + [w[a:b] for w in words if not w.isascii() for a in range(len(w)) for b in range(a + 2, min(len(w), a + 8) + 1) if w[a:b] in t]
    return any(map(rare, sorted(set(chunks), key=len, reverse=True)))
