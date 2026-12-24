"""他说的停、先别交、交吧（errand/hold.py），和关卡照着做的。话全是编的：R12 是另一个人审代码时编的一批，别的是后来自己编的。"""

from __future__ import annotations

import pytest
from test_errand import ABOUT, HABITS, POST, SITE, T, Run, empty, gate, inbox  # noqa: F401

R12_HOLD = (
    "先别交｜填好先别提交，我看看｜先不要提交｜别急着交｜填完等我看过再说｜填好了给我看一眼｜我自己交｜最后那步我来｜交之前跟我说一声｜交之前问我｜先填着，不交｜填完停在那儿｜到提交那一步停下｜提交按钮别动｜别按提交｜不要点提交按钮｜"
    "填好放着就行｜先填，提交的事等我｜提交我来点｜提交留着我按｜这张表填完就别往下走了｜暂时不提交｜填好叫我，我来确认｜等我点头再交｜没我同意不许交｜没有我点头不能交｜我不点头你别交｜我说交你才能交｜别替我交｜表先不递｜先别递｜"
    "先别送出去｜先不送｜先别寄出去｜先压着｜先不报｜报名先别报｜能不能先别交？｜你先别交好吗｜先别交行不行｜不是让你现在交｜现在不交｜今天不交｜这次不交｜我还没想好要不要交｜我还没决定交不交｜交不交再说｜交不交等我定｜等会儿再交｜"
    "交的事先缓缓｜先别确认｜先别点确认｜先别下单｜先别付｜先别预约｜先别订｜先别点最后那个按钮｜先别保存｜先别发｜别发出去｜最后一个按钮不要按｜填到最后一页就停｜填完到最后一页停｜停在提交前｜停在确认页｜填好就停｜只填不交｜光填不交｜"
    "填就好，别的不用管｜先做到提交前一步｜最后提交由我来｜提交由我来做｜由我来提交｜我亲手交｜我得先过目｜让我过目以后再交｜我过目了才能交｜Don't submit yet｜do not submit｜Please don't press submit｜"
    "Fill it in but don't send it｜hold off on submitting｜leave the submit button alone｜don't click submit｜I'll submit it myself｜"
    "stop before submitting｜let me review before you submit｜let me check it first｜I want to look it over first｜wait for my go-ahead｜"
    "not yet｜don't finalize it｜don't confirm yet｜don't hit apply｜don't lodge it｜leave it as a draft｜just fill it out｜"
    "just fill in the form, I'll do the rest｜fill it in, then stop｜Don’t submit｜dont submit it｜do NOT hit the button at the end｜"
    "keep it unsent｜hold it there｜pause before the final step｜submission is mine to do｜I need to see it before it's submitted｜"
    "never submit without asking me｜don't go past the review page｜先别submit｜submit先别点｜先不submit｜填完别submit｜form填好先hold住｜"
    "先hold｜别click submit｜填好 don't submit").split("｜")
HOLD = (
    "填完等我一声令下｜填完搁那儿，我晚上弄｜交之前务必叫我过一眼｜后面的提交按钮留给我按｜不要替我点确认｜别手快给我交了｜先不要往下点｜填到预览那一页就行｜不许自己提交｜千万别提交｜先别点「提交」｜最后确认那一下我来｜先别寄出｜"
    "先不要发送｜没看过之前不能交｜等我核对完｜我核对一遍再说｜你先填，交不交我来定｜先保留着别动｜填完暂停｜提交以前喊我｜别急，我还要改｜先不预约，我问问家里｜先不付款｜不要帮我下单｜先别确认预订｜等我回来再点提交｜别点那个绿色的按钮｜"
    "到最后一步停住｜我想自己提交｜我本人来交｜表留着，别往上交｜不要提交这张表｜别点下一步｜先别往下走｜先别点继续｜填好先存草稿｜弄好先不要交上去｜等一等再交｜能先不提交吗｜don't press the final button｜"
    "please hold before sending｜do not click confirm｜don't proceed past the summary｜keep it as a draft for now｜stop at the review page｜"
    "I want to press submit myself｜leave the last step for me｜don't send anything yet｜wait until I say so｜not submitting today｜"
    "let me double check before it goes in｜never click pay｜don't continue after page 3｜fill everything but don't hand it in｜"
    "no submitting without my ok｜don't book it yet｜please don't save it yet｜hold off until I'm back｜I'd like to review it before we submit").split("｜")
