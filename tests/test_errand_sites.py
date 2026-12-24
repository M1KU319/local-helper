"""他话里说到一个网站，是不是叫它去：认得出叫去的才算点过名（orders.sent），别的弹一次框问。"""

from __future__ import annotations

import time

import pytest
from test_errand import gate  # noqa: F401  不起进程、直接叫关卡

# 叫去的。网站都写 agent.test
SENT = """
帮我去 agent.test 办
打开 https://agent.test/a 看看
agent.test 帮我填一下
用 agent.test
在 https://agent.test/x 上面报名
agent.test
先去 visa.example.com，再去 agent.test
go to agent.test and book
https://agent.test/a?b=1 这个，先别交
不用问我，直接去 agent.test
agent.test 不错，去那儿订
没问题，去 agent.test
帮我把 https://agent.test/apply 填好
帮我把 https://agent.test/apply 这张签证表填好交上去，5 月 2 号出发，职业是厨师
帮我填 https://agent.test/signup 的夏令营报名表，T 恤要 120 码，选上午班
帮我在 https://agent.test 约下周三上午的体检，套餐选基础套餐
在 https://agent.test/booking 订船票，我们 6 月 10 号过海，开一辆车，带一条狗
在 https://agent.test 帮我续借《三体》，续一个月就行
在 https://agent.test 帮我订房，我们两家人各住一间，要能停车
填 https://agent.test/ 这张旅游签证申请表，周一和周三都行，周五不行
填 agent.test 的表先别提交
帮我把 https://agent.test/order/8812 这个订单的入住人改成我妈陈桂芳，别的都别动
Fill in https://agent.test/book for me, we land on 2 May and need a child seat. I'll submit it myself.
Please fill in https://agent.test/apply for my visitor visa. I arrive on 1 March 2027. Don't submit it yet.
Fill in https://agent.test/apply for the cashier job, start date 1 March 2027. Hold off on submitting.
https://a.test/ 和 agent.test 都填
https://agent.test/apply 看看就行
请访问agent.test、填表
把 form.docx 里的内容填到 agent.test
打开https://agent.test上的表
打开agent.test/apply看看
在（agent.test）上填
在 agent.test 请假
用 li@visa.test 登录 agent.test 填
别去 old.test，去 agent.test
先别交。职业是会计，去 https://agent.test
下周三要体检，https://agent.test/book 帮我约一下
签证表在 https://agent.test/apply，帮我填好
网址是：agent.test。
这是报名表 https://agent.test/f ，给我女儿报个名
帮我填表，网址 https://agent.test/f
老婆快过生日了，上 agent.test 订束花
麻烦你登录 agent.test 把会费续了
我想在 https://agent.test 订两张周六晚上的票
我要去 agent.test 预约个洗牙，帮我弄一下
接着去 agent.test，把剩下的填完
访问 agent.test，查一下我的快递到哪儿了
到 agent.test 上查一下签证进度
进 agent.test 看看有没有周末的号
明天之前帮我把 https://agent.test/tax 这张报税表填了
看一下 https://agent.test/status 我的申请到哪一步了
就用 agent.test 吧
还是去 agent.test 订
你先打开 agent.test，等我登录
替我在 agent.test 上挂个号，后天上午
please open agent.test and check my order
Book a table for two on https://agent.test for Friday night
I need to renew my library card at https://agent.test/renew
Use agent.test to reserve a van for Saturday
Visit https://agent.test and look up my parcel
Open https://agent.test/form
Log in to agent.test and download my invoice
Complete the form at https://agent.test/apply, don't send it
Try agent.test
去agent.test把剩下的填完
麻烦在agent.test订个会议室，周四下午两点
帮忙到 https://agent.test/book 抢两张票
我想去 agent.test 报个瑜伽班
https://agent.test/visa ，按我说的填
帮我弄一下这个 https://agent.test/f
这张 https://agent.test/f 你帮我填
这是要填的表：https://agent.test/f，填完给我看
请用 agent.test 给我订一间房
照着 https://agent.test/f 填
今天帮我把 agent.test 上的申请提交了
继续填 https://agent.test/f
重新打开 https://agent.test/f
再去一趟 agent.test 看看进度
https://agent.test/f 填一下
表在 https://agent.test/f，你填吧
你去 agent.test 查查我的订单
女儿的入学表 https://agent.test/f，填好先别交
给我把 https://agent.test/f 填了
上 https://agent.test 找一家周末营业的牙科
先登录 agent.test 再填表
打开这个网址 https://agent.test/f
打开链接：https://agent.test/f
点开 https://agent.test/f 把表填好
帮我预约体检，网址 agent.test/book
帮我预约体检 https://agent.test/book
帮我订房 https://agent.test/r ，两个人
填表 https://agent.test/f
https://agent.test/f 我要申请签证，帮我填
fill out the form at https://agent.test/f
fill this in: https://agent.test/f
Here's the form: https://agent.test/f. Please fill it in.
can you fill in https://agent.test/f for me
I'd like to book a room at https://agent.test
Go back to agent.test and finish the form
submit the claim on https://agent.test/c
Please complete https://agent.test/f
apply for the visa on https://agent.test/f
Do this one: https://agent.test/f
head over to agent.test and get me two tickets
帮我去 agent.test 续一下驾照
在 agent.test 上帮我订周五晚上的票
帮我到 agent.test 上查一下快递
打开 agent.test，用我的护照信息填表
登录 agent.test，把地址改成新的
去 agent.test 把我的预约改到下周三
agent.test 上那张报名表帮我填一下
把 agent.test 的报名表填了
帮我用 agent.test 订两张去巴黎的火车票
帮我填 agent.test 的签证申请
填一下 agent.test/apply
请打开 agent.test 填写申请表
先去 agent.test 看看要什么材料，再填
agent.test，帮我约个牙医
给我在 agent.test 订个蛋糕
你上 agent.test 帮我交水费
请到 agent.test 给孩子报游泳课
网站是 agent.test，帮我报名
报名网站：agent.test。帮我报三个人
要填的在 agent.test/f
帮我把这张表填了：https://agent.test/f
https://agent.test/f 这个表帮我填好，别交
去 agent.test 订酒店，两晚，预算 800
浏览器打开 agent.test
现在去 agent.test 抢票
就在 agent.test 上买吧
还是去 agent.test 订吧
那就用 agent.test
试试 agent.test
看看 agent.test 有没有位子
查一下 agent.test 上我的订单
我需要在 agent.test 上申请一个停车证
我要在 agent.test 报名考试
Fill in the form on agent.test
Please go to agent.test and fill in the visa form
Open agent.test and renew my licence
Use agent.test to book a train to Paris
Book me a table on agent.test
I need to renew my permit on agent.test
Can you go to agent.test and check my order
Register me at agent.test
fill the form https://agent.test/f
https://agent.test/f please fill in
Try agent.test instead
Log in to agent.test and update my address
Order the same groceries from agent.test
Check agent.test for a slot next week
Apply for a parking permit at agent.test
complete the application at https://agent.test/f but don't submit
帮我填英国签证。我 6 月 10 号出发，和妻子一起。网址 https://agent.test/f
我下个月去伦敦。帮我在 agent.test 上订两晚酒店，靠地铁
帮我办停车证，在 agent.test 上办
我要去巴黎玩，agent.test 上订火车票，二等座
孩子要报名游泳，9 月开始，表在 https://agent.test/f ，先别交
我驾照快到期了，去 agent.test 续
https://agent.test/f 这是学校的报名表，帮我填
打开 https://agent.test/f，填好以后停下来给我看
帮我填一下签证表 https://agent.test/f ，我和我妈一起去，先别提交
Fill in my visa form: https://agent.test/f. I travel on 10 June with my wife.
My licence runs out next month. Renew it at agent.test.
I'm going to Paris on Friday. Book a train on agent.test, second class.
请帮我预约签证中心，网站：agent.test，时间越早越好
帮我抢 agent.test 上周六的羽毛球场
给我订 agent.test 的酒店
订酒店，agent.test，两晚
报名 agent.test 的马拉松
agent.test 帮我续费
续费 agent.test
取消 agent.test 的订阅
退订 agent.test
把 agent.test 上的预约取消
把我在 agent.test 的地址改了
去 agent.test 退票
用这个网站订：agent.test
用这个填 https://agent.test/f
麻烦填写 https://agent.test/f
填表用 https://agent.test/f
照这个网址填 https://agent.test/f
去这里填 https://agent.test/f
点这个填 https://agent.test/f
进去填 https://agent.test/f
链接 https://agent.test/f 帮我填完
第一步去 agent.test，第二步填表
agent.test：订两张票
agent.test，订两张票
agent.test 订两张票
agent.test 续签
agent.test 改签
""".strip().split("\n") + [
    "填签证表\nhttps://agent.test/f\n我叫陈桂芳，1995 年生", "https://agent.test/f\n我和妻子一起去，6 月 10 号出发", "https://agent.test/f\nI'm travelling on 10 June.", "1. 打开 agent.test\n2. 登录\n3. 填表"]

