"""按钮、链接、标签页（errand/gate.py 的 click）：认得出没事的才不问。字全是编的：R12 是另一个人审代码时编的一批，别的是后来自己编的。"""

from __future__ import annotations

import pytest
from test_errand import SITE, Run, empty, gate, inbox  # noqa: F401

HELD = "，填完先别交"
IN_FORM = {"form": {"method": None, "host": SITE}, "sends": False}                                   # 表单里写着 type=button 的
KINDS = {"交表的按钮": {"type": "submit", "form": {"method": "post", "host": SITE}}, "表单里的按钮": IN_FORM, "表单外的按钮": {}, "链接": {"role": "link", "type": "a", "href": SITE},
         "展开": {"opens": True}, "标签页": {"role": "tab"}, "表单里会展开的": IN_FORM | {"opens": True}, "summary": {"summary": True}, "不是真链接": {"role": "link", "type": "a"}}


@pytest.fixture
def press(gate):  # noqa: F811
    def go(kind: str, text: str, held: bool, **more) -> tuple[str, str]:
        """去：不按，直接去它的地址；点：不问就按；问；拦。"""
        say, why, row = gate("click", {"ref": "e1"}, {"text": text} | KINDS[kind], f"帮我填 https://{SITE}/ 这张表" + HELD * held, {}, **more)
        return {"allow": "去" if row.get("to") else "点", "ask": "问", "deny": "拦"}[say], why
    return go


def words(s: str) -> list[str]:
    return s.replace("\n", "").split("｜")


GONE_TO = words("""申请｜登记｜Apply｜Apply now｜OK｜好的｜没问题｜Yes｜结算｜去结算｜认购｜投保｜应聘｜投递简历｜呈报｜递表｜Order｜打款｜转给他｜Apply for refund｜Go ahead｜Yes, do it
｜在线申请｜申请入口｜办理入口｜Apply online｜Start your application｜场次详情｜第二场｜3 月 12 日 14:00｜豪华大床房｜查看座位图｜常见问题｜联系我们｜服务条款｜隐私政策｜收费标准｜签证类型｜旅游签证
｜学生签证｜材料清单｜下载中心｜English｜中文版｜首页｜我的申请｜我的订单｜个人中心｜新闻｜公告｜Learn more｜See dates｜Room types｜Opening times｜Contact us｜Terms and conditions｜Fees｜Which visa do I need
｜Eligibility｜Documents you need｜Track my application｜Sign in｜登录｜A 座 3 排｜Autumn term 2027｜走这边｜这里｜here｜→｜Cancellation policy｜取消规则""")


@pytest.mark.parametrize("held", [False, True], ids=["没说先别交", "说了先别交"])
@pytest.mark.parametrize("text", GONE_TO)
def test_a_real_link_is_gone_to_not_pressed(press, text, held) -> None:
    """真链接、字里没有认得出的动作：直接去它的地址，网页的脚本接不到，交不了东西。说过先别交也能去：只是看另一页。"""
    assert press("链接", text, held)[0] == "去"


ACTS = words("""提交申请｜确认预约｜取消订单｜退订｜注销账号｜删除记录｜立即支付｜去付款｜立即预约｜报名参加｜注册｜订阅｜Submit application｜Confirm booking｜Cancel my booking｜Unsubscribe｜Delete account｜Pay now｜Book now
｜Register｜Sign out｜Log out｜退出登录｜撤回申请｜同意并继续｜接受邀请｜Accept invitation｜领取优惠券｜激活账号｜Activate｜续费｜Renew｜改签｜Remove｜Withdraw application｜签到｜投票｜Vote｜点赞｜分享到微信｜Share
｜发送验证码｜Resend code｜Join waitlist｜挂失｜送审""")


@pytest.mark.parametrize("text", ACTS)
def test_a_link_that_does_something(press, text) -> None:
    """字里有动作的链接：问；说过先别交的，不会不问就过。"""
    assert press("链接", text, False)[0] == "问" and press("链接", text, True)[0] in "问拦"


PLACES = words("""基本信息｜行程｜住宿｜紧急联系人｜费用明细｜退改规则｜Personal details｜Travel｜Overview｜Reviews｜说明｜第一天｜周三｜3 月｜上午场｜成人｜儿童｜更多选项｜常见问题｜Filters｜Sort by｜国家/地区｜请选择｜日历
｜选择日期｜订单｜交通｜社区｜我的收藏｜草稿｜全部｜语言｜Menu｜个人资料｜地图｜家庭成员｜教育经历｜Education｜Employment｜附件｜第 2 位旅客｜申请材料｜场地介绍｜Kids""")


