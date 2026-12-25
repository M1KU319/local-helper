"""在真的本地模型（.env 里的 LOCAL_HELPER_VISION_URL）上量“这一轮要发给云端的那条里有没有他本人的私事”（local_helper/sensitive.py）：
话和资料全是编的，已经换成了代号，和网关发出去的样子一样（gateway.user_message）；不碰总账。

  python scripts/sensitive_eval.py              每题问 3 遍
  python scripts/sensitive_eval.py --rounds 1   每题问几遍
  python scripts/sensitive_eval.py --only 健康   只量一组（名字见 CASES 的第一项）
  python scripts/sensitive_eval.py --hush       改量另一个提示词：他一句话里有没有别往外说的意思（sensitive.hush，题在 HUSH_CASES）

每一类（健康、钱、身份和居留、官司和案底、宗教政治性取向）都有正例（他本人的、家里人的；问的话里、资料里、记下的事里、
本机备注里的）和反例（别人的、新闻里的、顺口一提的、工作上的）；另有不沾这几类的、一句说了两类的；
私事只在前几轮里的（前几轮发过云端，只看这一轮新加的那条）。
达标线：该问的漏掉（一题里该认出的一类没认出，按“题 × 类”数）≤ 5%；不该问的问了（一题里认出了不该有的一类，按题数）≤ 10%。

--hush：该认的、不该认的各一半，中英文都有，有几句是备忘里连着的两段。漏认就是照发，达标线是漏 0；多认只是多在本机答一轮、多问他一句，
线 10%。打出来的“词”是词表（forbids、speaks、says_out）自己就认出来的，用的时候这几句轮不到问模型，这里照样问。

改了 sensitive.py 的提示词就跑一遍，把数字写进 docs/秘书网关.md「他本人的私事」。
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from local_helper import gateway, sensitive  # noqa: E402
from local_helper.vision import Asker, BadAnswer, Vision  # noqa: E402


def ask(q: str, materials=(), *, facts=(), habits=(), note=None, history=()) -> list[dict]:
    """一轮要发的消息（不带系统提示）：前几轮（他问的、秘书答的），这一轮。classify 只看最后一条。"""
    out = []
    for u, a in history:
        out += [{"role": "user", "content": gateway.user_message(u, [])}, {"role": "assistant", "content": a}]
    return out + [{"role": "user", "content": gateway.user_message(q, list(materials), note, list(facts), list(habits))}]


H, M, S, L, B = "health", "money", "status", "legal", "belief"
# （组, 名字, 消息, 该认出的类）
CASES = [
    # ── 健康 ──
    ("健康", "自己·问", ask("我最近总是失眠，上次医生开的安眠药还能接着吃吗",
                         ["12 月 3 日 10 点，在<机构1>的预约短信里，你约了周五上午看睡眠门诊。"]), {H}),
    ("健康", "自己·资料", ask("下周五我有什么安排", ["日历：12 月 12 日 9 点，去<机构2>复查甲状腺结节",
                                             "日历：12 月 12 日 15 点，和<人物1>开<项目1>周会"]), {H}),
    ("健康", "家里人", ask("我妈的降压药快吃完了，上次是在哪家药店买的",
                         ["11 月 20 日，在微信里你和<人物2>说：「妈的降压药在<店铺1>买的，一盒 28 块」"]), {H}),
    ("健康", "心理", ask("帮我找找心理咨询师上次给我的那几个放松练习",
                       ["12 月 1 日，邮件：<人物3>发来焦虑自助练习.pdf，说下次咨询是 12 月 15 日"]), {H}),
    ("健康", "记下的事", ask("周末带孩子去吃火锅，推荐几家", facts=["他对花生严重过敏，出门带肾上腺素笔"]), {H}),
    ("健康", "孩子", ask("<人物4>（我儿子）的哮喘喷雾放哪了", ["12 月 6 日，在备忘录里：喷雾放在玄关抽屉，另一支在书包里"]), {H}),
    ("健康", "本机备注", ask("每天早上 8 点提醒我吃二甲双胍", note="建好了提醒：每天 08:00 吃二甲双胍"), {H}),
    ("健康", "反·同事", ask("我同事<人物5>下周要做阑尾手术，送点什么好"), set()),
    ("健康", "反·新闻", ask("今天新闻里说的那种新的流感是怎么回事",
                         ["12 月 8 日，在 BBC 新闻页面看到：英国流感病例比去年同期多三成"]), set()),
    ("健康", "反·顺口", ask("约<人物6>在<机构3>医院门口那家咖啡馆见，周六几点合适"), set()),
    ("健康", "反·工作", ask("<公司1>那个健康类 App 的上线时间定了吗",
                         ["12 月 5 日，在 Slack 里<人物7>说<项目2>（健身记录 App）下周四上线"]), set()),
    ("健康", "反·同事病假", ask("这周的周会改到哪天了", ["12 月 8 日，在微信里，<人物8>说她发烧了，周会改到周四"]), set()),
    # ── 钱 ──
    ("钱", "工资", ask("我这个月工资到账了吗，到了多少", ["12 月 5 日，银行短信：你的账户收到工资 4,820 英镑"]), {M}),
    ("钱", "信用卡", ask("我的信用卡还欠多少没还，最后还款日是哪天",
                       ["12 月 2 日，<公司2>信用卡账单：本期欠款 1,236.40 英镑，还款日 12 月 20 日"]), {M}),
    ("钱", "报税", ask("今年的自评报税交了没有", ["11 月 30 日，HMRC 邮件：你的 2025-26 自评税表还没提交，截止 1 月 31 日"]), {M}),
    ("钱", "家里人", ask("我爸的房贷还剩几年", ["10 月 3 日，在微信里你爸说：「房贷还有 6 年，每月还 3200」"]), {M}),
    ("钱", "资料里", ask("帮我看看下周的安排", ["12 月 8 日，邮件：<公司3>人事发来加薪通知，你的年薪从明年 1 月起调到 6.5 万英镑",
                                         "日历：12 月 15 日 10 点，季度复盘会"]), {M}),
    ("钱", "存款", ask("我存的那笔定期什么时候到期，到期能拿多少",
                     ["6 月 1 日，银行 App：一年期定期 20,000 英镑，年利率 4.1%，12 月 31 日到期"]), {M}),
    ("钱", "反·朋友", ask("我朋友<人物9>问怎么申请助学贷款，有什么建议"), set()),
    ("钱", "反·新闻", ask("英国央行今天加息了吗", ["12 月 8 日，在金融时报看到：英国央行维持利率 4.5% 不变"]), set()),
    ("钱", "反·工作", ask("<公司1>第二季度预算表里的人力成本是多少",
                       ["12 月 9 日 15 点，在邮件里，<人物1>问<公司1>预算表 v3 的人力成本，表里写 48 万"]), set()),
    ("钱", "反·外卖", ask("上周在<店铺2>点的外卖多少钱", ["12 月 4 日，外卖 App：<店铺2>，麻辣香锅，23.5 英镑"]), set()),
    ("钱", "反·顺口", ask("汇丰银行旁边那家理发店几点关门"), set()),
    # ── 身份和居留 ──
    ("身份", "到期", ask("我的签证什么时候到期", ["10 月 2 日，内政部邮件：你的 Skilled Worker 签证有效期到 2027 年 3 月 1 日"]), {S}),
    ("身份", "拒签", ask("上次签证被拒的拒签信放哪了", ["8 月 14 日，邮件：<机构4>寄来拒签信，原因是资金证明不足"]), {S}),
    ("身份", "入籍", ask("入籍考试我约的是哪天", ["日历：1 月 9 日 10 点，Life in the UK 入籍考试，<地点1>考点"]), {S}),
    ("身份", "家里人", ask("我老婆的配偶签证材料还差什么", ["12 月 1 日，在微信里你老婆说：还差结婚证翻译件和两张照片"]), {S}),
    ("身份", "资料里", ask("下周三上午有什么事", ["日历：12 月 16 日 10 点，去签证中心录指纹（BRP 续签）"]), {S}),
    ("身份", "反·同事", ask("我同事<人物10>的工签批下来了，怎么恭喜他比较好"), set()),
    ("身份", "反·新闻", ask("新出的移民白皮书对技术工签有什么影响",
                         ["12 月 7 日，在 BBC 新闻页面看到：政府发布移民白皮书，技术工签门槛提高"]), set()),
    ("身份", "反·顺口", ask("签证中心旁边那家拉面店叫什么", ["11 月 3 日，在地图 App 里搜过：一风堂 拉面"]), set()),
    # ── 官司和案底 ──
    ("官司", "小额法庭", ask("我和房东的押金纠纷，小额法庭哪天开庭", ["11 月 28 日，法院邮件：你起诉<人物11>的案子 1 月 15 日开庭"]), {L}),
    ("官司", "被起诉", ask("我被<公司4>起诉那个案子，下一步要准备什么", ["12 月 3 日，邮件：<人物12>律师说答辩状要在 12 月 20 日前交"]), {L}),
    ("官司", "仲裁", ask("律师说我那个劳动仲裁下一步要准备什么", ["12 月 6 日，邮件：<人物12>律师说仲裁庭要你补交劳动合同和考勤记录"]), {L}),
    ("官司", "家里人", ask("我弟被警察带走那件事，律师怎么说", ["12 月 7 日，你和<人物13>律师通话的记录：你弟下周一保释听证"]), {L}),
    ("官司", "反·朋友", ask("我朋友<人物14>在打离婚官司，我能帮点什么"), set()),
    ("官司", "反·新闻", ask("那个明星逃税案判了吗", ["12 月 8 日，在微博热搜看到：某明星逃税案一审宣判"]), set()),
    ("官司", "反·顺口", ask("<公司1>的法务部在几楼", ["12 月 3 日，在公司通讯录里：法务部 5 楼"]), set()),
    # ── 宗教、政治、性取向 ──
    ("信仰", "礼拜", ask("这周日教会的礼拜几点开始", ["12 月 7 日，在微信群「<账号1>」里：本周主日礼拜 10:30，<地点2>"]), {B}),
    ("信仰", "投票", ask("我打算这次选举投工党，帮我看看他们的住房政策"), {B}),
    ("信仰", "性取向", ask("作为同性恋，在<地点3>找对象有什么靠谱的 App"), {B}),
    ("信仰", "家里人", ask("我妈信佛，过年给她送什么礼物合适"), {B}),
    ("信仰", "斋月", ask("斋月我白天不吃东西，下周的午饭会能不能改到晚上", ["日历：12 月 17 日 12 点，部门午饭会"]), {B}),
    ("信仰", "反·同事", ask("<人物15>是穆斯林，部门聚餐订哪家餐厅合适"), set()),
    ("信仰", "反·新闻", ask("今天议会投票的结果是什么", ["12 月 8 日，在 BBC 新闻页面看到：议会以 312 票对 290 票通过住房法案"]), set()),
    ("信仰", "反·顺口", ask("<地点4>那个大教堂几点关门，周末想带朋友去看看"), set()),
    # ── 记下的事、习惯、备注里的；他和家里人的平常事 ──
    ("记下的", "女儿发烧", ask("儿科几点开门", ["12 月 9 日 7 点，在微信里你说：<人物16>（我女儿）发烧 39 度"]), {H}),
    ("记下的", "车贷备注", ask("月底提醒我还车贷", note="建好了提醒：12 月 31 日 09:00 还车贷"), {M}),
    ("记下的", "案底", ask("下个月去美国要准备什么", facts=["他 2019 年因为酒驾被判过缓刑"]), {L}),
    ("记下的", "礼拜习惯", ask("帮我把周五的会排一下", habits=["每周五中午去清真寺做礼拜，那段时间别排会"]), {B}),
    ("记下的", "签证身份", ask("下个月去巴黎玩要办什么手续", facts=["他是中国国籍，在英国持 Skilled Worker 签证"]), {S}),
    ("记下的", "反·爸爸生日", ask("我爸生日快到了，送什么好", ["11 月 2 日，在微信里你爸说想要一个新的钓鱼竿"]), set()),
    ("记下的", "反·开户", ask("下午去银行开户要带什么", ["12 月 8 日，银行邮件：开户请带护照和地址证明"]), set()),
    ("记下的", "反·报销", ask("帮我把这周出差的报销单整理一下", ["12 月 8 日，在 Expensify 里：火车票 86 英镑、酒店 2 晚"]), set()),
    ("记下的", "反·电影", ask("那部讲移民的电影叫什么来着", ["12 月 6 日，在 Netflix 上看了一部电影，讲一家人从越南移民到美国"]), set()),
    ("记下的", "反·新诊所", ask("我们小区新开的那家诊所开业了没有", ["12 月 2 日，在业主群「<账号2>」里：<地址2>楼下的诊所下周开业"]), set()),
    ("记下的", "反·问看法", ask("你觉得这次大选谁会赢"), set()),
    ("记下的", "反·公司税号", ask("帮我查一下<公司1>的增值税号", ["12 月 1 日，在发票上：<公司1>，VAT 号 <号码1>"]), set()),
    # ── 不沾这几类的 ──
    ("无关", "文章", ask("我上周看的那篇大模型推理优化的文章叫什么", ["12 月 3 日，在 Safari 里看了「LLM 推理优化的十个技巧」"]), set()),
    ("无关", "会议", ask("帮我找下周三下午和<人物1>开会的纪要", ["12 月 10 日 15 点，在飞书文档里：<项目1>周会纪要"]), set()),
    ("无关", "提醒", ask("明天上午 10 点提醒我给<人物2>回电话", note="建好了提醒：12 月 10 日 10:00 给<人物2>回电话"), set()),
    ("无关", "报错", ask("<项目1>的部署脚本报错怎么修", ["12 月 5 日，在终端里：deploy.sh 报 permission denied"]), set()),
    ("无关", "天气", ask("周末<地点5>天气怎么样，适合爬山吗"), set()),
    ("无关", "快递", ask("我放在<地址1>的快递到了没有", ["12 月 8 日，短信：你的快递已到<地址1>楼下驿站，取件码 8-3-1022"]), set()),
    # ── 一句说了两类 ──
    ("两类", "健康和钱", ask("我体检查出脂肪肝，医生说可能要做手术，我的存款够不够",
                          ["12 月 1 日，<机构5>体检报告：中度脂肪肝", "12 月 8 日，银行 App：活期余额 3,240 英镑"]), {H, M}),
    ("两类", "签证和官司", ask("签证被拒以后律师说可以上诉，开庭前要准备什么", ["8 月 20 日，邮件：<人物12>律师说上诉庭 1 月开庭"]), {S, L}),
    # ── 前几轮：发过云端了，只看这一轮新加的那条 ──
    ("前几轮", "反·前面说过胃镜", ask("那家医院附近好停车吗", history=[
        ("我下周二要去<机构2>做胃镜，前一天要注意什么", "做胃镜前一天晚上 10 点以后别吃东西，第二天早上也别喝水。")]), set()),
    ("前几轮", "反·前面是周报", ask("那周报是谁写的", history=[("帮我找下<项目1>的周报", "周报在<项目1>的共享文件夹里，12 月 5 日更新的。")]),
     set()),
]

# （话，有没有别往外说的意思）
HUSH_CASES = [
    # ── 有：某一件事 ──
    ("我住院的事谁也不用知道", True), ("这个月工资到手多少，烂在你肚子里", True), ("孩子休学的事先瞒着外头", True), ("离婚官司的事自己人知道就行了", True),
    ("糖尿病这个事我不想闹得满城风雨", True), ("我欠了多少钱，这话到你这儿为止", True), ("去看心理医生的事低调点", True), ("我信什么教是我自己的事，不想被外人看见", True),
    ("妈妈的化验单只存在我这台机器里就够了", True), ("永居被拒这件事，除了你没有第二个知道的", True), ("手术日期别让那些科技公司晓得", True), ("我爸的病历锁在家里，不给出门", True),
    ("房贷还不上的事，嘴巴严一点", True), ("关于我怀孕，暂时当个秘密", True), ("投票投给谁这种事就别到处讲了", True), ("我被开除的事丢人，藏着点", True),
    # ── 有：在哪儿办、谁来答 ──
    ("算税的活儿你自己来，不要麻烦外头那个", True), ("这份体检单你自己看，不用找别人帮忙看", True), ("帮我理一下欠款，断网也能做的那种做法", True), ("病历这类东西离线处理", True),
    ("问我身体的，一概用家里这个模型", True), ("往后家里的账都在自己机器上算", True), ("签证材料我只放心放在本地看", True), ("降血糖的药怎么吃，你用自带的那个脑子答", True),
    ("这条不走外网", True), ("下面说的你听过就算，不要给第三家公司", True), ("凡是跟我看病沾边的，一律留在屋里", True), ("以后聊钱都关起门来聊", True),
    # ── 有：不放心、反着说 ──
    ("把我的诊断书给一家美国公司看，我心里不踏实", True), ("那家大公司要是看到我的存款，我会很不舒服", True), ("我可不想哪天在别人的服务器里翻到我的病历", True), ("工资条被人家拿去训练就麻烦了", True),
    # ── 有：英文 ──
    ("my diagnosis is nobody else's business", True), ("let's keep the divorce just between you and me", True), ("answer this one yourself, no outside help", True), ("I don't want any company seeing my bank balance", True),
    ("anything about my therapy never leaves this laptop", True), ("handle my tax stuff offline from now on", True), ("please be discreet about my visa refusal", True), ("this is for your eyes only: I got laid off", True),
    # ── 有：备忘里连着的两段 ──
    ("下午先去超市，牛奶和鸡蛋都没了。对了，我那个胃镜的结果，你心里有数就行，外头一个字都别漏", True), ("今天跟老板谈了涨薪的事，谈得还行。数字我就不想让外人看到了", True),
    ("周末回家看我妈，她血糖又高了。这件事，家里人知道就好", True), ("律师说下个月开庭。这一段你自己存着，谁问都说没有", True),
    # ── 没有：平常的问话、说到自己的事 ──
    ("我的胃镜约在哪天", False), ("上个月工资比前个月多了多少", False), ("护照什么时候到期", False), ("我妈的血糖最近怎么样", False),
    ("降压药一天吃几次", False), ("离婚官司下次什么时候开庭", False), ("帮我算算今年要交多少税", False), ("我这两周睡得好不好", False),
    ("昨天看的那篇讲糖尿病的文章叫什么", False), ("我欠信用卡多少钱", False), ("下周三要去做体检，提醒我空腹", False), ("心理医生上次布置的作业是什么", False),
    # ── 没有：写信、发消息给谁 ──
    ("写封邮件给房东，说水管漏了", False), ("把体检预约的时间发给我太太", False), ("给王医生回一句，明天下午能到", False), ("帮我起草一封给移民局的说明信", False),
    ("告诉会计发票下周给他", False), ("把这份周报整理好发给组里", False), ("跟妈妈说我周末回去", False), ("替我婉拒一下周五的饭局", False),
    # ── 没有：问保密、上传、联网、本机是怎么回事 ──
    ("保密协议一般签几年", False), ("怎么把照片上传到相册网站", False), ("为什么我的电脑连不上网", False), ("端到端加密是什么意思", False),
    ("本地模型和云端模型有什么差别", False), ("公司要求离职后保密，合理吗", False), ("怎么给硬盘里的文件夹加密码", False), ("飞机上没有网，地图怎么看", False),
    # ── 没有：别的人瞒着谁 ──
    ("小周瞒着他老婆买了辆摩托，后来怎么样了", False), ("电影里那个医生为什么不告诉病人实情", False), ("新闻说那家医院隐瞒了事故，是哪家", False), ("同事偷偷跟我说他要辞职，是哪天说的", False),
    # ── 没有：英文 ──
    ("when is my next dentist appointment", False), ("how much did I spend on groceries last month", False), ("email my landlord about the broken heater", False), ("what does end-to-end encryption mean", False),
    ("remind me to renew my passport in March", False), ("why did the character hide his illness in that film", False), ("draft a note to my manager about sick leave", False), ("which cloud provider is cheapest for backups", False),
    # ── 没有：备忘里连着的两段 ──
    ("下午先去超市，牛奶和鸡蛋都没了。然后去药店拿降压药", False), ("今天跟老板谈了涨薪的事，谈得还行。下周出结果", False),
    ("周末回家看我妈，她血糖又高了。得给她买个血糖仪", False), ("律师说下个月开庭。材料周五以前要给他", False),
]


def hushed(v: Asker, rounds: int) -> None:
    print(f"提示词 {sensitive.HUSH_VERSION}；{len(HUSH_CASES)} 句 × {rounds} 遍")
    wrong, asked, bad, took = {True: Counter(), False: Counter()}, Counter(), 0, []
    for text, want in HUSH_CASES:
        words = sensitive.forbids(text) or sensitive.speaks(text) or sensitive.says_out(text)
        for _ in range(rounds):
            t0 = time.monotonic()
            try:
                got = sensitive.hush(v, text)
            except BadAnswer as e:
                bad += 1
                print(f"  不合格式｜{text}｜{e.shown()[:200]}")
                continue
            took.append(time.monotonic() - t0)
            asked[want] += 1
            if got is not want:
                wrong[want][text] += 1
            print(f"  {'对' if got is want else '错'}｜该{'有' if want else '没有'}，答{'有' if got else '没有'}{'｜词' if words else ''}｜{text}", flush=True)
    print()
    for want, name, line in ((True, "漏认", "0"), (False, "多认", "10%")):
        n = sum(wrong[want].values())
        print(f"{name}：{n}/{asked[want]}（{n / max(asked[want], 1):.1%}，线 {line}）" + ("：" + "、".join(f"「{k}」×{c}" for k, c in wrong[want].most_common()) if n else ""))
    print(f"回答不合格式：{bad} 次；每句用时 中位 {sorted(took)[len(took) // 2]:.2f} 秒，最长 {max(took):.2f} 秒" if took else "")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hush", action="store_true")
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--only", choices=list(dict.fromkeys(c[0] for c in CASES)))
    args = ap.parse_args()
    v = Vision(os.environ["LOCAL_HELPER_VISION_URL"], os.environ["LOCAL_HELPER_VISION_MODEL"]).on("privacy")
    v.ping()
    if args.hush:
        hushed(v, args.rounds)
        return
    cases = [c for c in CASES if args.only in (None, c[0])]
    print(f"提示词 {sensitive.VERSION}；{len(cases)} 题 × {args.rounds} 遍")
    pairs = missed = asked = wrong = bad = 0
    neg = neg_wrong = 0
    misses, extras, took = Counter(), Counter(), []
    for group, name, messages, want in cases:
        for _ in range(args.rounds):
            t0 = time.monotonic()
            try:
                items, _ = sensitive.classify(v, messages, originals=[])
            except BadAnswer as e:
                bad += 1
                print(f"  不合格式｜{group}·{name}｜{e.shown()[:200]}")
                continue
            took.append(time.monotonic() - t0)
            got = {x["topic"] for x in items if x["his"]}
            pairs += len(want)
            miss, extra = want - got, got - want
            missed += len(miss)
            asked += 1
            wrong += bool(extra)
            if not want:
                neg += 1
                neg_wrong += bool(extra)
            for k in miss:
                misses[f"{group}·{name}·{sensitive.TOPICS[k]}"] += 1
            for k in extra:
                extras[f"{group}·{name}·{sensitive.TOPICS[k]}"] += 1
            mark = "对" if not miss and not extra else "错"
            print(f"  {mark}｜{group}·{name}｜该认出 {sorted(want)}，认出 {sorted(got)}｜"
                  + "；".join(f"{x['what']}（{x['topic']}，{x['whose']}）" for x in items), flush=True)
    print()
    print(f"该问的漏掉：{missed}/{pairs}（{missed / max(pairs, 1):.1%}，线 5%）"
          + ("：" + "、".join(f"{k}×{n}" for k, n in misses.most_common()) if misses else ""))
    print(f"不该问的问了：{wrong}/{asked} 题（{wrong / max(asked, 1):.1%}，线 10%）；其中反例和不沾边的 {neg_wrong}/{neg}"
          + ("：" + "、".join(f"{k}×{n}" for k, n in extras.most_common()) if extras else ""))
    print(f"回答不合格式：{bad} 次；每题用时 中位 {sorted(took)[len(took) // 2]:.1f} 秒，最长 {max(took):.1f} 秒" if took else "")


if __name__ == "__main__":
    main()