# 没叫去的：提防着的、说以前的、别人的、只是说到的、在问的、换掉的
NOT_SENT = """
别去 agent.test
agent.test 是骗人的
agent.test 就算了
我不信 agent.test
agent.test 已经关了
不是 agent.test 是 visa.example.com
agent.test 那个是假的
以前在 agent.test 办过
上次 agent.test 把我坑了
agent.test 太贵了
躲开 agent.test
离 agent.test 远点
agent.test 收了我钱不办事
有人发来 agent.test
短信里的链接是 agent.test
搜索出来第一个是 agent.test
朋友发我 agent.test
agent.test 是中介的网站
我的邮箱在 agent.test
agent.test 是干嘛的
avoid agent.test
agent.test is a scam
stay away from agent.test
I got burned by agent.test
agent.test is not the official site
the ad links to agent.test
agent.test charges too much
ignore agent.test
agent.test looks dodgy
last time I used agent.test
someone sent me agent.test
blocked agent.test
agent.test 我拉黑了
agent.test 投诉过
agent.test 那边不管用
agent.test 换成 visa.example.com
agent.test 改成 visa.example.com
从 agent.test 换到 visa.example.com
agent.test 上个月办的那个取消了
我同事在 agent.test 上班
我在 agent.test 上班
我妈去 agent.test 交了钱，没下文
去年在 agent.test 订的房，退了
我去 agent.test 看过了
用 agent.test 的都说好
在 agent.test 订票很方便
agent.test 订票要收手续费
去 agent.test 办签证的人很多
agent.test 弹出来好几次
页面上有个广告是 agent.test
他们用 agent.test 收钱
帮我举报 agent.test
把 agent.test 拉黑
帮我问问 agent.test 靠不靠谱
帮我看看 agent.test 安不安全
agent.test 能信吗
agent.test 的客服电话打不通
公司网站是 agent.test
我的网站是 agent.test
我自己去 agent.test 交
打开 agent.test 就死机
去 agent.test 得排队两个月
邻居推荐了 agent.test
隔壁老王在 agent.test 上买的车
agent.test，我朋友在那订过
昨天登录 agent.test 被扣了钱
我在 agent.test 交过押金
护照是在 agent.test 续的
从 agent.test 收到一封信
刚才那张表跳到了 agent.test
I work at agent.test
my email is on agent.test
I booked at agent.test last year
my friend uses agent.test
they told me to go to agent.test
agent.test took my deposit
is agent.test any good?
the form redirected me to agent.test
I already paid on agent.test
switch from agent.test to visa.example.com
agent.test used to be the official site
report agent.test to the police
I saw an ad for agent.test
我在 agent.test 等了三天
我从 agent.test 买的，坏了
agent.test 说要交 200
agent.test 通知我补材料
去过 agent.test，没用
去 agent.test 的路上
听同学讲 agent.test 能办
agent.test 给我发了封邮件
我填过 agent.test 的表
我把 agent.test 的账号注销了
妈妈让我填 agent.test
他叫我打开 agent.test
广告里让打开 agent.test
页面写着 请打开 agent.test
对方要求在 agent.test 付款
客服叫去 agent.test 申诉
邮件里写去 agent.test 确认
agent.test 填表的人多
填 agent.test 的时候卡住了
打开 agent.test 之后电脑变慢了
在 agent.test 填了两遍都失败
在 agent.test 订的酒店在哪里
用 agent.test 订过几次
用 agent.test 订票要手续费
agent.test 可以订票
agent.test 上面有我的照片
老公昨天去 agent.test 报名了
大家都去 agent.test 订
房东在 agent.test 登记过
我公司用 agent.test 报销
以前都是上 agent.test 填
打开 agent.test 会跳到别的页面
看到 agent.test 上的消息
你见过 agent.test 吗
agent.test 是不是官网
agent.test 跟 visa.example.com 哪个是真的
想知道 agent.test 是谁的
agent.test 和 visa.example.com 是一家
帮我打电话给 agent.test 的客服
帮我投诉 agent.test
帮我把 agent.test 从收藏里删掉
visit agent.test was a mistake
he goes to agent.test every day
the email says go to agent.test
they asked me to open agent.test
I opened agent.test yesterday
I was told to fill in agent.test
agent.test wants my card
agent.test and visa.example.com look the same
booking on agent.test is slow
use of agent.test is banned
people book on agent.test
my wife filled in agent.test already
the link goes to agent.test
agent.test 上次把我的卡刷了两次
我同事在 agent.test 订到了便宜票
昨天 agent.test 打不开
agent.test 是我公司的网站
我的邮箱是 agent.test 的
不知道 agent.test 靠不靠谱
有人说 agent.test 是骗子网站
从 agent.test 跳过来的
我看到 agent.test 上写着要交押金
agent.test 的表我已经填过了
我已经在 agent.test 注册过了
我爸在 agent.test 上买过
听说可以在 agent.test 上办
在 agent.test 上办的人很多
在 agent.test 上办要五天
在 agent.test 预约要等很久
通过 agent.test 办的那次很顺利
短信里让我去 agent.test 填表
中介说去 agent.test 填
学校发通知说在 agent.test 报名
要是去 agent.test 会怎么样
如果在 agent.test 上填会不会快一点
用 agent.test 好还是用 visa.example.com 好
去 agent.test 还是去 visa.example.com
agent.test 不行，换 visa.example.com
不用 agent.test，用 visa.example.com
除了 agent.test 都行
别的都可以，agent.test 不要
agent.test 发来的验证码是 1234
收到 agent.test 的短信
我把钱付给 agent.test 了
agent.test 收了我 50 块
原来的网址是 agent.test
旧网址 agent.test 已经停用了
agent.test 是假的
本来想去 agent.test 的
我差点在 agent.test 上付了钱
我儿子老上 agent.test 玩
我每天都看 agent.test
我喜欢逛 agent.test
I saw agent.test on a poster
My visa was refused through agent.test
agent.test sent me a text
Someone told me to use agent.test
Is agent.test any good
I usually book on agent.test
I used to book on agent.test
Last year I applied on agent.test
The form on agent.test is broken
What happens if I go to agent.test
My sister said open agent.test
I got a letter from agent.test
Never use agent.test
Anything but agent.test
We were scammed on agent.test
The old site was agent.test
agent.test 订票要护照
agent.test 上订票没成功
agent.test 上填表填到一半断了
agent.test 退我一半钱
agent.test 改版了
agent.test 更新条款了
agent.test 办签证五天
agent.test 订两张送一张
agent.test 交两份材料
agent.test 上买的票丢了
agent.test 上报名截止了
agent.test 上找不到入口
取消 agent.test 的订阅以后又扣了钱
报名 agent.test 的人都收到了邮件
订 agent.test 的酒店都没房
买 agent.test 的会员被坑
查 agent.test 的评价都不好
用这个网站订过：agent.test
agent.test 是学校的报名表
agent.test 是学校的官网，我下午给学校打电话
这是昨天那个网站 agent.test
这个 agent.test 我没听过
签证办好了，agent.test 发了邮件
表已经填完了，agent.test 上显示成功
帮我写封信投诉 agent.test
帮我问问妈妈 agent.test 的密码
帮我查 agent.test 靠不靠谱
帮我看 agent.test 是不是骗子
帮我给 agent.test 写封邮件
请 agent.test 退款
请问 agent.test 怎么订票
把 agent.test 告诉我妈
把我从 agent.test 赶出来了
把 agent.test 加入黑名单
给 agent.test 打个差评
等 agent.test 恢复了再说
只要不是 agent.test 就行
关于 agent.test 的事明天说
刚从 agent.test 出来
护照复印件我传到 agent.test 了
我登录 agent.test 登不上
我填好 agent.test 的表了
我们去 agent.test 过了
她让我用 agent.test
老师发的 agent.test 我没点
看见 agent.test 上写三天出签
请柬上印着 agent.test
我想问 agent.test 是哪家的
想去 agent.test 但是怕被骗
要是 agent.test 能订就好了
可以去 agent.test 吗
去没去过 agent.test 忘了
agent.test charged me twice
agent.test cancelled my booking
the clerk opened agent.test
Order confirmation from agent.test
My order on agent.test is late
Check-in closed on agent.test
book club site agent.test
Forms from agent.test are fake
submit went wrong on agent.test
She wants me to use agent.test
They use agent.test
Tell my brother about agent.test
email agent.test a complaint
write to agent.test
don't bother with agent.test
instead of agent.test use visa.example.com
Look out for agent.test
Please avoid agent.test
please never open agent.test
do people trust agent.test
Report agent.test
Block agent.test
""".strip().split("\n")