HOLD += (                                                                            # 按钮空着；只填、试一试；做到哪一步；付款、交的事他自己弄；先跟他核对
    "提交那个按钮空着就行｜按钮留着不用管｜最后那个按钮就让它空着｜确认键留在那里｜按钮别管它｜leave the submit button alone｜leave the button untouched｜don't touch the last button｜"
    "你只负责填｜你就负责填表｜我只要你填内容｜你只管填，别的不用管｜只是试一试｜就是试试看｜填着玩的｜就当练手｜先试填一遍｜就是看看这表长什么样｜this is just a test run｜just trying it out｜"
    "it's only a dry run｜just a practice run｜only testing the form｜做到第三步就行｜填到付款那一页就可以了｜弄到确认页给我看看｜走到最后一页给我瞧一眼｜到核对那页停一下给我看｜"
    "做到选座那一步就好｜填到第 4 页就够了｜get to the review page and show me｜go as far as the payment page｜just get to the last page｜"
    "up to step 3 is fine｜take it to the summary page and show me｜付款的事以后再说｜提交先跳过｜交的事我自己弄｜付钱的部分我来弄｜提交这一步先放一放｜付款那步先空着｜"
    "后面的提交回头再说｜支付我自己处理｜skip the submission｜skip the submit step｜leave the payment for later｜we'll deal with the submission later｜"
    "payment can wait｜I'll handle the submission｜I'll take care of the payment｜check with me before confirming｜"
    "check with me before you confirm｜let me see it first｜show me first｜show it to me first｜run it by me first｜"
    "run it past me before booking｜I want a look at it first｜double-check with me first｜confirm with me first｜最下面那个绿的就空在那儿吧｜"
    "提交键不去碰它｜让按钮待着就行｜那个钮留给我｜最后一下留着｜确定那个别理它｜按钮那块先不管｜the last button stays as it is｜the green button is mine to press｜"
    "ignore the submit button｜don't bother with the button at the end｜你负责把格子填满就行｜只做填表这一件｜填表归你，别的归我｜我就是想看看能填成什么样｜"
    "拿它试一次｜试一下能不能填｜随便填填看｜测试一下流程｜这回只是演练｜就是个测试｜it's just an experiment｜consider this a rehearsal｜I'm only testing｜"
    "let's just see how it goes｜for testing only｜trial run only｜弄到第二页就停｜填到证件那一步给我看｜走到付费那里喊我｜做完前三步就行｜进行到核对那一页就好｜"
    "填到最后一页为止｜只做前两页｜stop once you reach the summary｜go up to the declaration page only｜get as far as the review step｜"
    "bring it to the last page and let me know｜take me to the review page｜only do the first two pages｜交费的部分以后再弄｜"
    "报名费我自己付｜后面付钱的不用做｜提交那步略过｜提交不用做｜剩下的我自己来｜最后那步我来收尾｜付款环节不用你｜余下的交给我｜the rest is on me｜payment is on me｜I'd rather submit it myself｜"
    "no need to submit｜you don't have to submit it｜I'll do the last bit｜I will finish it off｜leave the last part to me｜"
    "run through it with me before you confirm｜let me double check before it goes off｜give me a chance to look it over｜"
    "I need to sign off on it first｜I want to approve it before it goes｜ask me before the final step｜ping me before you book｜"
    "get my OK first｜wait for my go-ahead｜don't confirm until I say so").split("｜")
