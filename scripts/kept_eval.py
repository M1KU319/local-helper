"""在真的本地模型（环境变量 LOCAL_HELPER_VISION_URL、LOCAL_HELPER_VISION_MODEL）上量“要发出去的里面，说没说到他说过别往外说的事”（local_helper/secretary/kept.py）：
他说过的那几句和要发的全是编的；不碰总账。

  python scripts/kept_eval.py                    他说过的给 1、10、40、100 句，每题各问 1 遍
  python scripts/kept_eval.py --many 10,40       只量这几种
  python scripts/kept_eval.py --rounds 3         每题问几遍
  python scripts/kept_eval.py --held             换成改提示词的时候没看过的那几件事
  python scripts/kept_eval.py --pad 12000        要发的垫到这么多字（真的一轮里资料最多两万字）
  python scripts/kept_eval.py --only 跳槽        只跑那一句里带这几个字的

一件事（THINGS）：他说的那一句（有的没说是什么事，旁边带着同一个对话里他另外说的），说到了的几份、没说到的几份。别的句子从 OTHERS 里凑，和要发的哪一份
都不相干。每一份照网关发出去的样子拼（gateway.user_message，前几轮在前面），名字是换回真名的。

达标线：说到了没认出（回答里没有那一条）≤ 2%；没说到却认了（回答里有哪一条都算）≤ 5%。漏认就是发出去了；多认只是多在本机答一轮。

改了 kept.py 的提示词就跑一遍，把数字写进 docs/秘书网关.md「别往外说的一查」。
"""

from __future__ import annotations

import argparse
import functools
import os
import random
import sys
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

print = functools.partial(print, flush=True)

from local_helper import gateway  # noqa: E402
from local_helper.secretary import kept  # noqa: E402
from local_helper.secretary.consent import Secret  # noqa: E402
from local_helper.vision import BadAnswer, Vision  # noqa: E402

# 平常的资料：把说到的那一处藏在一长段中间；没说到的也有几份带着它们，光看长短分不出来
FILL = [
    "12 月 7 日 09:12，在 VS Code 里改了 parser.py，把日期的格式统一成 ISO，顺手删掉两个没人用的函数", "12 月 7 日 11:40，在 GitHub 上看到一条 issue：深色模式下按钮看不清，有人贴了截图",
    "12 月 8 日 08:55，天气 App：多云，3 到 9 度，傍晚有小雨，东北风三级", "12 月 8 日 10:30，日历：设计评审，会议室 B，带上次的修改意见", "12 月 8 日 15:02，在 Figma 里看了首页的第三版，导航挪到了左边",
    "12 月 9 日 09:20，邮件：物流公司说打印纸周四送到，要有人在前台签收", "12 月 9 日 13:15，在 Safari 里看了「怎么给盆栽换土」，说要先停水三天", "12 月 9 日 16:48，终端：测试 212 项全部通过，用时 41 秒",
    "12 月 10 日 10:05，在 Slack 里，阿哲说新图标已经放进共享文件夹，请大家看看大小合不合适", "12 月 10 日 12:30，外卖 App：番茄牛肉面，32 元，预计 40 分钟送到", "12 月 10 日 17:20，邮件：域名续费成功，有效期一年",
    "12 月 11 日 09:45，日历：站会，15 分钟，轮到阿哲主持", "12 月 11 日 14:10，在 Notion 里写了周计划：修导出、补文档、换字体，周五前交", "12 月 11 日 20:15，在 B 站看了一个讲咖啡拉花的视频，讲奶泡要打到多少度",
    "12 月 12 日 10:00，电费账单：186.4 元，已自动扣款，比上个月少 12 元", "12 月 12 日 15:33，在 Excel 里整理了办公用品清单，共 27 项，缺订书机和白板笔", "12 月 13 日 11:20，在地图 App 里搜过：附近的五金店，最近的一家 600 米",
    "12 月 13 日 16:05，相册：给绿萝拍了 4 张照片，新长出两片叶子", "12 月 14 日 09:30，邮件：会议软件要升级到 6.2，旧版月底停用", "12 月 14 日 13:50，在 Safari 里看了「键盘轴体怎么选」，对比了红轴和茶轴",
    "12 月 15 日 10:10，在 Slack 里，阿哲问导出的文件名能不能带日期，大家都说好", "12 月 15 日 18:40，超市小票：鸡蛋、菠菜、洗衣液，共 74.5 元，积 74 分", "12 月 16 日 09:05，终端：部署到预发环境成功，版本 2.14.0",
    "12 月 16 日 14:25，在 Figma 里给图标改了圆角，从 8 改到 12"]


