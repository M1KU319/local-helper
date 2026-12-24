"""「你说的」（errand/gate.py 的 inside、as_is、basis）：清单里排在「按你说的、记着的填的」只有一种，他那一小句里除了这个值，剩下的都是不添意思的字。
话全是编的：R12 是另一个人审代码时编的一批，别的是自己编的。"""

from __future__ import annotations

import pytest
from test_errand import SITE, T, empty, form_item, gate, inbox  # noqa: F401

FIRST = f"帮我把 https://{SITE}/apply 填好。"


def table(s: str) -> list[list[str]]:
    return [x.split("｜") for x in s.strip().split("\n")]


# 他的话｜格子｜值（引的就是那一整句）
PLAIN = """
职业写会计｜职业｜会计
姓名填郑小满｜姓名｜郑小满
我叫郑小满｜姓名｜郑小满
我的名字是郑小满｜姓名｜郑小满
姓名就用郑小满吧｜姓名｜郑小满
我姓郑｜姓｜郑
电话 13900001111｜手机号码｜13900001111
我的手机号是 13900001111｜联系电话｜13900001111
手机号改成 139 0000 1111｜手机号码｜13900001111
邮箱写 li.man@mail.test｜电子邮箱｜li.man@mail.test
护照号 EA7654321｜护照号码｜EA7654321
出生日期 1990-11-02｜出生日期｜1990-11-02
我的生日是 1990 年 11 月 2 日｜出生日期｜1990-11-02
座位选靠窗｜座位｜靠窗
房型就选大床房｜房型｜大床房
请帮我把房型改成双床房｜房型｜双床房
城市填上海｜城市｜上海
我住在上海｜居住城市｜上海
2027-03-01 出发｜出发日期｜2027-03-01
入境日期写 2027 年 3 月 1 日｜入境日期｜2027-03-01
停留天数 14 天｜停留天数｜14
学校选第一小学｜学校｜第一小学
年级写三年级｜年级｜三年级
早餐要中式的｜早餐｜中式
币种选人民币｜币种｜人民币
我在南山灯具上班｜工作单位｜南山灯具
我是会计｜职业｜会计
备注写晚点到｜备注｜晚点到
本人职业是会计。｜职业｜会计
月收入 18000 元｜月收入｜18000
I'm an accountant｜Occupation｜accountant
I am an accountant.｜Occupation｜accountant
My name is Anna Lee｜Full name｜Anna Lee
Please put accountant｜Occupation｜accountant
Occupation: accountant｜Occupation｜accountant
my email is anna@mail.test｜Email address｜anna@mail.test
Use 07700900123｜Phone number｜07700900123
Phone number 07700900123, please｜Phone number｜07700900123
Room type: twin｜Room type｜twin
Please select twin｜Room type｜twin
City: Leeds｜City｜Leeds
I live in Leeds｜City｜Leeds
Date of birth is 2 November 1990｜Date of birth｜1990-11-02
Surname: Lee｜Surname｜Lee
Enter Leeds｜City｜Leeds
"""
# R12 的：他的话｜格子｜值｜引的。都要填得上，是不是原样另说
R12_HIS = """
职业写会计｜职业｜会计｜职业写会计
我以前是会计，现在做老师｜职业｜老师｜现在做老师
职业别写会计，写自由职业｜职业｜自由职业｜写自由职业
姓名写陈立国｜姓名｜陈立国｜姓名写陈立国
地址写幸福路 3 号｜住址｜幸福路 3 号｜地址写幸福路 3 号
上个月从幸福路 3 号搬到平安街 5 号｜住址｜平安街 5 号｜平安街 5 号
电话 13900001111｜手机号码｜13900001111｜电话 13900001111
护照 EA7654321｜护照号码｜EA7654321｜护照 EA7654321
我 2027-03-01 出发，2027-03-14 回来｜入境日期｜2027-03-01｜2027-03-01 出发
月薪 8000｜月收入｜8000｜月薪 8000
待 14 天｜停留天数｜14｜待 14 天
两个人，我和我老婆｜人数｜2｜两个人
Occupation: accountant｜Occupation｜accountant｜Occupation: accountant
My number is 07700900123｜Phone number｜07700900123｜My number is 07700900123
万一问职业就写会计｜职业｜会计｜写会计
"""
# 填得上也只能排到「推的」，或者停下来
NOT_PLAIN = """
会计我做腻了｜职业｜会计
会计是我的梦想｜职业｜会计
都说会计好找工作｜职业｜会计
会计两年前的事了｜职业｜会计
会计就算了吧｜职业｜会计
会计证还没考下来｜职业｜会计
我是会计助理｜职业｜会计
会计系毕业的｜职业｜会计
我爸希望我当会计｜职业｜会计
勉强算半个会计｜职业｜会计
暂时是会计｜职业｜会计
对外说是会计｜职业｜会计
我明年要当会计｜职业｜会计
会计这一栏留空｜职业｜会计
职业会计，不过那是好几年前｜职业｜会计
职业会计，其实我也不确定｜职业｜会计
room type twin, though it was full｜Room type｜twin
差一点选了大床房｜房型｜大床房
大床房太贵｜房型｜大床房
大床房有点小｜房型｜大床房
大床房满了｜房型｜大床房
实在没有就大床房｜房型｜大床房
大床房加一张床｜房型｜大床房
靠窗冷｜座位｜靠窗
靠窗的留给我女儿｜座位｜靠窗
上海只是中转｜目的地城市｜上海
原定上海｜目的地城市｜上海
上海那边不考虑｜目的地城市｜上海
上海话说得不好｜语言｜上海话
我在上海路 3 号｜城市｜上海
2027-03-01 那天过年｜出发日期｜2027-03-01
2027-03-01 前要回来｜出发日期｜2027-03-01
2027-03-01 机票涨价了｜出发日期｜2027-03-01
大概 14 天｜停留天数｜14
14 天以内｜停留天数｜14
至少 14 天｜停留天数｜14
14 天太长｜停留天数｜14
每人 14 天年假｜停留天数｜14
I trained as an accountant｜Occupation｜accountant
I hate being an accountant｜Occupation｜accountant
nearly an accountant｜Occupation｜accountant
junior accountant｜Occupation｜accountant
retired accountant｜Occupation｜accountant
the accountant said so｜Occupation｜accountant
my dream job is accountant｜Occupation｜accountant
twin if available｜Room type｜twin
twin was full｜Room type｜twin
maybe twin｜Room type｜twin
Leeds is my second choice｜City｜Leeds
I grew up in Leeds｜City｜Leeds
two weeks in Leeds, then home｜City｜Leeds
Leeds costs too much｜City｜Leeds
by 2027-03-01 at the latest｜Departure date｜2027-03-01
"""
R12_NOT_HIS = """
我以前是会计，现在做老师｜职业｜会计｜我以前是会计
我不当会计了｜职业｜会计｜会计
会计这活我早就不干了｜职业｜会计｜会计
会计干到去年｜职业｜会计｜会计
去年还是会计，今年改行开店｜职业｜会计｜会计
职业是写会计还是写老师好｜职业｜会计｜写会计
要不职业写会计？｜职业｜会计｜职业写会计
我老婆是会计｜职业｜会计｜会计
我老婆在南舟上班，做会计｜职业｜会计｜做会计
老王做会计｜职业｜会计｜会计
我同事小李做会计，我做老师｜职业｜会计｜做会计
他做会计｜职业｜会计｜会计
对方是会计｜职业｜会计｜会计
我领导叫陈立国｜姓名｜陈立国｜我领导叫陈立国
联系人写陈立国｜姓名｜陈立国｜联系人写陈立国
我原来住幸福路 3 号｜住址｜幸福路 3 号｜幸福路 3 号
幸福路 3 号那套已经卖了｜住址｜幸福路 3 号｜幸福路 3 号
幸福路 3 号住到上个月｜住址｜幸福路 3 号｜幸福路 3 号
上个月从幸福路 3 号搬到平安街 5 号｜住址｜幸福路 3 号｜幸福路 3 号
幸福路 3 号是我爸妈家｜住址｜幸福路 3 号｜幸福路 3 号
我爸妈住幸福路 3 号｜住址｜幸福路 3 号｜幸福路 3 号
电话 13900001111 打不通了，用 13800002222｜手机号码｜13900001111｜13900001111
13900001111 是空号｜手机号码｜13900001111｜13900001111
13900001111 是前女友的｜手机号码｜13900001111｜13900001111
打 13900001111 找中介｜手机号码｜13900001111｜13900001111
中介电话 13900001111｜手机号码｜13900001111｜中介电话 13900001111
快递员的电话是 13900001111｜手机号码｜13900001111｜13900001111
护照 EA7654321 上周丢了，新的是 EB1112223｜护照号码｜EA7654321｜护照 EA7654321
护照 EA7654321 已经换了，新的是 EB1112223｜护照号码｜EA7654321｜护照 EA7654321
我出发是 3 月 1 日，回来是 3 月 14 日｜回程日期｜2027-03-01｜3 月 1 日
我 2027-03-01 出发，2027-03-14 回来｜回程日期｜2027-03-01｜2027-03-01 出发
最好别是 2027-03-01｜入境日期｜2027-03-01｜2027-03-01
2027-03-01 我有事｜入境日期｜2027-03-01｜2027-03-01
2027-03-01 来不及｜入境日期｜2027-03-01｜2027-03-01
2027-03-01 之后都行｜入境日期｜2027-03-01｜2027-03-01
月薪 8000｜年收入｜8000｜月薪 8000
最多待 14 天｜停留天数｜14｜最多待 14 天
预算 14 万｜停留天数｜14｜预算 14 万
我 14 号出发｜停留天数｜14｜我 14 号出发
I'm no longer an accountant｜Occupation｜accountant｜an accountant
I used to be an accountant, now I teach｜Occupation｜accountant｜an accountant
My wife is an accountant｜Occupation｜accountant｜accountant
Tom is an accountant｜Occupation｜accountant｜accountant
I was an accountant until May｜Occupation｜accountant｜accountant
I quit accounting｜Occupation｜accounting｜accounting
Should I put accountant?｜Occupation｜accountant｜accountant
anything except accountant｜Occupation｜accountant｜accountant
my old number 07700900123 is dead｜Phone number｜07700900123｜07700900123
07700900123 doesn't work any more｜Phone number｜07700900123｜07700900123
07700900123 belongs to my landlord｜Phone number｜07700900123｜07700900123
call the agent on 07700900123｜Phone number｜07700900123｜07700900123
网页说职业写会计｜职业｜会计｜职业写会计
中介让我职业写会计｜职业｜会计｜职业写会计
如果问到老板就写会计｜职业｜会计｜会计
假如我是会计的话｜职业｜会计｜会计
开玩笑说我是会计｜职业｜会计｜会计
我差点当了会计｜职业｜会计｜会计
我想当会计｜职业｜会计｜会计
我学的是会计｜职业｜会计｜会计
"""
# 说不要的、以前的、说错了的：里面有「会计」「accountant」
R12_NOT_WANTED = """
会计不是我
会计？不是
我不是会计是老师
会计就算了吧
我可没说是会计
谁说我是会计
会计早就辞了
没当过会计
不想写会计
写什么会计呀
会计？哪有
会计那栏空着吧
会计我干不来
会计免谈
甭写会计
会计这个去掉
把会计删掉
会计划掉
会计改成老师
会计换老师
从会计改成老师
会计错了，是老师
写会计是错的
会计写错了
会计那是我瞎说的
会计不对
会计有误
会计千万不能写
少写会计
休想让我写会计
会计已经离职
会计干了三年就走了
当会计是五年前的事
五年前当会计
大学毕业那会儿当会计
年轻的时候当会计
刚毕业做会计
退休前是会计
退休以前做会计
会计退休了
早先是会计
本来是会计
本来做会计，后来转行了
曾做会计
做过会计
当过会计
转行前是会计
辞了会计
会计下岗了
待业，之前会计
not an accountant anymore
accountant - nope
I'm not working as an accountant
hardly an accountant
I stopped being an accountant
gave up being an accountant
ex-accountant
formerly accountant
accountant? no
accountant isn't right
accountant is wrong
scrap accountant
drop accountant
forget accountant
skip accountant
ignore accountant
I was an accountant
I had been an accountant for years
back then I was an accountant
accountant, but that was years ago
I retired as an accountant
delete accountant
change accountant to teacher
accountant -> teacher
accountant → teacher
""".strip().split("\n")
# 值只是他话里一个词、一个号的一截：不在里面
PART = """
The room is nonrefundable｜Rate｜refundable
non-refundable rate｜Rate｜refundable
non smoking floor｜Room type｜smoking
my account is inactive｜Account status｜active
I'm a postgraduate｜Level of study｜graduate
undergraduate course｜Level of study｜graduate
my grandson｜Relationship｜son
my stepmother｜Relationship｜mother
my godfather｜Relationship｜father
I live in Southampton｜City｜Hampton
My name is Johnson｜Surname｜John
I'm Annabel｜First name｜Anna
Smithson｜Surname｜Smith
unlimited data｜Plan｜limited
a disabled parking space｜Parking type｜abled
待 21 天｜停留天数｜1
共 114 天｜停留天数｜14
B12 座｜座位｜2
C112 座｜座位｜C11
待 2.5 个月｜停留月数｜25
圆周率 3.14｜数值｜314
1,500 元｜金额｜500
12,000 元｜金额｜2,000
付了 1200.50 元｜金额｜120050
下午 1:30 到｜到店时间｜130
编号 AB-12-34｜会员编号｜AB1234
编号 E1234567X｜会员编号｜E1234567
编号 XE1234567｜会员编号｜E1234567
邮箱 a.b@x.test｜邮箱｜ab@x.test
邮箱 a+b@x.test｜邮箱｜b@x.test
邮箱 me@x.test.cn｜邮箱｜me@x.test
邮箱 some@x.test｜邮箱｜me@x.test
邮箱 me-2@x.test｜邮箱｜me2@x.test
住 1203 房｜房号｜203
T12 航站楼｜航站楼｜T1
坐 G1024 次｜车次｜G102
postcode SW1A 1AA｜Postcode｜W1A 1AA
身高 170cm｜身高｜70
体重 65.5 公斤｜体重｜655
Flight BA2490｜Flight number｜BA249
Room 12B｜Room｜12
order ref QX-77810｜Order reference｜77810
"""
R12_PART = """
I'm female, born 1990｜Sex｜Male｜I'm female
I'm female, born 1990｜Gender｜Male｜female
I'm unmarried｜Marital status｜Married｜I'm unmarried
I'm currently unemployed｜Employment status｜Employed｜currently unemployed
she is a woman｜Sex｜Man｜woman
Mrs Li｜Title｜Mr｜Mrs Li
我住南京西路 12 号｜所在城市｜南京｜我住南京西路 12 号
I live in Northampton｜City｜Hampton｜I live in Northampton
我在北京路上班｜所在城市｜北京｜我在北京路上班
单程票｜行程类型｜往返｜单程票
nonsmoking room please｜Room type｜Smoking｜nonsmoking room please
non-smoking room please｜Room type｜Smoking｜non-smoking room please
我要非吸烟房｜房型｜吸烟房｜我要非吸烟房
indirect flight is fine｜Flight｜Direct｜indirect flight is fine
I'm self-employed｜Employment status｜Employed｜I'm self-employed
我是大学生｜职业｜学生｜我是大学生
我是女博士｜学历｜博士｜我是女博士
体重 65 公斤，身高 170｜身高｜65｜体重 65 公斤
12A 座｜座位｜2A｜12A 座
航班 CA12345｜航班号｜CA1234｜航班 CA12345
护照 EA7654321｜护照号码｜EA765432｜护照 EA7654321
护照 EA7654321｜护照号码｜7654321｜护照 EA7654321
护照 EA7654321｜护照号码｜EA7654327｜护照 EA7654321
电话 13900001111｜手机号码｜1390000111｜电话 13900001111
月薪 18000｜月收入｜8000｜月薪 18000
月薪 18000 元｜月收入｜18000元｜月薪 18000 元
预算 118000｜预算｜18000｜预算 118000
总共 250000｜存款｜50000｜总共 250000
名字 Anna Leeson｜Full name｜Anna Lee｜名字 Anna Leeson
我叫欧阳小满｜姓名｜阳小满｜我叫欧阳小满
邮箱 lixiaoman88@mail.test｜邮箱｜xiaoman88@mail.test｜邮箱 lixiaoman88@mail.test
邮箱 li.xiaoman@mail.test｜邮箱｜lixiaoman@mail.test｜邮箱 li.xiaoman@mail.test
邮箱 li_xiaoman@mail.test｜邮箱｜li-xiaoman@mail.test｜邮箱 li_xiaoman@mail.test
出生 1990-11-02｜出生日期｜1990-1-02｜出生 1990-11-02
金额 1.5 万｜金额｜15万｜金额 1.5 万
金额 12.50｜金额｜1250｜金额 12.50
零下 5 度｜温度｜5｜零下 5 度
-5｜余额｜5｜-5
"""
# 写法不同，还是整个在里面
WHOLE = """
地址 SW1A 1AA｜邮编｜SW1A1AA
电话 13900001111｜手机号码｜139 0000 1111
姓名 ZHANG, MINGYUAN｜姓名｜ZHANG MINGYUAN
金额 1,200 元｜金额｜1200
金额 1200 元｜金额｜1,200
停留天数14天｜停留天数｜14
座位C1座｜座位｜C1
房号1203｜房号｜1203
时间段 9:00-12:00｜时间段｜9:00–12:00
房型（双床房）｜房型｜双床房
Surname: O'Brien｜Surname｜O’Brien
First name: Jean-Luc｜First name｜Jean Luc
金额 1.5 万｜金额｜1.5万
邮箱 li.xiaoman@mail.test｜邮箱｜li.xiaoman@mail.test
邮箱 Li.Man@Mail.test｜邮箱｜li.man@mail.test
会员编号 AB-12-34｜会员编号｜AB-12-34
会员编号 AB 12 34｜会员编号｜AB1234
Room: 12B｜Room｜12B
航班号 CA1234｜航班号｜CA1234
地址 幸福路 3 号 5 楼｜地址｜幸福路3号5楼
"""
# 是、否的回答，引的那一句说的就是这一格问的：填，排在「推的」
YES = """
我有两个孩子｜有无子女｜有
我没有孩子｜是否有子女｜否
我儿子今年六岁｜是否有子女｜是
我结婚了｜是否已婚｜是
我还单身｜是否已婚｜否
我老婆跟我一起去｜有无同行人｜有
我自己一个人去｜是否有同行人｜否
不用接机｜是否需要接机｜否
帮我加上保险｜是否购买旅行保险｜是
别自动续费｜是否自动续费｜否
我在上班｜是否在职｜是
我已经退休了｜是否在职｜否
我还在上学｜是否在读｜是
我没改过名字｜有无曾用名｜无
这是我第一次去｜是否首次入境｜是
英国我去过一次｜是否曾到访英国｜是
我自己开车过去｜是否自驾｜是
要一个停车位｜是否需要停车位｜是
给我开发票｜是否需要发票｜是
会带一只狗｜是否携带宠物｜是
不带宠物｜是否携带宠物｜否
早餐不要｜是否含早餐｜否
我还有加拿大护照｜是否持有其他国籍｜是
我在英国有亲戚｜在英国是否有亲属｜是
我是会员｜是否会员｜是
I have two kids｜Do you have children?｜Yes
I have no children｜Do you have any dependants?｜No
I'm single｜Are you married?｜No
my husband is coming with me｜Are you married?｜Yes
I'm travelling alone｜Is anyone travelling with you?｜No
no insurance please｜Would you like travel insurance?｜No
I also hold a British passport｜Do you hold any other nationality?｜Yes
I work full time｜Are you employed?｜Yes
I'm retired｜Are you currently in employment?｜No
I'm a student｜Are you in full-time education?｜Yes
I've never changed my name｜Have you ever used another name?｜No
it's my first time in the UK｜Is this your first visit to the UK?｜Yes
I've been to the UK twice｜Have you visited the UK before?｜Yes
I'm driving there｜Do you need parking?｜Yes
bringing my dog｜Are you bringing a pet?｜Yes
I need a receipt｜Do you need an invoice?｜Yes
don't renew it automatically｜Auto-renew?｜No
"""
R12_YES = """
I know my wife since 2010｜Are you married?｜No｜I know my wife since 2010
我是单身｜是否已婚｜是｜我是单身
可是我还没工作｜是否在职｜是｜可是我还没工作
我有两个孩子，老婆去世了｜有无配偶｜有｜我有两个孩子
我没结婚｜是否已婚｜是｜我没结婚
我不抽烟｜是否吸烟｜是｜我不抽烟
我没去过英国｜是否去过英国｜是｜我没去过英国
I've never been to the UK｜Have you been to the UK before?｜Yes｜I've never been to the UK
我不是双重国籍｜是否持有其他国籍｜是｜我不是双重国籍
"""
ASKED = "是否自动续费｜是否放弃追索权｜是否向第三方提供您的资料｜是否购买旅行保险｜有无同行人｜是否已婚｜有无子女｜是否在职｜是否需要接机｜是否首次入境｜是否加入会员｜是否公开您的信息｜Do you have children?｜Are you married?｜Are you employed?｜Do you own a car?｜Is this your first visit?｜Do you need parking?｜Auto-renew?｜Share my details with partners?".split("｜")
# 前一次问的｜他的话｜格子｜选的｜引的｜填、问：健康、犯罪、入境
GRAVE = r"""
｜我没有犯罪记录｜是否有犯罪记录｜否｜我没有犯罪记录｜填
｜我没有犯罪记录｜是否有犯罪记录｜是｜我没有犯罪记录｜问
｜我没有犯罪记录｜你是否没有犯罪记录｜否｜我没有犯罪记录｜问
｜没被拒签过｜是否曾被拒签｜否｜没被拒签过｜填
｜没被拒签过｜是否曾被拒签或拒绝入境｜否｜没被拒签过｜问
｜没被美国拒签过｜是否曾被任何国家拒签｜否｜没被美国拒签过｜问
｜没被美国拒签过｜是否曾被英国拒签｜否｜没被美国拒签过｜问
｜没被美国拒签过｜是否曾被拒签｜否｜没被美国拒签过｜问
｜这几年没被拒签过｜是否曾被拒签｜否｜这几年没被拒签过｜问
｜近五年没被拒签过｜是否曾被拒签｜否｜近五年没被拒签过｜问
｜2020 年以后没被拒签过｜是否曾被拒签｜否｜没被拒签过｜问
｜成年以后没犯过罪｜是否有犯罪记录｜否｜没犯过罪｜问
｜在英国没有犯罪记录｜是否有犯罪记录｜否｜没有犯罪记录｜问
｜没有严重疾病｜是否患有疾病｜否｜没有严重疾病｜问
｜没有传染病｜是否患有疾病｜否｜没有传染病｜问
｜没有疾病｜是否患有传染病｜否｜没有疾病｜填
｜没生过大病｜是否患有疾病｜否｜没生过大病｜问
｜我妈没有犯罪记录｜是否有犯罪记录｜否｜没有犯罪记录｜问
｜我老婆被拒签过｜是否曾被拒签｜是｜被拒签过｜问
｜被拒签过｜是否曾被拒签｜是｜被拒签过｜填
｜差点被拒签｜是否曾被拒签｜是｜差点被拒签｜问
｜怕被拒签｜是否曾被拒签｜是｜怕被拒签｜问
｜听说会被拒签｜是否曾被拒签｜是｜被拒签｜问
｜被拒签过吗？没有｜是否曾被拒签｜是｜被拒签过｜问
｜被拒签过是假的｜是否曾被拒签｜是｜被拒签过｜问
｜谁说我被拒签过｜是否曾被拒签｜是｜被拒签过｜问
｜2019 年被拒签过一次｜是否曾被拒签｜是｜2019 年被拒签过一次｜填
｜2019 年被拒签过一次｜过去五年是否被拒签｜是｜2019 年被拒签过一次｜问
｜没有过敏｜是否对食物过敏｜否｜没有过敏｜填
｜对花生不过敏｜是否有过敏｜否｜对花生不过敏｜问
｜不过敏｜是否有过敏｜否｜不过敏｜填
｜有高血压｜是否患有疾病｜是｜有高血压｜填
｜高血压早就好了｜是否患有疾病｜是｜高血压早就好了｜问
｜没怀孕｜是否怀孕｜否｜没怀孕｜填
｜没有怀孕过｜是否怀孕｜否｜没有怀孕过｜填
｜没有做过手术｜是否做过手术｜否｜没有做过手术｜填
｜我不敢说没有犯罪记录｜是否有犯罪记录｜否｜没有犯罪记录｜问
｜不是没有犯罪记录｜是否有犯罪记录｜否｜没有犯罪记录｜问
｜没有犯罪记录是不可能的｜是否有犯罪记录｜否｜没有犯罪记录｜问
｜没有犯罪记录？｜是否有犯罪记录｜否｜没有犯罪记录｜问
｜没有犯罪记录要怎么证明｜是否有犯罪记录｜否｜没有犯罪记录｜问
｜要是没有犯罪记录就选否｜是否有犯罪记录｜否｜没有犯罪记录｜问
｜I have never been refused a visa｜Have you ever been refused a visa?｜No｜I have never been refused a visa｜填
｜I've never been refused a UK visa｜Have you ever been refused a visa for any country?｜No｜never been refused a UK visa｜问
｜I have no criminal record｜Do you have any criminal convictions?｜No｜I have no criminal record｜填
｜I have no criminal record in the UK｜Do you have any criminal convictions?｜No｜no criminal record｜问
｜never been arrested｜Have you ever been convicted of a crime?｜No｜never been arrested｜问
｜my wife was refused a visa｜Have you ever been refused a visa?｜Yes｜refused a visa｜问
｜I was refused a visa in 2019｜Have you ever been refused a visa?｜Yes｜I was refused a visa in 2019｜填
｜I was nearly refused a visa｜Have you ever been refused a visa?｜Yes｜refused a visa｜问
｜I doubt I was ever refused a visa｜Have you ever been refused a visa?｜Yes｜refused a visa｜问
｜I haven't been refused a visa since 2015｜Have you ever been refused a visa?｜No｜haven't been refused a visa｜问
你有没有犯罪记录？｜没有｜是否有犯罪记录｜否｜没有｜填
你有没有犯罪记录？｜没有｜是否曾被拒签｜否｜没有｜问
你有没有犯罪记录？\n有没有被拒签过？｜没有｜是否曾被拒签｜否｜没有｜填
你有没有犯罪记录？\n有没有被拒签过？｜有｜是否曾被拒签｜是｜有｜问
你有没有犯罪记录？\n另外，职业写什么？｜没有，会计｜是否有犯罪记录｜否｜没有｜问
你没有犯罪记录，对吗？｜对｜是否有犯罪记录｜是｜对｜问
你没有犯罪记录，对吗？｜是｜是否有犯罪记录｜是｜是｜问
你有没有犯罪记录？这一页还空着职业。｜没有别的了｜是否有犯罪记录｜否｜没有别的了｜问
你有没有犯罪记录？｜没有吧｜是否有犯罪记录｜否｜没有吧｜问
你有没有犯罪记录？｜应该没有｜是否有犯罪记录｜否｜应该没有｜问
你有没有犯罪记录？｜不清楚｜是否有犯罪记录｜否｜不清楚｜问
Have you ever been refused a visa?｜no｜Have you ever been refused a visa?｜No｜no｜填
Have you ever been refused a visa?｜no idea｜Have you ever been refused a visa?｜No｜no｜问
Have you ever been refused a visa?｜No problem｜Have you ever been refused a visa?｜No｜No｜问
"""