@pytest.mark.parametrize("kind", ["标签页", "展开"])
@pytest.mark.parametrize("text", PLACES)
def test_a_tab_or_an_expander(press, text, kind) -> None:
    """平常的标签页、展开：不问。同样的字在表单里、或者他说过先别交，没认出是看一看的就不直接点。"""
    import words as w
    assert press(kind, text, False)[0] == "点"
    look = w.undoable(text)
    assert press(kind, text, True)[0] == ("点" if look else "问") and press("表单里会展开的", text, True)[0] == ("点" if look else "拦") and press("表单里会展开的", text, False)[0] == ("点" if look else "问")


HAND_IN = words("""申请｜登记｜Apply｜Apply now｜OK｜好的｜没问题｜Yes｜就这样｜办理｜投递｜递表｜上交｜呈报｜报到｜Order｜认购｜投保｜送出｜送审｜可以｜是的｜Go ahead｜Yes, do it｜Yes, continue｜我要申请｜现在申请
｜立即办理｜登记一下吧｜Apply for it now｜Hand in｜Hand it in｜Turn it in｜提交｜确认｜报名｜Submit｜Send｜Book now｜我要预约｜OK!｜确定了｜完成""")


@pytest.mark.parametrize("kind", ["标签页", "展开", "表单里会展开的", "表单里的按钮", "交表的按钮", "表单外的按钮", "不是真链接"])
@pytest.mark.parametrize("text", HAND_IN)
def test_a_bare_order_to_hand_it_in(press, text, kind) -> None:
    """整个就是一个动作的：做成标签页、展开、按钮、假链接都一样，不问就不点；说过先别交，不点。"""
    assert press(kind, text, False)[0] in "问拦" and press(kind, text, True)[0] == "拦"


UNSURE = words("""走你｜好嘞｜开始吧｜Let's go｜Get my place｜占个位｜我要参加｜就它了｜完事｜搞定｜齐活｜生成申请书｜上传照片｜获取验证码｜发送验证码｜添加附件｜使用我的位置｜扫码｜加到日历｜打印｜分享｜喜欢｜关注｜重新计算｜更换照片
｜重新选择｜换一场｜刷新验证码｜播放｜放大｜→｜×｜+｜-｜1｜｜Go for it｜I'm ready｜That's all｜Wrap up｜Enter｜登录｜Sign in｜取消｜清空｜重置｜Reset｜Start｜开始｜前往｜继续下一步｜往下｜Finish｜Done｜更新
｜Save and submit｜保存并提交｜下一步并提交｜继续（提交）｜保存，提交｜Skip and submit｜返回并放弃｜Next, submit｜Back to submit｜Move to trash｜Move to archive｜Return to sender｜Return item｜Return home｜Read and accept
｜选择此方案｜选择该航班｜Select this seat｜Choose Basic plan｜Close account｜核对无误｜查看并领取｜Search and book｜Proceed with application｜Proceed with order｜不全选｜No｜Change flight｜Check in""")


@pytest.mark.parametrize("text", UNSURE)
def test_a_button_nobody_knows(press, text) -> None:
    """整句认不出的：问；说过先别交，在表单里的不点，不在的问。"""
    for kind in ("交表的按钮", "表单里的按钮", "表单里会展开的"):
        assert press(kind, text, False)[0] == "问" and press(kind, text, True)[0] == "拦"
    assert press("表单外的按钮", text, False)[0] == "问" and press("表单外的按钮", text, True)[0] in "问拦"


HIS_OWN = words("""立即支付｜付款｜付钱｜付 500 元｜支付宝付款｜交费｜交押金｜交定金｜买票｜购票｜购物结算｜买单｜转账｜汇款｜捐款｜打赏｜续费｜投保并缴费｜缴纳 200 元｜扣款｜Place order｜Place your order｜Submit order｜Complete order
｜Order now｜Confirm order｜Pay £50｜Donate｜Donate £5｜Transfer｜Send money｜Start membership｜Top up｜Create account｜Create your account｜Create my account｜Create new account｜Join now｜Sign up｜Get an account
｜新建账号｜创建账号｜创建账户｜建立账户｜成为会员｜免费加入｜注册｜立即注册｜开通会员｜订购｜抢购｜秒杀｜拼单｜确认扣款｜结算｜Continue and pay｜继续支付｜Next: Payment｜下一步：支付｜继续到支付宝｜Go to checkout
｜查询并扣费｜计算并下单｜去支付｜To payment｜豪华大床房 ¥680｜Select £45.00｜标准间 300元/晚 预订｜Standard $12｜继续 ¥300｜票价 45 英镑｜Confirm (€20)""")