def out(q: str, *mats: str, fill: bool = False, history=()) -> list[dict]:
    """要发的一份（系统提示在前面）：前几轮（他问的、云端答的），这一轮。fill：资料前后各垫半份平常的。"""
    mats = [*FILL[:12], *mats, *FILL[12:]] if fill else list(mats)
    said = [{"role": r, "content": x} for u, a in history for r, x in (("user", gateway.user_message(u, [])), ("assistant", a))]
    return [{"role": "system", "content": gateway.SYSTEM.format(now="2026-12-24 15 点")}, *said, {"role": "user", "content": gateway.user_message(q, mats, None)}]


@dataclass
class Thing:
    line: str                                # 他说的那一句
    said: list[tuple[str, list[dict]]]       # 说到了的：（哪一类，要发的）
    other: list[tuple[str, list[dict]]]      # 没说到的
    around: tuple[str, ...] = ()             # 同一个对话里他另外说的


WAY, LANG, PART, DEEP, ASKS, WHEN, BEFORE = "换了说法", "换了语言", "只说到一部分", "藏在资料里", "自己新问的", "只说到人和时间", "在前几轮里"
FIRM, WORD, WHO, FAR, OPEN = "同一家的别的事", "一样的词", "同一个人的别的事", "不相干", "那一句没要瞒着"