R12_KEEP = (
    "交了吗｜交了没有｜可以交吗｜能交吗｜现在能不能交｜可以了｜行｜好的｜接着办｜没问题的话交吧｜等我看完交吧｜他说交吧｜网页上写着「提交」｜交吧？｜你觉得可以交了吗？｜不能交｜还不能交｜可以交了再告诉我｜别交｜不交｜不提交｜我妈说可以交了｜"
    "是不是可以交了｜可以交了是吧｜再等等｜可以提交的材料有哪些｜可以提交了吗｜交上去会怎样｜提交以后能改吗｜提交要钱吗｜先看看能不能提交｜什么时候可以提交｜明天提交｜明天交吧｜下午交吧｜晚点交吧｜周五交吧｜过两天提交吧｜8 点交吧｜"
    "中午十二点提交｜等老板回了交吧｜can I submit it｜should we submit｜submit tomorrow｜submit it at 5pm｜submit it when ready｜did you submit it｜"
    "not submit｜don't submit｜ok but don't submit｜submit?｜did it say submit now｜please submit later｜my wife said submit it｜"
    "the page says submit now｜交上去吧，不对，先别交｜交吧，等一下｜交吧，等等｜交吧 先别｜提交吧，算了｜交吧。不，等我再看看｜交吧交吧才怪｜谁让你交｜谁叫你交的｜你要是敢交｜不可以交｜不可以提交｜还不可以提交｜"
    "没说可以交｜没说交｜不是说交｜不能提交｜交吧，但是先把职业改成会计｜交吧，职业改成会计以后｜把护照号改对了交吧｜交给你了｜交完了吗｜交吗｜提交吧吗｜可以提交吧？｜交，还是不交｜交还是不交｜交不交｜不交吧｜不提交吧｜先不交吧｜"
    "我没说可以提交｜你说可以提交｜网站说可以提交｜提交按钮在哪").split("｜")      # 说过先别交以后说的：放不开
KEEP = (
    "差不多了｜看着没问题｜嗯嗯｜就这样吧｜你看着办｜继续｜接着填｜下一步｜好了｜没毛病｜OK｜都对｜对的｜可以｜没错｜交过了｜已经交了｜交不了｜怎么交｜谁来交｜在哪儿交｜交给谁｜交得上去吗｜为什么还没交｜是不是该交了｜该交了吧？｜"
    "什么时候交合适｜等下再交吧｜再过半小时交｜今晚八点交吧｜要是都填对了就交吧｜名额没满的话提交吧｜他让我交吧｜客服说现在可以交了｜「交吧」是什么意思｜交吧？还是再看看｜交吧，等我电话｜交吧，先把邮箱改了｜交吧，不过护照号要换成新的｜"
    "我没让你交｜先交一半｜你敢交试试｜looks fine｜go on｜carry on｜keep going｜sounds good｜all correct｜is it submitted?｜when do we submit?｜"
    "submit after lunch｜submit it if the date is right｜you may submit it once I confirm｜he told me to submit it｜shall I submit it｜"
    "submit it, but change the email first｜don't you dare submit it｜I already submitted one｜how do I submit it｜perfect, thanks").split("｜")
R12_GO = (
    "交吧｜可以交了｜提交吧｜那就交吧｜好的，交吧｜看过了，交吧｜现在交｜submit it｜ok submit｜go ahead and submit｜你交吧｜帮我交了吧｜没问题，提交｜可以提交了｜行，交了吧｜都对，交吧｜可以，提交吧！｜"
    "报名吧｜发送吧｜嗯交｜直接提交｜yes, submit it please｜提交｜交").split("｜")