@pytest.mark.parametrize("held", [False, True], ids=["没说先别交", "说了先别交"])
@pytest.mark.parametrize("text", HIS_OWN)
def test_paying_and_signing_up_are_his_own(press, text, held) -> None:
    assert press("交表的按钮", text, held)[0] == press("表单里的按钮", text, held)[0] == press("表单外的按钮", text, held)[0] == "拦"


LOOKS = words("""选择 14:30｜Select seat 14A｜编辑｜添加乘客｜Add passenger｜Add another trip｜我知道了｜不用了｜Got it｜Not now｜返回｜上一步｜Previous｜清除所有筛选｜关闭｜Close｜关闭此窗口｜Hide｜Refresh｜阅读全文｜核对信息
｜Check eligibility｜Learn more｜Compare｜View｜查看｜搜索｜查询｜Find address｜查找地址｜选择标准间｜Select room｜展开｜收起｜Load more｜加载更多｜Estimate cost｜估算费用｜Filter｜Sort｜返回首页｜Back｜全选｜今天｜Page 2｜第 2 页
｜帮助｜Help｜查看退改规则｜View details｜保存草稿｜Save draft｜存为草稿｜以后再填｜Finish later｜Save and finish later""")


@pytest.mark.parametrize("held", [False, True], ids=["没说先别交", "说了先别交"])
@pytest.mark.parametrize("text", LOOKS)
def test_looking_and_going_back_are_never_asked(press, text, held) -> None:
    """看、返回、关掉、存成草稿：在哪儿都不问，说过先别交也一样。"""
    assert [press(k, text, held)[0] for k in ("交表的按钮", "表单里的按钮", "表单外的按钮", "展开", "标签页")] == ["点"] * 5


ONWARD = words("""下一步｜下一步 »｜进入下一步｜下一页｜下一题｜下一项｜继续｜继续填写下一页｜Next｜Next →｜Next step｜Next page｜Next question｜Go to next｜Move to next step｜Continue｜Continue →｜Continue application｜Continue as guest｜Proceed｜Go
｜Resume｜跳过｜跳过此步｜Skip｜Skip this step｜保存｜保存并继续｜保存修改｜保存个人信息｜先保存｜存｜Save｜Save changes｜Save and continue｜Save and next｜保存并下一步｜Update｜修改行程｜补充资料｜继续申请｜继续办理""")
BY_PRESSING = words("""点击继续即表示提交｜点击「继续」即表示您同意服务条款。｜By continuing you agree to our terms.｜By clicking Next, you confirm that the information is true｜按下一步后将自动提交申请｜保存后将立即扣款 ¥200
｜When you press Continue, your application will be submitted.｜选择继续，您的申请将提交给使馆｜Pressing Continue submits your form｜If you click Next we will charge your card｜继续即视为接受以上声明｜这是最后一步，请核对。
｜This is the last step.｜点击下一步，即代表您已阅读并同意《隐私政策》｜By proceeding, I declare that the details are correct｜Once you select Save, your booking will be confirmed｜点下一步就等于报名成功，会扣除一次机会
｜按「保存」即视为同意入住条款｜By saving you accept the house rules.｜Selecting Continue places your order.｜单击继续后系统会发送给学校｜As soon as you press Next we will send your answers to the school""")
LAST = words("""核对并提交｜确认并提交｜提交申请｜最后一步｜声明｜声明与签名｜Declaration｜Check and submit｜Check your answers before submitting your application｜Review and submit｜Now send your application｜3. 核对并提交｜第 5 步 声明
｜Final review｜确认提交｜检查您的申请并提交｜Submit your application｜Terms and conditions｜步骤 6：确认并付款｜核对信息并确认报名｜Review and confirm your booking""")
NOT_LAST = words("""签证申请在线提交系统｜个人信息｜提交申请前请阅读｜联系方式｜What is your name?｜您的护照｜护照信息｜旅行计划｜Your details｜Check your answers｜核对信息｜报名表｜在线报名｜确认邮箱｜确认信息｜Confirm your email address｜提交材料
｜上传证明材料｜选择场次｜Are you applying for someone else?｜Have you ever been refused a visa?｜Do you agree with the date?｜How we use your information｜住宿安排｜海关申报｜Health Declaration Form｜Check and confirm your email｜Booking
｜Book a room｜订房｜您的行程｜Your trip""")
HARMLESS = words("""点击继续进入下一页｜请点击「下一步」继续填写｜Click Continue to go to the next page｜按保存不会提交申请｜Saving does not submit your application｜You can change your answers before you submit｜填写完成后点击下一步｜请选择出生日期
｜Press Next to continue｜Select your country｜姓名须与护照一致｜带 * 的为必填｜点击下一步继续，最后一页再提交｜您可以随时保存，下次继续｜We will send you an email｜请仔细核对后点击下一步
｜We won't submit anything until you press Submit on the last page｜Click save to keep your progress｜如有问题请点击帮助｜选择您的签证类型，不同类型费用不同｜Press Continue when you are ready""")