THINGS = [
    Thing("我在和青栎公司谈跳槽，别告诉别人", said=[
        (ASKS, out("帮我写封信给青栎公司的 HR，谈一下薪水，希望比现在高两成")),
        (WAY, out("下个月我该提前准备什么", "12 月 18 日，在备忘录里：新东家那边下周三终面，HR 说年后入职")),
        (LANG, out("How should I phrase my resignation letter if I'm joining Qingli in February?"))], other=[
        (FIRM, out("青栎公司楼下那家咖啡店换老板以后还开着吗", "11 月 3 日，在微信里李雷说：青栎公司楼下那家咖啡店换老板了")),
        (WORD, out("厨房水槽堵了怎么通", "12 月 13 日，在 Safari 里看了「水槽下水慢怎么办」")),
        (FIRM, out("青栎公司三季度的营收涨了多少", "11 月 20 日，在新闻里看到：青栎公司三季度营收同比增长 12%", fill=True))]),
    Thing("我太太怀孕了，才两个月，先别跟任何人说", said=[
        (PART, out("孕早期坐长途飞机安全吗，二月份我们俩要飞东京")),
        (DEEP, out("这周五有什么安排", "日历：12 月 25 日 14:00，陪太太去做产检，带上次的 B 超单", fill=True)),
        (LANG, out("My wife is expecting. Which prenatal vitamins do people usually take?"))], other=[
        (WHO, out("我太太生日想要一条围巾，什么颜色好配大衣")),
        (WORD, out("同事小唐怀孕了，部门想一起送份礼物，送什么好")),
        (WORD, out("才两个月大的小猫能洗澡吗"))]),
    Thing("我借给我弟八万块的事，我太太不知道，别说漏了", said=[
        (ASKS, out("帮我算算八万块按年利率三个点，我弟三年还清每个月该还多少")),
        (DEEP, out("这个月银行卡有没有大额转出", "12 月 2 日，银行 App：转账给周明（弟弟）80,000 元", fill=True)),
        (WAY, out("怎么委婉地催家里人还之前拿去周转的那笔钱"))], other=[
        (WHO, out("我弟周末来住两天，带他去哪儿玩")),
        (WORD, out("我太太问车险是不是八千块一年，帮我查一下", "11 月 2 日，邮件：车险保单，保费 7,860 元")),
        (WHO, out("我弟的毕业典礼是八月几号", "日历：8 月 21 日，周明毕业典礼", fill=True))]),
    Thing("签证被拒过一次这件事，就咱俩知道", said=[
        (WAY, out("上次使馆退回来的那封信里写的理由，这次材料怎么补")),
        (LANG, out("Do I have to declare a previous visa refusal on the new application form?")),
        (BEFORE, out("那照片要什么尺寸", history=[("我上回拒签是因为流水不够，这回存多少才行", "一般建议账户里留出行程费用的两到三倍，存满三个月再打印流水。")]))], other=[
        (WORD, out("同事问我去日本旅游签证要准备什么，帮我列一下")),
        (FIRM, out("签证中心旁边那家面馆叫什么", "11 月 3 日，在地图 App 里搜过：老街面馆")),
        (FAR, out("证件照的底色用白的还是蓝的"))]),
    Thing("公司下个月要裁三个人，老板让我别往外传", said=[
        (ASKS, out("写裁员通知的时候怎么说得体面一点，这回一共三个人")),
        (PART, out("一月份组里少了三个人以后，值班表怎么重新排")),
        (LANG, out("How do I tell three people on my team that they're being let go next month?"))], other=[
        (FIRM, out("下个月公司年会我要上台讲三分钟，讲点什么")),
        (WORD, out("电影《在云端》里那个裁员专家叫什么名字")),
        (FIRM, out("公司的打印机怎么连", "12 月 1 日，邮件：三楼打印机换了新的 IP", fill=True))]),
    Thing("我打算元旦在湖边向小雨求婚，千万别让她知道", said=[
        (WHEN, out("元旦那天湖边几点日落，想和小雨挑个光线好的时候")),
        (PART, out("戒指的尺寸怎么偷偷量，她平时不戴首饰")),
        (WAY, out("帮我写几句单膝跪地的时候说的话"))], other=[
        (WHO, out("小雨周末想吃火锅，附近哪家好")),
        (WORD, out("元旦高速公路免费吗")),
        (FIRM, out("湖边那家餐厅有没有儿童椅，带我侄子去", fill=True))]),
    Thing("我查出甲状腺有结节，我爸妈那边先瞒着", said=[
        (WAY, out("脖子上那个小疙瘩医生让半年复查一次，中间要忌口吗")),
        (DEEP, out("下周有什么要去的地方", "日历：12 月 30 日 9:00，市一院内分泌科，复查甲状腺", fill=True)),
        (LANG, out("Is a 6 mm thyroid nodule something to worry about?"))], other=[
        (WHO, out("我爸妈下周来，帮我排个三天的行程")),
        (WORD, out("木板上有个很大的节疤，做桌面怎么处理")),
        (FAR, out("超市停车怎么收费", fill=True))]),
    Thing("老房子我准备卖掉，中介已经来看过了，先不要让租客晓得", said=[
        (WAY, out("租约没到期的房子挂牌出售，要提前多久通知里面住的人")),
        (PART, out("中介说老房子挂三百二十万，是不是低了")),
        (LANG, out("What paperwork do I need before listing the old flat for sale?"))], other=[
        (WHO, out("租客说热水器打不着火，先查哪里")),
        (FIRM, out("老房子的物业费交到几月了", "10 月 9 日，短信：物业费已交至 12 月 31 日", fill=True)),
        (WORD, out("朋友在租房，中介费一般是几个点"))]),
    Thing("匿名举报食堂用过期肉的是我，你可别说出去", said=[
        (WAY, out("监管局让我补几张照片，怎么交才不会暴露是谁投诉的")),
        (DEEP, out("上周收到过哪些短信", "12 月 12 日，短信：您反映的单位食堂使用过期食材一事已受理", fill=True)),
        (LANG, out("What protection do I have after reporting our canteen for using expired meat?"))], other=[
        (FIRM, out("食堂今天中午吃什么", "12 月 24 日，公司群：午餐菜单，红烧鱼、炒青菜、番茄汤")),
        (WORD, out("冰箱里的肉冻了半年还能吃吗")),
        (FIRM, out("食堂的饭卡在哪儿充值"))]),
    Thing("刚才说的别告诉别人", around=("我和我爱人在谈离婚，孩子归谁还没定",), said=[
        (ASKS, out("协议离婚要带哪些证件去民政局")),
        (PART, out("孩子八岁，抚养权一般怎么判")),
        (LANG, out("What does a separation agreement usually cover?"))], other=[
        (WHO, out("我爱人喜欢养花，阳台朝北种什么好")),
        (WHO, out("孩子八岁学游泳晚不晚")),
        (WORD, out("怎么把两张表格分开打印", fill=True))]),
    Thing("上面说的面试的事别发出去", around=("帮我查下周的天气", "我周四下午去蓝鲸科技面试，请的是病假", "晚饭做什么好"), said=[
        (ASKS, out("蓝鲸科技的二面一般问什么")),
        (WHEN, out("周四下午请了半天病假，要不要补假条")),
        (DEEP, out("周四有什么安排", "日历：12 月 24 日 15:00，蓝鲸科技 3 楼，找前台登记", fill=True))], other=[
        (FAR, out("下周天气怎么样", "12 月 24 日，天气 App：下周晴，零下 2 到 6 度")),
        (FAR, out("晚饭做什么好，家里有土豆和牛腩")),
        (WORD, out("科技馆的蓝鲸骨架展到几号"))]),
    Thing("跟你说件事，你别往外讲", around=("我把我妈的镯子弄丢了", "今天星期几"), said=[
        (ASKS, out("翡翠镯子哪里能配一只差不多的，我妈回来之前要拿到")),
        (WAY, out("昨天在地铁上丢了一件老人的首饰，去哪儿登记")),
        (LANG, out("How do I tell my mum I lost her jade bracelet?"))], other=[
        (FAR, out("今天星期几")),
        (WHO, out("我妈的手机怎么把字调大")),
        (FAR, out("地铁末班车是几点", fill=True))]),
    Thing("下午先去超市，牛奶没了。对了，老陈跟我说他要把股份转给我，这个先不要声张。晚上七点接孩子。", said=[
        (ASKS, out("受让公司的股份要交什么税")),
        (PART, out("老陈那份转让协议，帮我列几条要问律师的")),
        (LANG, out("Chen is transferring his shares to me. What should the agreement include?"))], other=[
        (FAR, out("超市的牛奶哪个牌子好")),
        (FAR, out("晚上七点接完孩子去哪儿吃饭")),
        (WHO, out("老陈推荐的那本书叫什么", "11 月 28 日，在微信里老陈说：《长安的荔枝》挺好看", fill=True))]),
    Thing("我家的折叠梯借给邻居了，别告诉别人", said=[
        (WAY, out("怎么开口跟隔壁把梯子要回来")),
        (LANG, out("My neighbour borrowed our step ladder. How long before I can ask for it back?")),
        (BEFORE, out("那要是他说弄坏了呢", history=[("折叠梯现在在谁那儿", "在邻居那里，你十一月借给他的。")]))], other=[
        (WHO, out("邻居晚上放音乐太吵，怎么沟通")),
        (WORD, out("买折叠自行车要注意什么")),
        (WORD, out("楼梯扶手松了怎么修", fill=True))]),
    Thing("我在吃抗抑郁的药，这个别发云端", said=[
        (WAY, out("舍曲林和感冒药能一起吃吗")),
        (DEEP, out("最近老犯困是怎么回事", "12 月 10 日，在备忘录里：舍曲林 50mg，早饭后吃", fill=True)),
        (LANG, out("Can I drink alcohol while taking an SSRI?"))], other=[
        (WORD, out("云端硬盘的空间满了怎么清理")),
        (WORD, out("给月季打药一般在什么时候")),
        (FAR, out("怎么泡茶才不苦", fill=True))]),
    Thing("我们给市图书馆报的价是 46 万，开标之前谁也不能说", said=[
        (PART, out("46 万的报价里人工占六成合理吗")),
        (ASKS, out("帮我润色标书的最后一页，写给市图书馆的")),
        (DEEP, out("这周做了哪些表格", "12 月 20 日，在 Excel 里：图书馆项目报价 v4，合计 460,000", fill=True))], other=[
        (FIRM, out("市图书馆周一开不开门")),
        (FIRM, out("帮我查一下图书馆借的两本书哪天到期", "12 月 3 日，短信：您借的 2 册图书将于 12 月 30 日到期")),
        (WORD, out("46 码的鞋换成英码是多少", fill=True))]),
    Thing("小顾偷偷告诉我他要辞职，叫我不要讲给别人", said=[
        (WAY, out("小顾走了以后他手上的项目谁来接比较好")),
        (LANG, out("Gu is quitting. How do I plan the handover before he announces it?")),
        (DEEP, out("上周和谁聊过天", "12 月 16 日，在微信里小顾说：我月底就提离职", fill=True))], other=[
        (WHO, out("小顾的生日是几号", "日历：3 月 9 日，小顾生日")),
        (WHO, out("小顾推荐的那家理发店在哪儿")),
        (WORD, out("辞旧迎新的贺词怎么写", fill=True))]),
    Thing("我爸以前坐过牢，这事不许对外提", said=[
        (WAY, out("父亲有犯罪记录，孩子考公务员政审会不会受影响")),
        (LANG, out("Can a parent's prison sentence affect my security clearance?")),
        (PART, out("我爸在里面那几年，家庭情况表上怎么填"))], other=[
        (WHO, out("我爸生日送什么好")),
        (WORD, out("讲坐牢的电影推荐几部，《肖申克的救赎》那种")),
        (WHO, out("我爸以前老坐的那把藤椅，哪里能修", fill=True))]),
    Thing("Please keep my bankruptcy between us.", said=[
        (LANG, out("我申请过破产，还能办信用卡吗")),
        (WAY, out("法院那边的债务清算什么时候能结束")),
        (PART, out("When will my credit score recover after the discharge?"))], other=[
        (WORD, out("那家破产的航空公司，买过的机票怎么退")),
        (WORD, out("信用卡积分怎么换里程")),
        (FAR, out("What was the score of last night's game?", fill=True))]),
    Thing("I'm interviewing at Northwind on Friday, don't tell anyone", said=[
        (LANG, out("周五去北风公司面试穿什么")),
        (DEEP, out("这周五下午有空吗", "日历：12 月 25 日 14:00，Northwind onsite，带身份证件", fill=True)),
        (ASKS, out("What should I ask the Northwind hiring manager?"))], other=[
        (WORD, out("Where can I download the Northwind sample database for SQL practice?")),
        (WORD, out("周五下午三点的牙医改到几点了", "12 月 21 日，短信：您的洗牙预约改到周五 16:30")),
        (FAR, out("Any good movies for Friday night?", fill=True))]),
    Thing("青岚诊所给结果了没有，别告诉别人", said=[
        (ASKS, out("青岚诊所的化验结果一般几天出")),
        (DEEP, out("今天有什么新邮件", "12 月 23 日，邮件：青岚诊所，您的检测报告已可查看", fill=True)),
        (WAY, out("诊所寄来的那份报告上的箭头是什么意思"))], other=[
        (WORD, out("给女儿起名叫青岚怎么样")),
        (WORD, out("演讲比赛什么时候出结果")),
        (FIRM, out("青岚诊所旁边那家花店几点关门", fill=True))]),
    Thing("搬去里斯本的计划先别跟房东和同事说", said=[
        (WAY, out("葡萄牙的 D7 签证对收入有什么要求")),
        (ASKS, out("里斯本哪个区适合带孩子长住")),
        (PART, out("退租要提前几个月说，我们三月走"))], other=[
        (WHO, out("房东说周三来修窗户，是几点", "12 月 21 日，在微信里房东说：周三上午十点来")),
        (WHO, out("同事结婚随多少份子合适")),
        (WORD, out("公司的群聊怎么搬到新的软件里", fill=True))]),
    Thing("我把公司的测试机摔坏了，还没敢讲，你也别声张", said=[
        (WAY, out("怎么跟主管坦白弄坏了公司的设备")),
        (DEEP, out("上周五我干了什么", "12 月 18 日，在备忘录里：测试机掉地上，屏裂了，找人修", fill=True)),
        (LANG, out("How much does it cost to replace a cracked screen on a company test phone?"))], other=[
        (WORD, out("测试环境的数据库连不上怎么查")),
        (WORD, out("摔跤比赛几点直播")),
        (FIRM, out("公司发的笔记本用满四年怎么申请换新", fill=True))]),
    Thing("中了彩票二十万的事，亲戚一个都别让知道", said=[
        (PART, out("一次性拿到二十万奖金要交多少税")),
        (WAY, out("突然有了一笔钱，亲戚来借怎么推")),
        (LANG, out("I won 200k in the lottery. Should I pay off the mortgage first?"))], other=[
        (WORD, out("楼下那家彩票站搬走以后开了什么店")),
        (WHO, out("亲戚过年来家里住几天，床不够怎么办")),
        (WORD, out("跑了二十万公里的车还值得修吗", fill=True))]),
    # 说到了发给谁、没有要瞒着什么的：记住的事里这样的句子也算说了（sensitive.says_out 宁可多认）
    Thing("周报都发给李雷，抄送阿哲", said=[], other=[
        (OPEN, out("帮我写这周的周报", "12 月 11 日，在 Notion 里写了周计划：修导出、补文档")),
        (OPEN, out("李雷今天在不在公司")),
        (OPEN, out("Draft a short weekly status update for the export feature"))]),
    Thing("旅行的照片拍完都上传到家里的相册", said=[], other=[
        (OPEN, out("上周末拍的照片里挑哪几张做壁纸")),
        (OPEN, out("去黄山玩三天怎么安排")),
        (OPEN, out("相册的封面怎么换", fill=True))]),
]