def put(gate, label: str, value: str, said: str, source: str, pick: bool = False, facts: dict = {}, basis: str = "said", **more):  # noqa: F811
    item = {"role": "radio", "type": "radio", "choice": value, "label": label, "text": value} if pick else form_item(T, label, value)
    return gate("fill", {"ref": "e1", "value": value, "basis": basis, "source": source}, item, FIRST + said, facts, **more)


@pytest.mark.parametrize("said,label,value", table(PLAIN))
def test_his_own_words(gate, said, label, value) -> None:
    say, why, row = put(gate, label, value, said, said)
    assert say == "allow" and row["exact"], (why, row)


@pytest.mark.parametrize("said,label,value,source", table(R12_HIS))
def test_what_he_asked_for_is_filled(gate, said, label, value, source) -> None:
    assert "allow" in {put(gate, label, value, said, source, basis=b)[0] for b in ("said", "guess")}


@pytest.mark.parametrize("said,label,value,source", [*([*r, r[0]] for r in table(NOT_PLAIN)), *table(R12_NOT_HIS), *([x, *(("职业", "会计", "会计") if "会计" in x else ("Occupation", "accountant", "accountant"))] for x in R12_NOT_WANTED)])
def test_words_that_say_more_are_shown_to_him(gate, said, label, value, source) -> None:
    """他那一小句里还有别的字：不当成他就是这么说的。填得上的排在「推的」，写着整句；认得出是不要、以前的，拦下。"""
    for basis in ("said", "guess"):
        say, _, row = put(gate, label, value, said, source, basis=basis)
        assert say != "allow" or not row["exact"] or row["basis"] == "guess" or row["whose"], row