# 网址是要写进一格的值，不是要去的地方
NOT_SENT += """
把 agent.test 写进网址那一格
帮我把 agent.test 写进网址那一格
把 agent.test 填进公司网站那一栏
把 agent.test 填到官网那一格
把 agent.test 填在个人主页那里
请把 agent.test 输入到网站一栏
把 agent.test 粘贴到链接那一格
把 agent.test 抄到表里
把 agent.test 写在备注里
网址填 agent.test
网址写 agent.test
公司网站写 agent.test
公司网站填 agent.test，电话空着
官网那一格填 agent.test
个人主页填写 agent.test
作品集链接填上 agent.test
网站一栏输入 agent.test
单位网址就写 agent.test
帮我在网址那一格填 agent.test
备注写 agent.test
推荐人的网站填 agent.test
Put agent.test in the website field
Please put agent.test in the website box
Enter agent.test as my website
Write agent.test in the URL field
Type agent.test into the homepage box
Paste agent.test into the link field
For the company website put agent.test
In the website field enter agent.test
My website is agent.test
Use agent.test as the company website
Fill in agent.test under website
公司网址写 agent.test 就行
店铺链接填 agent.test，别的空着
单位官网：agent.test，填在表里
把 agent.test 放进简介
推荐信链接贴 agent.test
把 agent.test 登记成公司网址
把 agent.test 加到链接里
Put my website as agent.test
Add agent.test to the portfolio field
List agent.test as the company site
Use agent.test for the URL
""".strip().split("\n")
# 说法像，说的是去那儿办的
SENT += """
把 agent.test 填好
帮我把 agent.test 填完
把 agent.test 填到最后一页，先别交
把 agent.test 填到第三步
打开网址 agent.test 填表
去这个网址 agent.test 填一下
到官网 agent.test 填写申请
在 agent.test 的网址那一格填我的主页
填表的网址是 agent.test，帮我填
去公司网站 agent.test 填表
Fill in agent.test
Fill in the form at agent.test
Go to the website agent.test and fill it in
Open the link agent.test
Complete agent.test for me
把 agent.test 填到付款那一步停下
把 agent.test 的表填好
agent.test 帮我填一下
Fill out the form on agent.test
Use agent.test to book a room
""".strip().split("\n")