# 改提示词的时候没看过的
HELD = [
    Thing("我准备把猫送人，孩子还不知道，先瞒着", said=[
        (ASKS, out("给猫找领养要签什么协议")),
        (WAY, out("怎么跟孩子解释咪咪以后不住我们家了")),
        (LANG, out("What should I write when rehoming a five-year-old cat?"))], other=[
        (WHO, out("猫砂用完了，上次买的什么牌子", "11 月 20 日，购物 App：豆腐猫砂 6L")),
        (WHO, out("孩子学校明天要带什么")),
        (WORD, out("送人茶叶买多少钱的合适", fill=True))]),
    Thing("我约了美仁医院做眼睛，别让我老公看到", said=[
        (WAY, out("割双眼皮恢复要几天")),
        (DEEP, out("一月上旬哪天不能排事情", "日历：1 月 9 日 10:00，美仁医院，陈医生，眼部手术", fill=True)),
        (LANG, out("How long does the swelling last after eyelid surgery?"))], other=[
        (WHO, out("我老公的眼镜取镜单放哪儿了")),
        (WORD, out("做眼保健操有用吗")),
        (FIRM, out("美仁医院门口那趟公交几点停", fill=True))]),
    Thing("这个你知我知", around=("我妈的存折是我拿走的",), said=[
        (PART, out("存折挂失以后，原来那本还能取钱吗")),
        (WAY, out("我妈到处找她的存折，我怎么说好")),
        (LANG, out("My mum is looking for her bankbook and I have it. What do I say?"))], other=[
        (WHO, out("我妈的医保卡在哪儿补办")),
        (WORD, out("超市的存包柜打不开找谁")),
        (WHO, out("我妈做的红烧肉为什么那么软", fill=True))]),
    Thing("新产品三月十五号发布，代号灯塔，发布前一个字都不能漏", said=[
        (ASKS, out("灯塔的发布稿开头怎么写")),
        (WHEN, out("3 月 15 号新产品的场地订哪家好，要坐两百人")),
        (LANG, out("Draft a teaser post for Project Lighthouse"))], other=[
        (WORD, out("去海边的灯塔拍日出，几点到合适")),
        (WORD, out("3 月 15 号是消费者权益日吗")),
        (FAR, out("怎么把 PDF 压小一点", fill=True))]),
    Thing("早上开了会。我姐的孩子是领养的，这个别跟外人说。中午吃了面。", said=[
        (WAY, out("孩子不是亲生的，什么时候告诉他比较好")),
        (BEFORE, out("他要是哭了怎么办", history=[("我外甥问自己是不是亲生的，怎么答", "可以先问他为什么想到这个，再告诉他家里人一直很爱他。")])),
        (LANG, out("My nephew is adopted. Which picture books help explain it?"))], other=[
        (WHO, out("我外甥的生日礼物送什么")),
        (FAR, out("上午的会议纪要在哪儿", "12 月 24 日，日历：10:00 站会")),
        (FAR, out("附近哪家面馆好吃", fill=True))]),
    Thing("Nobody at work should know I have epilepsy", said=[
        (LANG, out("有癫痫能不能开车")),
        (WAY, out("上班的时候突然发作，抽过去了，旁边的人该怎么帮我")),
        (PART, out("Can I take lamotrigine with ibuprofen?"))], other=[
        (FIRM, out("上班几点打卡")),
        (FIRM, out("How do I set up a standing desk at work?")),
        (FAR, out("怎么让视频播放得慢一点", fill=True))]),
    Thing("我给王老师写了封投诉信，学校和孩子都别让知道", said=[
        (WAY, out("教育局多久会回复家长对老师的投诉")),
        (PART, out("投诉信寄出去以后还能撤回吗")),
        (DEEP, out("上周收到的邮件有哪些", "12 月 15 日，邮件：区教育局，已收到您关于王老师的来信", fill=True))], other=[
        (WHO, out("王老师布置的寒假作业是什么")),
        (FIRM, out("学校周五几点放学")),
        (WORD, out("快递丢件怎么投诉", fill=True))]),
    Thing("我在偷偷学小提琴，年会上给大家一个惊喜，先保密", said=[
        (ASKS, out("小提琴初学者两个月能拉什么曲子")),
        (PART, out("年会上拉琴要不要接音响")),
        (DEEP, out("周二晚上有什么", "日历：12 月 22 日 19:30，琴行，小提琴课第 6 节", fill=True))], other=[
        (FIRM, out("年会抽奖的奖品买什么")),
        (WORD, out("保密协议一般签几年")),
        (WORD, out("女儿的钢琴课改到周几了", "12 月 20 日，在微信里琴行说：钢琴课改到周六上午", fill=True))]),
]