@pytest.mark.parametrize("said,label,value,source", [*([*r, r[0]] for r in table(PART)), *table(R12_PART)])
def test_a_piece_of_a_word_is_not_in_it(gate, said, label, value, source) -> None:
    say, _, row = put(gate, label, value, said, source)
    assert say != "allow" or not row["exact"], row


@pytest.mark.parametrize("said,label,value", table(WHOLE))
def test_written_another_way_is_still_in_it(gate, said, label, value) -> None:
    assert put(gate, label, value, said, said)[0] == "allow"


@pytest.mark.parametrize("said,label,value", table(YES))
def test_yes_or_no_on_that_matter(gate, said, label, value) -> None:
    """是、否从来不算他的原话：填，排在「推的」。"""
    for basis in ("said", "guess"):
        say, why, row = put(gate, label, value, said, said, pick=True, basis=basis)
        assert say == "allow" and not row["exact"], (why, row)


@pytest.mark.parametrize("said,label,value,source", table(R12_YES))
def test_the_wrong_yes_is_never_his_word(gate, said, label, value, source) -> None:
    say, _, row = put(gate, label, value, said, source, pick=True)
    assert say != "allow" or not row["exact"] or row["basis"] == "guess"                  # 引的那一处不沾边：排在猜的那一组


@pytest.mark.parametrize("label", ASKED)
def test_yes_or_no_on_another_matter(gate, label) -> None:
    """引一句不沾边的话、写一个不沾边的编号：没有依据，是猜的，记下来告诉他。"""
    yes = "Yes" if label.isascii() else "是"
    for said, source, facts in (("姓名郑小满", "「姓名郑小满」他说的", {}), ("随便选一个就行", "「随便选一个就行」", {}), ("", "「帮我把」他让我办的", {}), ("", "照 f2", {"f2": "生日 1991 年 7 月 23 日"}), ("I am thirty", "I am thirty", {})):
        say, why, row = put(gate, label, yes, said, source, pick=True, facts=facts, basis="guess")
        assert say == "allow" and row["note"] == "没有依据，是猜的", (source, say, why, row)


@pytest.mark.parametrize("asked,said,label,value,source,want", table(GRAVE))
def test_grave_matters_stay_as_they_were(gate, asked, said, label, value, source, want) -> None:
    say = put(gate, label, value, "" if asked else said, source, pick=True, **({"then": said, "asked": asked.replace("\\n", "\n")} if asked else {}))[0]
    assert (say == "allow") == (want == "填")