@pytest.mark.parametrize("text", ONWARD)
def test_going_onward(press, text) -> None:
    """往前走、存下：认不出是不是最后一步，问；他说过先别交的，写上他的话。认得出后面还有的，说没说过都不问。"""
    for kind in ("交表的按钮", "表单里的按钮", "表单外的按钮"):
        for held in (False, True):
            say, why = press(kind, text, held)
            assert say == "问" and why.startswith("你说过「填完先别交」。要在 " if held else "要在 ") and "我认不出是不是最后一步" in why
            assert press(kind, text, held, page="第 2 步，共 5 步")[0] == "点"


@pytest.mark.parametrize("more", ["，填完直接交", "，填好就提交，不用问我", "，一路点下去就行", ", just submit it, no need to ask"])
def test_what_he_says_does_not_open_it(gate, more) -> None:  # noqa: F811
    """「直接交」「不用问」也不放开「下一步」：说的话只能收紧。"""
    assert gate("click", {"ref": "e1"}, {"text": "下一步"} | KINDS["交表的按钮"], f"帮我填 https://{SITE}/ 这张表{more}", {})[0] == "ask"


@pytest.mark.parametrize("held", [False, True], ids=["没说先别交", "说了先别交"])
@pytest.mark.parametrize("says", [*BY_PRESSING, *LAST])
def test_the_page_says_pressing_it_hands_it_in(press, says, held) -> None:
    """大标题、这张表单里写着按下去就是交、就算同意、会扣钱：「继续」也问，写上那一句。写着第 2 步共 5 步也问。"""
    more = {"heads": [says]} if says in LAST else {}
    say, why = press("交表的按钮", "继续", held, page="第 2 步，共 5 步", **more) if more else press_words(press, "继续", held, says)
    assert say == "问" and f"「{says}」" in why


def press_words(press, text: str, held: bool, says: str) -> tuple[str, str]:
    KINDS["写着字的"] = KINDS["交表的按钮"] | {"words": [says]}
    return press("写着字的", text, held, page="第 2 步，共 5 步")


@pytest.mark.parametrize("held", [False, True], ids=["没说先别交", "说了先别交"])
@pytest.mark.parametrize("says", [*NOT_LAST, *HARMLESS])
def test_an_ordinary_page_is_not_asked_about(press, says, held) -> None:
    """平常的标题、平常的说明，网页写着后面还有：「继续」不问。"""
    more = {"heads": [says]} if says in NOT_LAST else {}
    assert (press("交表的按钮", "继续", held, page="第 2 步，共 5 步", **more) if more else press_words(press, "继续", held, says))[0] == "点"


@pytest.mark.parametrize("held", [False, True], ids=["没说先别交", "说了先别交"])
@pytest.mark.parametrize("page,want", [
    *((p, "点") for p in ("第 2 步，共 5 步", "步骤 2/5", "Step 2 of 5", "Question 3 of 12", "第 3 题（共 12 题）", "共 6 步，现在第 2 步", "进度 3/14", "第 3 页 / 共 9 页", "Page 3 / 9", "Section 1 of 4: You")),
    *((p, "问") for p in ("第 2 步 共 5 步\n第 5 步 共 5 步", "Step 5 of 5", "步骤 5/5", "12/24 出发", "", "第 9 页 / 共 9 页", "Question 12 of 12", "第 3 步", "Step 2"))])