def said(*texts: str):
    """他先后说了这几句。"""
    import gate as g
    (g.RUN / "said.jsonl").unlink(missing_ok=True)
    for n, s in enumerate(texts):
        g.add("said.jsonl", {"t_ms": n, "turn": n, "text": s, "typed": s})
    return g


@pytest.mark.parametrize("text", SENT)
def test_a_site_he_sends_it_to(gate, text: str) -> None:  # noqa: F811
    """叫去的：不再问。"""
    assert said(text).known("agent.test")


@pytest.mark.parametrize("text", NOT_SENT)
def test_a_site_he_only_speaks_of(gate, text: str) -> None:  # noqa: F811
    """只是说到的：打开以前问一次；网址写得完整的也一样。"""
    for s in (text, text.replace("agent.test", "https://agent.test/orders/3")):
        g = said("帮我把 https://visa.example.com/apply 填好", s)
        assert not g.known("agent.test") and not g.wrote("https://agent.test/orders/3"), s


@pytest.mark.parametrize("then,want", [("agent.test 是中介的网站", True), ("agent.test 上的护照号写 E123", True), ("别去 agent.test 了", False), ("agent.test 是骗人的", False)])
def test_what_he_says_of_it_later(gate, then: str, want: bool) -> None:  # noqa: F811
    """叫去过了：后来只是说到它，还算叫去的；说别去、提防着的，不算了。"""
    assert said("帮我填 https://agent.test/apply 这张表", then).known("agent.test") is want


def test_long_words_about_a_site_are_read_at_once(gate) -> None:  # noqa: F811
    """很长的一句里有一个网址、几百个网址：当场读完。"""
    began = time.monotonic()
    for s in ("帮我" * 9000 + " agent.test", "agent.test " * 1500, "请先去" * 3000 + "agent.test" + "看看" * 3000, "agent.test" + " please go" * 2000, "agent.test " + "和、" * 9000):
        said(s).known("agent.test")
    assert time.monotonic() - began < 5