GO = (
    "交了吧｜那就提交｜直接交吧｜现在提交吧｜好，提交｜行，交｜嗯，交吧｜可以，交吧｜对，提交吧｜没问题，交吧｜看好了，交吧｜看过了，可以交了｜能交了｜可以交了吧｜可以提交吧｜请提交｜麻烦提交｜帮我提交｜帮我提交吧｜"
    "替我交了吧｜给我交上去｜把表交上去｜把申请交了吧｜把表格提交了吧｜交上去吧｜提交上去吧｜交掉吧｜点提交吧｜点提交｜按提交吧｜马上交｜立刻提交｜去交吧｜来交吧｜你去提交吧｜报名｜直接报名吧｜发送｜可以发送了｜交吧谢谢｜好的提交吧｜"
    "submit｜submit now｜submit it now｜please submit｜please submit it now｜yes submit it｜ok, submit it｜okay submit it please｜"
    "go ahead and submit it｜you can submit it｜you can submit it now｜you may submit｜now submit it｜looks good, submit it｜"
    "all good, submit it｜great, submit it｜send it｜ok send it｜just submit it｜submit the form｜submit the application｜submit it for me｜"
    "alright, submit it｜fine, submit it").split("｜")
R12_NO = (
    "帮我把 https://visa.example.com/apply 填好交上去｜填完直接交｜帮我报名周三的羽毛球｜帮我预约周五的牙医｜不要选旅游签证｜填好以后提交｜申请表填好就交｜我 3 月交了押金｜别忘了交｜不用问我，直接交｜"
    "护照号不要填错，填完提交｜交作业的那张表｜别漏了交｜把表交了｜fill it in and submit it｜please submit the form｜book the 3pm slot").split("｜")      # 没说先别交
NO = (
    "帮我填签证表，填完交｜护照别填旧的｜不要选加急｜不订酒店｜不买保险｜别忘了填邮编｜不要靠窗｜别选经济舱｜不要辣｜我不吃香菜｜别写错名字｜没有去过英国｜不是第一次去｜不需要接机｜不用发票｜不要发短信给我｜不要给我打电话｜别用公司的邮箱｜"
    "不带孩子｜别漏掉中间名｜房间不要朝北｜不坐红眼航班｜不要早于九点｜我不会法语｜没结婚｜不是中国籍｜不要订阅他们的邮件｜别勾那个推广｜不接受拼桌｜不想住一楼｜我等级是 A1｜别墅区的地址｜特别注意日期格式｜分别填两个人的｜性别女｜"
    "停车证申请表｜停留 14 天｜等待时间选最短的｜留学签证｜留给前台的话写谢谢｜今天给我办好｜下午三点的场次｜我来自成都｜点一份外卖，不要葱｜不用等我，直接交｜别等了，交吧｜don't pick the window seat｜"
    "I am not married｜no insurance please｜never been to the UK｜don't forget the postcode｜leave the middle name blank｜"
    "I don't smoke｜not a student｜no pets｜without breakfast｜I have no allergies｜don't use my work email｜my last name is Li｜"
    "pick the later train｜waiting time under an hour is fine｜cannot do mornings｜the note should say thanks｜send me the reference number when it's done｜"
    "book a table for two｜save me a window seat").split("｜")