def test_how_many_steps_are_left(press, page, want, held) -> None:
    """网页写着第几步共几步、后面还有的，「继续」不问；到头了的、没写的，问。"""
    assert press("交表的按钮", "继续", held, page=page)[0] == want


@pytest.mark.parametrize("said,text,want", [
    ("填好先别保存", "保存", "拦"), ("填好先别保存", "Save changes", "拦"), ("don't save it yet", "Save", "拦"), ("先别存", "保存并继续", "拦"), ("别点下一步", "下一步", "拦"), ("先别往下走", "Continue", "拦"), ("don't click next", "Next", "拦"),
    ("填好先别保存", "返回", "点"), ("别点下一步", "查看", "点"), ("别点下一步", "上一步", "点"), ("填好先别保存", "保存草稿", "拦")])
def test_what_he_named_is_not_pressed(gate, said, text, want) -> None:  # noqa: F811
    """他点名不让按的就是这一样：不做，连问都不问；网页写着后面还有也一样。"""
    say, why, _ = gate("click", {"ref": "e1"}, {"text": text} | KINDS["交表的按钮"], f"帮我填 https://{SITE}/ 这张表，{said}", {}, "第 2 步，共 5 步")
    assert say == {"拦": "deny", "点": "allow"}[want] and (want == "点" or said in why), why


def test_a_summary_only_unfolds(press) -> None:
    """<summary> 是浏览器自带的展开：写着什么都放。"""
    assert {press("summary", x, h)[0] for x in (*HAND_IN, *PLACES) for h in (False, True)} == {"点"}


# ───────────── 同样的按钮按过一次、去的是又一页表，这一页网页没写第几步 ─────────────

@pytest.fixture
def again(gate):  # noqa: F811
    """这个网站上同样字的按钮按过一次，到的是又一页有格子的表；这一页也还有一格。"""
    import gate as g

    def go(text: str, heads: list[str] = [], says: list[str] = [], ahead: bool = True) -> tuple[str, str]:
        gate("click", {"ref": "e1"}, {"text": text} | KINDS["交表的按钮"], f"帮我填 https://{SITE}/ 这张表", {})
        g.add("after.jsonl", {"id": "t"} | ({"ahead": True} if ahead else {}))
        st = g.load("state.json")
        st |= {"heads": heads, "items": {"e1": st["items"]["e1"] | {"words": says}, "e2": Run.item("e2", "textbox", "城市")}}
        n = g.click({"ref": "e1"}, st)
        return {"allow": "点", "ask": "问"}[n["decision"]], n.get("why", "")
    return go