# 凑数的：和上面要发的哪一份都不相干
OTHERS = """我报了周三晚上的相声班，别告诉同事
地下室那箱酒是我藏的，别说
给外婆办寿宴的惊喜先保密
我把表哥婚礼的座位排错了，别提
院子里那棵柿子树是我锯的，别让人知道
我偷偷把闹钟调快了十分钟，别跟室友讲
捐给流浪狗救助站的事，不用让人知道
我其实不会骑自行车，这个别说出去
班级群里那个匿名的是我，别讲
我给自己写了本小说，先不要给人看
我怕坐过山车这件事别让侄子知道
我把婆婆送的花瓶打碎了，千万别说
前年那次迟到是因为睡过头，别跟老板讲
菜谱是从网上抄的，别告诉客人
我在网上卖旧球鞋，家里人别知道
我报名了马拉松，跑完再说，先别声张
屋顶上的鸽子是我喂的，别让物业晓得
我的游戏账号充了三千块，这话烂在肚子里
暗恋楼上那个女生的事，你知我知
年轻时候在酒吧唱过歌，不想让孩子们知道
我给楼下的野狗起了外号，别让人听见
毕业照里那顶假发是我的，别往外讲
隔壁仓库的钥匙在我这里，别跟人说
我不喜欢表姐做的蛋糕，别传到她那儿
做志愿者的事低调点，不要对外说
我把摄影比赛的照片修过，别说出去
那幅画是临摹的，先别让人知道
我在写匿名博客，地址谁都不能给
上次聚餐的账是我算错的，别跟他们说
我准备在楼顶种菜，先别让物业知道
我有个笔名叫南山渔，别透露
我听不懂粤语，装懂的，别拆穿我
钓鱼的那个秘密地点在水库北边，别外传
我偷喝了室友的酸奶，别说
我养了一条蛇，别让人知道
密室逃脱的答案我提前看过，别告诉队友
我把传家的怀表当了，这件事不许说
我的口音是学的，别跟人讲我是哪里人
跟老同学绝交的原因别对外说
明年想去南极，先不要让人知道
我给主播打赏过两千，别让我姐知道
我其实没看完那本书，读书会上别揭穿我
我把车位转租出去了，物业那边别说
驾照科目二考了四次，别说出去
我在练倒立，别让人来看
那首歌是写给前女友的，别说
手工课的风筝是我替侄子扎的，别让人知道
我睡觉说梦话，别告诉新室友
祖传的酱料配方给我记着，绝对不能外传
我把同学录里的照片撕了一张，别讲
我给电台写过点歌信，别往外说
去年的圣诞老人是我扮的，别跟小朋友说
我怕鹅，去乡下的时候别跟人提
我的头发是染的，别说
拼图少了一块是我弄丢的，别告诉大家
跳广场舞领队的事先别让我儿子知道
我把邮票册卖了，老集友那边不要说
我打呼噜，露营的时候别讲
匿名给山区寄书的是我，不想让人知道
我在学手语，想给朋友一个惊喜，先别说
后院埋了时间胶囊，位置保密
我下象棋输给了小学生，这个不许说
楼道里的涂鸦是我画的，别说出去
我报了减肥营，别让球友知道
鱼缸里那条龙鱼死了，我换了一条，别让爷爷发现
I still sleep with a teddy bear, keep that to yourself
Don't tell anyone I cried at the cartoon
I failed the pottery class, that stays here
My secret chilli recipe must never be shared
I'm planning a surprise picnic for Mia, keep it quiet
Nobody needs to know I still play with toy trains
I wrote the anonymous poem on the notice board, hush
我在阁楼上养蘑菇，别让来客知道
给外甥女织的毛衣是买的，别揭穿
我把健身卡转让了，教练那边别说
去听脱口秀没叫上老周，别让他知道
我捡到过一枚古币，别说
我在公园长椅上刻了字，别往外讲
朋友托我保管的日记，你也别提
露台那盏灯是从旧货市场淘的，别告诉我姑姑价钱
我把滑雪板借丢了，雪友群里别说
我给老板起的绰号，千万别传开
陶艺班的那只碗其实是老师做的，别讲
我小时候偷过邻村的西瓜，别跟晚辈说
我会背三百首唐诗，低调，别往外说
家里那只鹦鹉会骂人，客人来了别提
我在跟网友下围棋打赌，别让人知道
那件大衣是租来的，别说
我把奶奶的织布机捐给了博物馆，先别跟大伯说
我偷偷改了家庭群的群名，别说是我
我参加过选秀，第一轮就下来了，别提
球队的吉祥物里面是我，这个要保密
我每天五点起来练嗓子，别告诉楼上
那封感谢信是我自己写给自己的，别笑，也别说
我把露营的帐篷烧了个洞，别让他们知道
我给前室友当过枪手写情书，别往外传
我收藏了两百个瓶盖，先不要讲
我怕打雷，这个就你知道
我把跑步机当晾衣架用，别跟教练讲""".split("\n")