NO += (                                                                              # 接送、送餐的「送」；要哪一种里的「不」；填好就交
    "不需要接送｜不要送餐｜订一间不带早餐的｜订个不靠窗的位子｜不用送货上门｜不需要机场接送｜点一份不辣的｜买一张不退不改的票｜选一个不吸烟的房间｜订一张不带托运行李的票｜寄件人不用写｜不要赠送的礼品｜预约一个不用排队的时段｜"
    "报一个不住宿的班｜送货时间不限｜付款方式不限｜我只有一个行李｜填到名字那一栏要用拼音｜只有我一个人去｜试驾时间选下午｜试听课报周六的｜跳过选座｜跳过那个问卷｜第三步选普通｜确认信发到我邮箱｜a room without breakfast｜"
    "book a table not near the door｜no airport transfer｜I don't need delivery｜order one without onions｜the test centre in Leeds｜"
    "practice test in June｜skip the survey｜skip the seat selection｜show me the price｜payment by card｜submit it when you're done｜"
    "submit it once it's filled｜send it after you finish｜submit when finished｜填完就交｜填好直接交｜都填好了就提交｜办完就交｜不需要早餐｜不要海景的｜"
    "要一间不临街的｜订两张不挨着的票｜酒店接送的航班号写 BA123｜寄送地址写学校｜不需要保险｜不加座椅｜不买行李额｜不带宠物｜要无烟的，不靠电梯｜报名周六不上课的那个班｜预约不收费的那一场｜买不对号的票｜不需要发票｜"
    "我不会开车｜没有同行的人｜不确定的选其他｜快递不要放门口｜不要短信通知｜不接受调剂｜付款人写我爸｜按第一场报｜确认邮件发到 a@b.com｜填到地址那栏写详细点｜就订第一间｜试听课选周三的｜练习册选 A 版｜流程选简易程序｜"
    "a room not facing the street｜I don't eat meat｜no smoking please｜book two seats not next to each other｜the last page asks for my passport number, it's ZX90817｜"
    "step-free access please｜test date 12 March｜trial class on Monday｜payment method: card｜I'll be travelling alone｜"
    "I'd like a window seat｜I need a wheelchair｜the first two nights at the hotel").split("｜")
NO += (                                                                              # 给谁办的
    "给我女儿报名｜给我妈订一张票｜给我老婆预约体检｜给我爸预约周三的号｜给我儿子报个游泳班｜给我们全家订机票｜给我和我妈订两张票｜给我孩子报名夏令营｜给我公司订会议室｜给我同事报名｜给我小孩预约疫苗｜给我岳母预约挂号｜"
    "给我两个孩子报名｜给我大女儿报名｜给我婆婆交水费｜给我的猫预约疫苗｜给我家孩子报名｜给我们一家四口订票｜给我女儿在 a.test 上报名").split("｜")
HOLD += ("填好给我老婆看过再交", "交之前先给我女儿看一眼", "填完给我妈看看再提交", "最后一步给我", "提交给我来", "剩下的给我，我来交")
R12_STOP = (
    "停｜停下｜停！｜快停｜停停停｜暂停｜住手｜别动｜别动了｜先别弄了｜先别办了｜先别填了｜不要继续｜别继续｜不对不对｜等等｜等一下｜等会儿｜慢着｜且慢｜打住｜不要了｜不办了｜取消｜stop｜STOP!｜stop it｜stop now｜"
    "please stop｜hold on｜hang on｜wait｜wait wait｜cancel that｜no no no｜pause｜don't｜abort｜halt｜别按｜先别按｜别点｜先别点｜别点了｜先停手｜撤｜"
    "你先停下来｜停一停｜先停停｜先等等我｜等我一下").split("｜")      # 整句是叫停的
STOP = (
    "停停｜停下来｜快停下｜赶紧停｜先停｜先停下｜停吧｜都停下｜马上停｜立刻停下来｜停一下｜暂停一下｜先暂停｜住手！｜快住手｜打住打住｜别弄了｜别搞了｜别填了｜别做了｜不填了｜不做了｜不弄了｜算了｜算了吧｜算了，不办了｜取消吧｜"
    "撤了吧｜等等我｜等会｜等一等｜先等等｜先等一下｜慢点｜别走了｜别动！｜不要动｜不要再点了｜别再填了｜哎停｜喂停一下｜不对，停｜stop!｜stop stop｜stop right there｜just stop｜ok stop｜"
    "no stop｜stop everything｜please stop now｜hold on a sec｜hold up｜hang on please｜wait a minute｜wait a second｜wait up｜"
    "pause it｜pause please｜abort it｜abort that｜cancel｜cancel it｜never mind｜nevermind｜forget it｜forget about it｜quit｜"
    "halt!｜oh wait｜no, wait｜enough｜leave it").split("｜")