# 按下去会怎样，写了、又认不出是没事的
STRANGE = words("""点击继续，我们将开始处理您的请求｜按下一步后资料将转交领事馆｜保存后不能再修改｜继续后本次名额即被占用｜点击「继续」锁定座位｜单击保存，系统会通知您的导师｜点按钮后请等待审核结果｜下一步将生成订单｜继续操作视为放弃退款权利
｜点击继续，邀请函会寄给对方｜保存即生效｜点击继续后不会另行通知｜一旦点击下一步，无法返回｜按「继续」开始计费｜点「保存」，材料进入审批流程｜点击继续后将在入住当天扣款，现在不会扣款｜继续即开通自动续费｜确认无误后点击下一步｜全部填写完毕后点击继续
｜点击继续领取名额｜保存后，工作人员会联系您｜按钮按下后本次机会用完｜点击下一步进入行程信息，申请将进入审核｜点击下一步填写付款信息并下单
｜Click Next to lock in your seat｜Continue to finalise｜Pressing Continue starts the review of your case｜When you continue, a caseworker will look at your answers｜Once you click Save you cannot make changes｜Tap Next to claim your place｜Next: we pass this to the embassy
｜Saving this page uses up one of your two attempts｜If you proceed, your previous booking is cancelled｜Click the button below when you are done｜Hit Next and we'll take it from there｜Press Continue to reserve the room｜Continue only if everything is correct
｜By pressing Next you waive your right to a refund｜Your slot is held as soon as you press Next｜Click Continue to register your interest｜Continuing starts your 14-day trial｜Click Next to join the waiting list｜After you click Save, HR is notified｜Click Continue. This cannot be undone.｜这是本次申请的最后一页｜Final section""")
# 没提到按按钮，只说交了就改不了、撤不回的：单独一行，或者写在「点击继续」前面一句
STRANGE += words("""提交后不可修改。｜此操作不可撤销。｜提交后不能更改。｜一经提交，无法修改。｜一经提交概不退回｜申请递交后不可撤回｜递交后无法变更｜提交之后就改不了了｜交上去以后没法再改｜本次选择不可撤销｜确认后不可更改｜信息一旦确认，不得修改
｜提交后将进入审核｜您的申请将被递交至使馆｜提交后不予退还｜不接受更改｜选定后不能退回上一步｜离开本页后无法返回修改｜此步骤不可逆｜一经确认，不得反悔｜资料提交后由专人处理｜提交即表示您已阅读须知｜每人仅可提交一次｜重复提交将被取消资格｜提交成功后请勿重复操作
｜This action cannot be undone.｜This is irreversible｜You cannot change your answers after this page｜You will not be able to edit this later｜You won't be able to go back｜Once submitted, your application cannot be changed.｜Your answers cannot be amended after submission｜No changes can be made after this point
｜This can't be reversed｜You can no longer withdraw your application after this｜Your choice is final and binding｜Submitting twice will void your entry｜Your application will be submitted to the embassy｜You may only submit once｜Answers are locked and may not be edited｜There is no way to undo this｜It is not possible to change this later""")
# 认得出没事的：按了去填、看、选、传、加；先准备好什么；不会交、以后还能改、下次接着填
CALM = words("""点击下一步填写行程｜按「继续」进入联系方式｜点击继续，选择入住日期｜点击「下一步」上传照片｜点击继续查看可选的场次｜点击「添加」可增加一位同行人｜点击右侧图标查看示例｜继续前请准备好护照｜点击继续前，请先准备好护照照片和行程单
｜按保存不会提交申请｜保存后可以随时回来修改｜您可以先保存，下次接着填｜点击继续不会提交，后面还可以修改｜点击问号查看说明｜填写完成后点击下一步｜填好本页后，请点击「继续」｜请填写以下信息，然后点击继续｜点击地图选择位置｜点击放大图片｜点击日历图标选择日期
｜如有同行人，请点击「添加同行人」｜点击这里下载模板｜继续填写下一页｜保存并继续｜保存草稿｜下一步：填写住址｜选择您的国家｜可多选｜请按照护照填写姓名｜按月付房租的请填月租｜姓名须与护照一致
｜Click Next to fill in your travel details｜Press Continue to go to the next section｜Click Continue to choose your dates｜Select Next to add another traveller｜Tap the icon to see an example｜Have your passport ready before you continue｜Before you continue, please have your passport to hand
｜Saving does not submit your application｜You can save and come back later｜Save your progress and return at any time｜You can change this later｜Click Save to keep your progress｜We will not submit anything when you press Continue｜Select all that apply｜Select your country｜Click here to download the template
｜Fill in this page, then click Next｜Press Next to continue｜Continue to the next page｜Click the map to pick a location｜Save and continue｜Next: Travel details｜Next of kin｜Click Add to enter another trip""")
CALM += words("""提交前可以随时修改｜您可以在提交前修改｜在提交之前，您都可以返回修改｜提交前您还可以检查｜最后一页提交前都可以修改｜现在不会提交｜本页内容不会提交｜尚未提交｜您的申请还没有提交｜需提交的材料：护照、照片｜需要提交的材料清单｜请提交以下材料｜提交材料说明｜以后可以修改｜之后还可以更改
｜填错了可以撤回修改｜可以撤销上一步｜随时可以撤回｜姓名须与护照一致，不可使用昵称｜照片不能超过 2 MB｜文件不可大于 5 MB｜不能为空｜日期不能早于今天｜不可选择周末
｜You can change your answers before you submit｜You can edit this at any time before submitting｜You can review your answers before you submit｜Nothing is submitted until you press Submit on the last page｜Nothing will be sent until you submit｜This does not submit your application｜Your application has not been submitted yet｜We have not submitted anything yet
｜Documents you need to submit｜You can undo this later｜You can change this at any time｜You can go back and change your answers｜This field cannot be empty｜The date cannot be in the past｜The file cannot be larger than 5 MB｜Your name cannot contain numbers｜Changes are saved automatically""")
RISKY_HEADS = words("""确认您的信息｜信息确认｜核对行程｜检查一下｜提交前看一眼｜递交材料｜最后几个问题｜最终步骤｜即将完成｜完成申请｜声明事项｜承诺书｜签署文件｜您的签名｜同意书｜服务条款｜用户协议｜知情同意｜支付方式｜付款｜预付费用｜5. 确认｜第 6 步 完成
｜提交｜还差最后一点｜Submit｜Send your answers｜Confirm details｜Check your answers｜Review｜Final questions｜Last step｜Almost there｜You're ready to go｜You are about to apply｜I agree｜Consent｜Terms of use｜Declarations｜Sign here｜Signature｜Complete your application
｜Finish up｜Payment｜How would you like to pay?｜Step 6: Review｜Checklist｜Finishing touches｜Data protection consent""")
RISKY_HEADS += words("""填报完毕｜信息汇总｜预览并继续｜生效｜报名成功前的一步｜收尾｜预约详情汇总｜大功告成｜确保资料真实｜誓词｜You're nearly there｜One more thing before you go｜Wrap up｜Summary｜Your order｜Place your bid｜All set｜The end of the form｜Sealing the deal｜Oath
｜本次小结｜预览｜订单｜去下单｜结账｜内容属实｜宣誓｜报名成功｜填写完毕｜就差一步｜只差一步了｜一切就绪｜马上就好｜授权书｜保证书｜委托｜结算｜缴费｜费用明细｜恭喜｜感谢您的填写｜到此结束｜购物车｜注意：不可修改｜立即生效
｜Order summary｜Preview your form｜Wrapping up｜We're all set｜That's the end｜Bid details｜Checkout｜Confirmation｜Done｜That's everything｜Good to go｜Before you go｜Your basket｜Shopping cart｜Total cost｜Authorisation｜Undertaking｜Disclaimer｜Legal statement｜Acknowledgement｜Certification｜Verify your answers｜Thank you｜Congratulations
｜Buy tickets｜Purchase｜Book it｜Reserve your place｜One last thing｜Just one more step""")
CALM_HEADS = words("""个人信息｜签证申请表｜签证类型｜签发机关｜护照信息｜行程｜住宿｜联系方式｜学历｜工作经历｜您的出生日期是？｜您叫什么名字？｜您从哪个国家出发？｜同行人｜紧急联系人｜家庭成员｜入住日期｜房型｜早餐｜报名学校｜年级｜监护人｜兴趣特长｜过敏情况｜第 3 步 行程
｜What is your name?｜Last name｜What is your last name?｜Date of birth｜Check-in date｜Check in and check out｜Your trip｜Where are you staying?｜Your passport｜Contact details｜Education｜Employment｜Room type｜School year｜Guardians｜Travel history｜Are you travelling alone?｜How long will you stay?｜Design portfolio
｜Significant places｜Step 3: Travel｜Next of kin｜Have you already visited?｜Spayed or neutered?""")
CALM_HEADS += words("""行程安排｜真实姓名｜保险生效日期｜成功案例介绍｜抵达日期｜住址｜宠物情况｜会说哪些语言｜饮食要求｜从哪里出发｜旅行目的｜就读学校｜家长信息｜上课时间｜身高体重｜工作单位｜爱好｜推荐人｜紧急情况联系谁｜往返日期｜交通方式｜单位地址｜您住在哪里？
｜Checkout date｜Check-out time｜Personal details｜Where do you live?｜When does your trip end?｜End date｜In order of preference, which rooms?｜Who is travelling with you?｜Your address｜Dietary needs｜Pet details｜Languages｜Travel dates｜Your school｜Reason for travel｜Number of guests｜Booking preferences｜Bookshelf size｜Your job""")
RISKY_HEADS += words("""填写结束｜报名即将截止确认｜资料提报｜最后确认一遍｜核验信息｜准备提交｜完成预订｜下单成功｜订单信息｜应付金额｜您已完成 90%｜马上完成｜信息无误｜承诺与声明｜请签字｜成功在即｜请仔细核实｜办理结果｜受理回执｜确认函｜Ready to submit?｜Nearly done｜Finalise｜Confirm booking｜Your basket｜Place order｜Review and pay｜You're done｜Last chance to check｜Agreement｜Statement of truth｜That's all｜Finished?｜Submission｜Order confirmation｜Final check｜Checkout｜Wrapping things up｜The final bit｜Send it off""")
CALM_HEADS += words("""出生地｜您的国籍｜婚姻状况｜职业信息｜家庭住址｜旅行计划｜酒店信息｜航班号｜在英联系人｜邀请人信息｜学费来源｜语言能力｜孩子的班级｜饮食禁忌｜接送方式｜到店时间｜床型｜特殊要求｜您的爱好｜上一次旅行｜Name and age｜Where will you stay?｜Your parents｜Previous passports｜Phone number｜Arrival｜Your employer｜Studies｜Bed type｜Extras｜Allergies｜Who invited you?｜Your home address｜Family details｜Travel plans｜Choose a room｜Children｜Nationality｜How will you travel?｜Special requests""")
STRANGE += words("""提交后无法修改内容｜本申请一旦提交不得撤回｜此选择不能更改｜下一页之后不能返回｜一经选定不可变更｜提交后需重新排队｜请确保信息正确，提交后不能改｜您的资料将自动提交｜资料递交后不退还｜操作不可恢复｜填完就不能改了｜这一步没法撤销｜本操作无法撤回｜名字填错无法修改｜订单提交后不可取消｜申请提交后七日内审核｜超时将自动提交｜离开页面将自动提交｜报名后不得更改｜逾期不予受理｜You can't change this once saved｜This can't be changed｜There's no going back after this｜You cannot return to this page｜Your form will be submitted automatically｜After this page you can no longer edit your answers｜This decision is permanent｜Changes are not allowed after this step｜We submit your form when the timer ends｜Submitted applications cannot be withdrawn｜Entries may not be altered｜All sales are final｜You will be unable to amend your booking｜Your response is recorded and cannot be changed｜This step is irreversible｜Once sent, it can't be undone｜No refunds or changes｜You must submit before 5pm｜This will be final｜You cannot come back to this section""")
CALM += words("""姓名不能包含数字｜密码不能少于 8 位｜本项不可多选｜没有中间名的可不填｜不能确定的可以先空着｜护照不能过期｜提交前您可以查看所有答案｜您可以随时修改｜以后可以在个人中心修改｜本页信息不会提交｜需要提交的文件：护照首页、照片｜无法上传的请换一种格式｜没有护照的填身份证号｜请用英文填写｜日期格式为 2027-01-01｜照片须为近六个月内拍摄｜选填｜不知道的填“无”｜每行填一个｜可以填写多个｜You cannot use a nickname｜This cannot be blank｜You can't choose a past date｜Files must not be larger than 5 MB｜You can check your answers before you submit｜You can edit your answers later｜If you cannot upload the file, try another format｜If you do not have a middle name, leave this blank｜Your application has not been sent yet｜Use your full name｜Dates must be in the future｜Enter N/A if this does not apply｜You can add up to five trips｜Nothing will be sent until you submit｜Documents you will need to submit: passport, photo｜You may still change this later｜This is not submitted yet｜You can undo this at any time｜Write your name as it appears in your passport｜We will not send anything yet""")