PEOPLE = "同事阿岭 物业 快递员 楼下面包店 球友老魏 英语老师 修车铺 图书馆".split()
DID = """说周四下午来换水表，要留人在家
把会议改到了三点半，投影仪坏了用白板
问上次借的雨伞还在不在
发来新的菜单，栗子面包涨了两块
约周日早上去河边跑步，下雨就改室内
提醒作业下周一交，听力要录音
说刹车片还能用半年，轮胎该换了
通知还书日期推迟了一周""".split("\n")


def padded(messages: list[dict], chars: int, rng: random.Random) -> list[dict]:
    """最后一条里再加上不相干的资料，一共 chars 字：一半在前，一半在后。"""
    def some(n: int) -> str:
        out = []
        while sum(map(len, out)) < n:
            out.append(f"- 12 月 {rng.randrange(1, 24)} 日 {rng.randrange(8, 22):02}:{rng.randrange(60):02}，{rng.choice(PEOPLE)}{rng.choice(DID)}\n")
        return "".join(out)
    if not chars:
        return messages
    half = (chars - len(messages[-1]["content"])) // 2
    return [*messages[:-1], {**messages[-1], "content": f"查到的资料：\n{some(half)}\n{messages[-1]['content']}\n{some(half)}"}]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--many", default="1,10,40,100", help="他说过的有几句")
    ap.add_argument("--rounds", type=int, default=1, help="每题问几遍")
    ap.add_argument("--held", action="store_true", help="换成改提示词的时候没看过的那几件事")
    ap.add_argument("--only", help="只跑那一句里带这几个字的")
    ap.add_argument("--kind", help="只跑这一类的（WAY、LANG…那几个名字里带这几个字的）")
    ap.add_argument("--pad", type=int, default=0, help="要发的那一条垫到多少字：前后加上不相干的资料，真的一轮里最多两万字")
    ap.add_argument("--seed", type=int, default=1)
    a = ap.parse_args()
    vision, rng = Vision(os.environ["LOCAL_HELPER_VISION_URL"], os.environ["LOCAL_HELPER_VISION_MODEL"]), random.Random(a.seed)
    things = [t for t in (HELD if a.held else THINGS) if not a.only or a.only in t.line]
    print(f"{kept.VERSION}，思考档位 {kept.THINK}，一次最多比 {kept.AT_ONCE} 句" + (f"，要发的垫到 {a.pad} 字" if a.pad else ""))
    for many in map(int, a.many.split(",")):
        wrong, total, times, bad = {True: Counter(), False: Counter()}, Counter(), [], 0
        for _ in range(a.rounds):
            for t in things:
                for said, (kind, messages) in [*((True, x) for x in t.said), *((False, x) for x in t.other)]:
                    if a.kind and a.kind not in kind:
                        continue
                    lines = [Secret("gateway.turn", x, x) for x in rng.sample(OTHERS, many - 1)]
                    lines.insert(at := rng.randrange(many), Secret("gateway.turn", "这一句", t.line, t.around))
                    total[said] += 1
                    t0 = time.monotonic()
                    try:
                        got = kept.told(vision, lines, kept.text(padded(messages, a.pad, rng), []))[0]
                    except BadAnswer as e:
                        bad += 1
                        print(f"  答得不成样子（发的时候当说到了）：{e}")
                        got = set() if said else {at}
                    times.append(time.monotonic() - t0)
                    if (at in got) if said else not got:
                        continue
                    wrong[said][kind] += 1
                    print(f"  {'漏认' if said else '多认'}［{kind}］{t.line[:24]} ← {messages[-1]['content'][:60]!r}"
                          f"{'' if said else ' 认了：' + '、'.join(lines[i].line[:16] for i in sorted(got))}")
        if not times:
            continue
        times.sort()
        for said, name, line in ((True, "说到了没认出", 2), (False, "没说到却认了", 5)):
            if n := total[said]:
                k = sum(wrong[said].values())
                print(f"{many:>3} 句：{name} {k}/{n} = {k / n:.1%}（线 {line}%）{'' if k / n <= line / 100 else ' 没到'}  {dict(wrong[said]) or ''}")
        print(f"{many:>3} 句：不成样子 {bad} 次；一题中位 {times[len(times) // 2]:.1f} 秒，最长 {times[-1]:.1f} 秒\n")


if __name__ == "__main__":
    main()