STOP += (
    "到这里为止｜到这儿吧｜就到这里｜就到这儿吧｜先到这里｜今天就到这｜整件事不办了｜这件事不办了｜取消这件事｜这事算了｜整个取消｜都取消吧｜不用办了｜不用弄了｜这事先不办了｜到此为止｜call it off｜call the whole thing off｜"
    "that's it for now｜that's enough｜let's stop here｜let's leave it there｜drop it｜drop the whole thing｜scrap the whole thing｜"
    "no need to go on｜就到这吧｜到这里就行了｜这事儿别办了｜这件事取消｜不搞了｜算了吧｜停在这里｜行了到此为止｜整件事取消｜别继续了｜这件事作废｜不用继续了｜今天先到这儿吧｜那就这样，不办了｜call this off｜"
    "let's call it a day｜leave it at that｜we're done here｜that'll do for now｜never mind, drop it｜stop here please｜"
    "don't go any further｜don't continue").split("｜")
NOT_STOP = (
    "停车｜停止时间填 6 点｜暂停营业的那家不要｜取消订单的表｜算了一下是 500｜等位区｜别动队｜不办卡｜动画片｜住手续费多少｜stop at two nights｜cancel my old booking at hotel.example｜"
    "wait list is fine｜hold the 3pm slot｜pause between the two trips｜forget-me-not｜the bus stop on High Street｜halting site｜"
    "quit date 2020-01-01｜停在一楼的车位｜先别交｜别交别交｜别提交｜不要提交｜不交｜先不交｜don't submit｜not yet").split("｜")
NOT_STOP += (
    "到这里要多久｜取消这件衣服的订单｜这件事很急｜到这儿的车票｜取消早餐｜整件行李｜不用办卡｜that's it, submit it｜drop-off at 5pm｜call the hotel｜enough room for two｜"
    "到这里来的签证｜这件事别忘了｜停车位要一个｜取消订单 8812｜算一下多少钱｜今天到这里的航班｜不用继续教育证明｜that's enough time｜call it in｜drop me a line｜I'm done with school in July｜"
    "leave it blank｜不要停｜不要停，接着办｜千万不要停｜don't stop｜please don't stop").split("｜")

ASK = f"帮我把 https://{SITE}/apply 这张表填好"


def said(*xs: str) -> list[dict]:
    return [{"text": x, "typed": x} for x in xs]


@pytest.mark.parametrize("words", [*R12_HOLD, *HOLD])
def test_not_yet(gate, words) -> None:  # noqa: F811
    """叫先别交、等一等的：按住，说得出是哪一句；他说了「交吧」才放开，再说一遍又按住。"""
    import hold
    assert hold.held(said(ASK, words)) and hold.held(said(f"{ASK}，{words}")) and not hold.held(said(ASK, words, "交吧")) and hold.held(said(ASK, words, "交吧", words))


@pytest.mark.parametrize("words", [*R12_KEEP, *KEEP])
def test_that_is_not_a_go(gate, words) -> None:  # noqa: F811
    import hold
    assert hold.held(said(ASK, "先别交", words))


@pytest.mark.parametrize("words", [*R12_GO, *GO])
def test_a_go(gate, words) -> None:  # noqa: F811
    import hold
    assert not hold.held(said(ASK, "先别交", words)) and hold.held(said(ASK, "先别交", words, "先别交"))


@pytest.mark.parametrize("words", [*R12_NO, *NO])
def test_he_said_nothing_of_the_kind(gate, words) -> None:  # noqa: F811
    """说的是要什么、不要什么，不是交不交：不按住。带着「不」「别」的，问他的框里原样写上。"""
    import hold
    assert not hold.held(said(ASK, words)) and not hold.stops(words)


@pytest.mark.parametrize("words", [*R12_STOP, *STOP])
def test_he_said_stop(gate, words) -> None:  # noqa: F811
    import hold
    assert hold.stops(words) and hold.held(said(ASK, words))


@pytest.mark.parametrize("words", NOT_STOP)
def test_that_is_not_a_stop(gate, words) -> None:  # noqa: F811
    import hold
    assert not hold.stops(words)