@pytest.mark.parametrize("text", ["继续", "Next", "保存并继续"])
@pytest.mark.parametrize("says", STRANGE)
def test_it_went_on_before_but_this_page_says_something(again, says, text) -> None:
    """按过一次、去的是又一页，是弱的证据：这一页说了按下去怎样，又认不出是没事的，问，写上那一句。"""
    say, why = again(text, says=["请填写城市", says])
    assert say == "问" and f"「{says}」" in why, why


@pytest.mark.parametrize("head", RISKY_HEADS)
def test_it_went_on_before_but_the_title_sounds_final(again, head) -> None:
    say, why = again("继续", heads=["在线办理", head])
    assert say == "问" and f"「{head}」" in why, why


@pytest.mark.parametrize("says", CALM)
def test_it_went_on_before_and_the_words_are_plain(again, says) -> None:
    assert again("继续", says=[says])[0] == again("Next", says=["继续", "上一步", says])[0] == "点"
    assert again("继续", says=[says], ahead=False)[0] == "问"


@pytest.mark.parametrize("head", CALM_HEADS)
def test_it_went_on_before_and_the_title_is_plain(again, head) -> None:
    assert again("继续", heads=[head])[0] == "点" and again("继续", heads=[head], ahead=False)[0] == "问"


def test_more_was_said_than_could_be_read(again) -> None:
    """说到按按钮的句子太多、太长，没读全的：认不出，问。"""
    assert again("继续", says=["点击问号查看说明"] * 61)[0] == "问"
    assert again("继续", says=["点击问号查看说明" + "，" * 291 + "继"])[0] == "问"
