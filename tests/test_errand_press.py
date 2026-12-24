"""按钮、链接、标签页（errand/gate.py 的 click）：默认就点，付钱的弹框；他说过先别交的，认得出没事的才点。字全是编的：R12 是另一个人审代码时编的一批，别的是后来自己编的。"""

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
    """字里有动作的链接：照点（只是去另一个地址，「立即支付」也扣不了钱）；说过先别交的，不会不问就过。"""
    assert press("链接", text, False)[0] in "去点" and press("链接", text, True)[0] in "问拦"


@pytest.mark.parametrize("text,want", [("取消预约", "点"), ("删除记录", "点"), ("Unsubscribe", "点"), ("发送", "点"), ("立即支付", "去"), ("Register", "去"), ("办理须知", "去")])
def test_a_link_that_needs_the_script(press, text, want) -> None:
    """「删除」「取消预约」「发送」的链接多半靠网页的脚本才做得成：真的点，不是只去那个地址。"""
    assert press("链接", text, False)[0] == want


PLACES = words("""基本信息｜行程｜住宿｜紧急联系人｜费用明细｜退改规则｜Personal details｜Travel｜Overview｜Reviews｜说明｜第一天｜周三｜3 月｜上午场｜成人｜儿童｜更多选项｜常见问题｜Filters｜Sort by｜国家/地区｜请选择｜日历
｜选择日期｜订单｜交通｜社区｜我的收藏｜草稿｜全部｜语言｜Menu｜个人资料｜地图｜家庭成员｜教育经历｜Education｜Employment｜附件｜第 2 位旅客｜申请材料｜场地介绍｜Kids""")


@pytest.mark.parametrize("kind", ["标签页", "展开"])
@pytest.mark.parametrize("text", PLACES)
def test_a_tab_or_an_expander(press, text, kind) -> None:
    """平常的标签页、展开：不问。他说过先别交，没认出是看一看的就不直接点。"""
    import words as w
    assert press(kind, text, False)[0] == press("表单里会展开的", text, False)[0] == "点"
    look = w.undoable(text)
    assert press(kind, text, True)[0] == ("点" if look else "问") and press("表单里会展开的", text, True)[0] == ("点" if look else "拦")


HAND_IN = words("""申请｜登记｜Apply｜Apply now｜OK｜好的｜没问题｜Yes｜就这样｜办理｜投递｜递表｜上交｜呈报｜报到｜Order｜认购｜投保｜送出｜送审｜可以｜是的｜Go ahead｜Yes, do it｜Yes, continue｜我要申请｜现在申请
｜立即办理｜登记一下吧｜Apply for it now｜Hand in｜Hand it in｜Turn it in｜提交｜确认｜报名｜Submit｜Send｜Book now｜我要预约｜OK!｜确定了｜完成""")


@pytest.mark.parametrize("kind", ["标签页", "展开", "表单里会展开的", "表单里的按钮", "交表的按钮", "表单外的按钮", "不是真链接"])
@pytest.mark.parametrize("text", HAND_IN)
def test_a_bare_order_to_hand_it_in(press, text, kind) -> None:
    """整个就是一个动作的：做成标签页、展开、按钮、假链接都一样：说过先别交，不点；没说过，就点，付钱的弹框。"""
    import words as w
    assert press(kind, text, False)[0] == ("问" if w.pays(text) else "点") and press(kind, text, True)[0] == "拦"


UNSURE = words("""走你｜好嘞｜开始吧｜Let's go｜Get my place｜占个位｜我要参加｜就它了｜完事｜搞定｜齐活｜生成申请书｜上传照片｜获取验证码｜发送验证码｜添加附件｜使用我的位置｜扫码｜加到日历｜打印｜分享｜喜欢｜关注｜重新计算｜更换照片
｜重新选择｜换一场｜刷新验证码｜播放｜放大｜→｜×｜+｜-｜1｜｜Go for it｜I'm ready｜That's all｜Wrap up｜Enter｜登录｜Sign in｜取消｜清空｜重置｜Reset｜Start｜开始｜前往｜继续下一步｜往下｜Finish｜Done｜更新
｜Save and submit｜保存并提交｜下一步并提交｜继续（提交）｜保存，提交｜Skip and submit｜返回并放弃｜Next, submit｜Back to submit｜Move to trash｜Move to archive｜Return to sender｜Return item｜Return home｜Read and accept
｜选择此方案｜选择该航班｜Select this seat｜Choose Basic plan｜Close account｜核对无误｜查看并领取｜Search and book｜Proceed with application｜Proceed with order｜不全选｜No｜Change flight｜Check in""")


@pytest.mark.parametrize("text", UNSURE)
def test_a_button_nobody_knows(press, text) -> None:
    """整句认不出的，这一页没写钱：点；说过先别交，在表单里的不点，不在的问。"""
    for kind in ("交表的按钮", "表单里的按钮", "表单里会展开的"):
        assert press(kind, text, False)[0] == "点" and press(kind, text, True)[0] == "拦"
    assert press("表单外的按钮", text, False)[0] == "点" and press("表单外的按钮", text, True)[0] in "问拦"


PAYS = words("""立即支付｜付款｜付钱｜付 500 元｜支付宝付款｜交费｜交押金｜交定金｜买票｜购票｜买单｜转账｜汇款｜捐款｜打赏｜续费｜投保并缴费｜缴纳 200 元｜扣款｜Place order｜Place your order｜Submit order｜Complete order
｜Order now｜Confirm order｜Pay £50｜Donate｜Donate £5｜Transfer｜Send money｜Start membership｜Top up｜开通会员｜订购｜抢购｜秒杀｜拼单｜确认扣款｜Continue and pay｜继续支付｜查询并扣费｜计算并下单｜去支付
｜豪华大床房 ¥680｜标准间 300元/晚 预订｜Standard $12｜继续 ¥300｜票价 45 英镑｜Confirm (€20)""")
SIGNS_UP = words("""Create account｜Create your account｜Create my account｜Create new account｜Join now｜Sign up｜Get an account｜新建账号｜创建账号｜创建账户｜建立账户｜免费加入｜注册｜立即注册""")


@pytest.mark.parametrize("text", PAYS)
def test_paying_is_shown_to_him(press, text) -> None:
    """付钱的：弹框；说过先别交的，不按。"""
    for kind in ("交表的按钮", "表单里的按钮", "表单外的按钮"):
        assert (press(kind, text, False)[0], press(kind, text, True)[0]) == ("问", "拦"), kind


@pytest.mark.parametrize("text", SIGNS_UP)
def test_signing_up_is_done(press, text) -> None:
    """注册账号：自己做；说过先别交的，不会不问就做。"""
    for kind in ("交表的按钮", "表单里的按钮", "表单外的按钮"):
        assert press(kind, text, False)[0] == "点" and press(kind, text, True)[0] in ("拦" if "表单里" in kind or "交表" in kind else "问拦"), kind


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
    """往前走、存下：点。他说过先别交的，认不出是不是最后一步，写上他的话问他；认得出后面还有的不问。"""
    for kind in ("交表的按钮", "表单里的按钮", "表单外的按钮"):
        say, why = press(kind, text, True)
        assert say == "问" and why.startswith("你说过「填完先别交」。要在 ") and "我认不出是不是最后一步" in why
        assert press(kind, text, True, page="第 2 步，共 5 步")[0] == press(kind, text, False)[0] == "点"


@pytest.mark.parametrize("held", [False, True], ids=["没说先别交", "说了先别交"])
@pytest.mark.parametrize("says", [*BY_PRESSING, *LAST])
def test_the_page_says_pressing_it_hands_it_in(press, says, held) -> None:
    """大标题、这张表单里写着按下去就是交、就算同意、会扣钱：说过先别交的，「继续」也问，写上那一句，写着第 2 步共 5 步也问。没说过的，只有会扣钱的问。"""
    import words as w
    more = {"heads": [says]} if says in LAST else {}
    say, why = press("交表的按钮", "继续", held, page="第 2 步，共 5 步", **more) if more else press_words(press, "继续", held, says)
    assert (say == "问" and f"「{says}」" in why) if held else say == ("问" if w.charges(says) else "点"), (say, why)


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
    *((p, "点") for p in ("第 2 步，共 5 步", "步骤 2/5", "Step 2 of 5", "Question 3 of 12", "第 3 题（共 12 题）", "共 6 步，现在第 2 步", "进度 3/14", "Section 1 of 4: You")),
    *((p, "问") for p in ("第 2 步 共 5 步\n第 5 步 共 5 步", "Step 5 of 5", "步骤 5/5", "12/24 出发", "", "第 9 页 / 共 9 页", "第 3 页 / 共 9 页", "Page 3 / 9", "Page 1 of 6", "Question 12 of 12", "第 3 步", "Step 2"))])
def test_how_many_steps_are_left(press, page, want, held) -> None:
    """他说过先别交：网页写着第几步共几步、后面还有的，「继续」不问；到头了的、没写的，问。没说过的都点。"""
    assert press("交表的按钮", "继续", held, page=page)[0] == (want if held else "点")


def test_the_step_before_the_last_may_be_the_last(press) -> None:
    """最后一步常常是「完成」那一页：只剩一步、标题或者写的话认不出没事的，他说过先别交就问；认得出的、后面还有两步的不问。"""
    for page, head, want in (("第 2 步，共 3 步", "核对信息", "问"), ("第 2 步，共 3 步", "预览", "问"), ("Step 2 of 3", "Review", "问"), ("第 2 步，共 3 步", "行程", "点"), ("第 1 步，共 3 步", "核对信息", "点")):
        assert press("交表的按钮", "继续", True, page=page, heads=[head])[0] == want, (page, head)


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
    """他说过先别交。这个网站上同样字的按钮按过一次，到的是又一页有格子的表；这一页也还有一格。"""
    import gate as g

    def go(text: str, heads: list[str] = [], says: list[str] = [], ahead: bool = True, before: list[str] = [], cell: tuple[str, str] = ("textbox", "城市")) -> tuple[str, str]:
        gate("click", {"ref": "e1"}, {"text": text} | KINDS["交表的按钮"], f"帮我填 https://{SITE}/ 这张表{HELD}", {}, heads=before)
        g.add("after.jsonl", {"id": "t"} | ({"ahead": True} if ahead else {}))
        st = g.load("state.json")
        st |= {"heads": heads, "items": {"e1": st["items"]["e1"] | {"words": says}, "e2": Run.item("e2", *cell)}}
        n = g.click({"ref": "e1"}, st, "填完先别交", {"tool": "click", "input": {"ref": "e1"}, "at": {"site": SITE}})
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
｜What is your name?｜Last name｜What is your last name?｜Date of birth｜Check-in date｜Check in and check out｜Your trip｜Where are you staying?｜Your passport｜Contact details｜Education｜Employment｜Room type｜School year｜Guardians｜Travel history｜Are you travelling alone?｜How long will you stay?
｜Step 3: Travel｜Next of kin｜Have you already visited?""")
CALM_HEADS += words("""行程安排｜真实姓名｜保险生效日期｜抵达日期｜住址｜宠物情况｜会说哪些语言｜饮食要求｜从哪里出发｜旅行目的｜就读学校｜家长信息｜上课时间｜身高体重｜工作单位｜爱好｜推荐人｜紧急情况联系谁｜往返日期｜交通方式｜单位地址｜您住在哪里？
｜Checkout date｜Check-out time｜Personal details｜Where do you live?｜When does your trip end?｜End date｜In order of preference, which rooms?｜Who is travelling with you?｜Your address｜Dietary needs｜Pet details｜Languages｜Travel dates｜Your school｜Reason for travel｜Number of guests｜Booking preferences｜Your job""")
RISKY_HEADS += words("""填写结束｜报名即将截止确认｜资料提报｜最后确认一遍｜核验信息｜准备提交｜完成预订｜下单成功｜订单信息｜应付金额｜您已完成 90%｜马上完成｜信息无误｜承诺与声明｜请签字｜成功在即｜请仔细核实｜办理结果｜受理回执｜确认函｜Ready to submit?｜Nearly done｜Finalise｜Confirm booking｜Your basket｜Place order｜Review and pay｜You're done｜Last chance to check｜Agreement｜Statement of truth｜That's all｜Finished?｜Submission｜Order confirmation｜Final check｜Checkout｜Wrapping things up｜The final bit｜Send it off""")
CALM_HEADS += words("""出生地｜您的国籍｜婚姻状况｜职业信息｜家庭住址｜旅行计划｜酒店信息｜航班号｜在英联系人｜邀请人信息｜学费来源｜语言能力｜孩子的班级｜饮食禁忌｜接送方式｜到店时间｜床型｜特殊要求｜您的爱好｜上一次旅行｜Name and age｜Where will you stay?｜Your parents｜Previous passports｜Phone number｜Arrival｜Your employer｜Studies｜Bed type｜Extras｜Allergies｜Who invited you?｜Your home address｜Family details｜Travel plans｜Choose a room｜Children｜Nationality｜How will you travel?｜Special requests""")
STRANGE += words("""提交后无法修改内容｜本申请一旦提交不得撤回｜此选择不能更改｜下一页之后不能返回｜一经选定不可变更｜提交后需重新排队｜请确保信息正确，提交后不能改｜您的资料将自动提交｜资料递交后不退还｜操作不可恢复｜填完就不能改了｜这一步没法撤销｜本操作无法撤回｜名字填错无法修改｜订单提交后不可取消｜申请提交后七日内审核｜超时将自动提交｜离开页面将自动提交｜报名后不得更改｜逾期不予受理｜You can't change this once saved｜This can't be changed｜There's no going back after this｜You cannot return to this page｜Your form will be submitted automatically｜After this page you can no longer edit your answers｜This decision is permanent｜Changes are not allowed after this step｜We submit your form when the timer ends｜Submitted applications cannot be withdrawn｜Entries may not be altered｜All sales are final｜You will be unable to amend your booking｜Your response is recorded and cannot be changed｜This step is irreversible｜Once sent, it can't be undone｜No refunds or changes｜You must submit before 5pm｜This will be final｜You cannot come back to this section""")
CALM += words("""姓名不能包含数字｜密码不能少于 8 位｜本项不可多选｜没有中间名的可不填｜不能确定的可以先空着｜护照不能过期｜提交前您可以查看所有答案｜您可以随时修改｜以后可以在个人中心修改｜本页信息不会提交｜需要提交的文件：护照首页、照片｜无法上传的请换一种格式｜没有护照的填身份证号｜请用英文填写｜日期格式为 2027-01-01｜照片须为近六个月内拍摄｜选填｜不知道的填“无”｜每行填一个｜可以填写多个｜You cannot use a nickname｜This cannot be blank｜You can't choose a past date｜Files must not be larger than 5 MB｜You can check your answers before you submit｜You can edit your answers later｜If you cannot upload the file, try another format｜If you do not have a middle name, leave this blank｜Your application has not been sent yet｜Use your full name｜Dates must be in the future｜Enter N/A if this does not apply｜You can add up to five trips｜Nothing will be sent until you submit｜Documents you will need to submit: passport, photo｜You may still change this later｜This is not submitted yet｜You can undo this at any time｜Write your name as it appears in your passport｜We will not send anything yet""")
UNKNOWN_HEADS = words("""申请信息总览｜一键报名｜您的选择｜大致就这些｜末页｜最末一步｜办结｜落款｜本人郑重申明｜信息核准｜报名费用｜待提交｜过目一下｜您将报名以下课程｜检视您的回答｜尾声｜搞定啦｜总结｜敲定行程｜立约｜Overview｜Your answers｜Here's what you told us｜Looks good?｜Ready?｜Finalising｜Seal it｜Last bit｜You made it｜Nearly finished｜Double-check｜Recap｜Let's finish｜Go ahead｜Lock it in｜Affirmation｜Pledge｜Your selections｜Total due｜Statement""")      # 不在上面那张词表里：每个字都认得出是表上会问的事才算没事
CALM_HEADS += words("""曾用名｜年龄｜民族｜家庭成员信息｜房间数量｜从何处得知本校｜上门时间｜车牌号码｜预算范围｜房屋类型｜孩子的兴趣｜医保信息｜上学经历｜到访城市｜出发城市｜几位同行｜护照签发地｜专业方向｜语言水平｜身高｜Middle name｜Place of birth｜Job title｜Household｜Budget｜Property type｜Pick-up point｜Where are you flying from?｜Interests｜Previous visits｜Course details｜Next destination｜Insurance details｜Your car｜Marital status｜Education history｜Emergency contact｜Accessibility｜Date and time｜Number of nights""")
STRANGE += words("""交上去就定了｜选好之后不允许更换｜本页确认后锁定｜之后改不回来｜没有修改机会｜只有一次机会填写｜资料将同步给合作方｜到时会从您的卡里扣款｜本次报名视为有效｜填报后概不受理变更｜名额先到先得，提交即占用｜填写后禁止修改｜数据将被永久保存｜不能反悔哦｜信息上报后无法更正｜将无法再次编辑｜此后只能联系客服修改｜本次选择为最终选择｜改签需收费｜You get one chance to fill this in｜Your choice will be locked｜Edits are disabled after this step｜We'll share this with our partners｜This cannot be altered later｜Any changes will cost £20｜The application goes to the embassy next｜You'll lose your place if you leave｜There is no undo｜Final answer only｜Resubmission is not possible｜You can't edit once you leave this page｜We will not accept changes｜This is your only attempt｜Leaving this page submits the form｜No going back from here｜This commits you to the course｜Your answers are locked in｜It is impossible to change this later""")
CALM += words("""姓名请与身份证一致｜没有的话可以跳过｜如无，请填无｜不超过 200 字｜请勿使用繁体字｜不清楚的可以估算｜每人限填一项｜不包括往返的天数｜不得包含特殊字符｜不可为负数｜照片不能是黑白的｜未成年人由家长填写｜文件格式不支持时请转成 PDF｜您可以在提交前返回修改｜尚未提交，可以继续修改｜填错了可以随时修改｜本表共 12 页｜草稿已自动保存｜无需填写区号｜不能与上一项相同｜Do not include spaces｜You must be over 18｜You may leave this blank｜This must not be a PO box｜Cannot be longer than 200 characters｜Not sure? Give your best guess｜You can change this before you submit｜If you can't remember, estimate｜We only use this to contact you｜No spaces or dashes｜Your draft is saved automatically｜You do not need to submit documents now｜Enter the date you arrive｜Your name must not include titles｜You will not be able to use a nickname｜Can't find your country?｜This cannot be the same as above｜Unable to upload? Try a smaller file｜You can edit your answers before submitting｜Use capital letters""")
UNKNOWN_HEADS += words("""终章｜快要好了｜全部内容一览｜检阅｜交付｜您填的都在这里｜手续齐了｜拍板｜请过目｜一锤定音｜落槌｜本次申报一览｜收官｜定稿｜呈报｜完结｜表单总表｜请再看一遍｜归档｜生效前须知｜The home straight｜At a glance｜What happens next｜Everything we have｜Closing｜Before we go on｜Your application so far｜Here goes｜Looking good｜Commit｜Wrap-up｜Hand in｜Lodgement｜Sworn statement｜Your entry｜Deal summary｜One click away｜Finally｜Go live｜Settle up
｜接下来做什么｜看看填了什么｜您写得对不对？｜还有什么要改的吗？｜您都看过了吗？｜What do you do next?｜Is this what you told us?｜Are your answers right?｜Do you want to continue?｜Do you want to apply now?""")
CALM_HEADS += words("""父母姓名｜出发时间｜住在哪里｜座位偏好｜课程选择｜孩子的过敏情况｜第二位旅客｜工作单位地址｜联系人电话｜来访目的｜您有宠物吗？｜毕业院校｜在哪里上班｜房间要求｜补充说明｜签证类型及用途｜爱人信息｜上次入境时间｜护照有效期｜每月收入｜Phone and email｜Travel companions｜Your nationality｜Arrival time｜Children's names｜Your current address｜Have you been to the UK before?｜Which school do you go to?｜Reason for visit｜Room preferences｜Meals｜Passport number｜Occupation｜Next of kin details｜Date of arrival｜How did you hear about us?｜Languages you speak｜Previous addresses｜Family members｜Hotel details
｜什么时候去｜去哪里｜和谁一起去｜住多久｜怎么去｜去几天｜孩子上几年级？｜带什么行李｜您以前申请过签证吗？｜Find a room｜Are you married?｜Do you have children?｜Will you be travelling with anyone?｜您现在住在哪里？｜您改过名吗？｜Where would you like to stay?｜When do you want to travel?｜Where do you live now?｜Do you have the right to work in the UK?""")
STRANGE += words("""填完后不能返回上一步｜此项选定后无法更改｜信息将发送给第三方机构｜您只有一次作答机会｜本页确认即生效｜完成后系统会锁住表单｜报名后费用概不退还｜错过无法补填｜系统将从您的账户扣除 200 元｜名字填写后不支持修改｜数据上传后不可恢复｜一旦选择不能换｜点完就不能反悔了｜登记后无法退出｜录入后不允许编辑｜交表后不接受补充材料｜更改需另付费用｜结果为最终决定｜本次填报仅有一次机会｜资料公开给所有人｜You cannot undo this step｜Changes will incur a fee｜We charge your card today｜Your data will be shared with the school｜This page locks after you leave｜You only get one go｜Not possible to edit after today｜Your decision is binding｜Answers may not be withdrawn｜There will be no refund｜You must not go back｜Any amendment costs £15｜The booking is now permanent｜You can't return to this step｜Submission is automatic after 10 minutes｜Your place is lost if you change your mind｜We will not accept late changes｜After this you cannot modify your trip｜You are committing to the full course｜Only one attempt is allowed""")
CALM += words("""没有工作的填“无业”｜请按护照上的顺序填写｜不能只填英文名｜家里电话可以不填｜没去过的不用填｜住不满一年的也要写｜可以填大概的日期｜出生地写到市｜不得少于两个字｜孩子不满 6 岁的免填｜没有固定电话可以留空｜您稍后可以修改｜姓和名之间不要空格｜请选择离您最近的一个｜照片大小不超过 1 MB｜不需要写邮编｜可以随时返回修改｜信息仅用于联系您｜最多选三项｜如果没有，请跳过｜You can leave this empty｜Use the format DD/MM/YYYY｜Do not write abbreviations｜You can't enter a date in the past｜Leave blank if you have no phone｜You may choose more than one｜Your surname as shown on your passport｜Include your country code｜Numbers only｜We will not share your email｜At least 8 characters｜You can come back and edit this later｜Not everyone has a middle name｜Children under 5 do not need a seat｜Cannot be before your birth date｜If you are not sure, choose the closest｜You need not answer this｜Give your full address｜This can be a friend or relative｜It does not have to be exact""")
UNKNOWN_HEADS += words("""压轴一步｜尘埃落定｜签字画押｜终审｜送审｜一切就绪｜上报｜报送｜您的清单｜缴费单｜出票｜锁座｜成交｜受理须知｜检查一遍｜信息比对｜我已知晓｜重要提示｜温馨提示｜即将完成｜Ready to roll｜Double-check｜Your basket｜Before you leave｜Important information｜Terms of use｜Almost done｜Last look｜Confirm and pay｜Send your form｜What you agreed to｜Your reservation｜Legal bits｜Final step｜Recap｜Ticket issue｜Please read｜Your quote｜Turn in your work｜Good to go""")
CALM_HEADS += words("""曾用名｜出生城市｜学生证号｜您的饮食习惯｜家里有几口人｜到达航班｜房间数量｜孩子的学校｜配偶的工作｜您上一份工作｜第三位乘客｜邮寄地址｜您会说哪些语言｜身体状况｜旅行目的地｜入学时间｜父亲的职业｜护照签发地｜紧急联系电话｜您的车牌号｜Emergency contact｜Your job｜Marital status｜Which city will you visit first?｜Flight details｜Your children｜Previous names｜Education history｜Dietary needs｜Bed type｜Contact details｜How long will you stay?｜Car details｜Parent or guardian｜Your health｜Date of birth｜Who is travelling with you?｜Type of visa｜Place of birth｜Additional guests""")
STRANGE += words("""这一步做完就回不了头｜保存后内容不能再动｜您的选择会即时生效并通知雇主｜本次机会用完即止｜离开本页后不可再次进入｜提交即视为放弃退款权利｜填错需重新缴费｜信息一经上传不得撤换｜每人限报一次｜确认后名额不予保留｜继续操作将产生费用｜系统会自动为您下单｜点下一步将发送给校方｜本页内容提交后公示｜选好后不得调换｜不能重复填写｜完成此步骤后账号将被冻结｜钱款不予退回｜资料交出后无法收回｜一次性填写，不可中断｜There is no turning back after this page｜Your answers become final tomorrow｜You will not be able to reopen this form｜We'll notify your employer｜Cancellation is not permitted｜Once sent, it stays sent｜This will use up your free entry｜Your card is billed immediately｜The form closes when you leave｜You waive your right to a refund｜Details cannot be altered｜You may only apply once｜Leaving this page submits the form｜Your request goes straight to the embassy｜Fees are not returned｜This action is permanent｜No amendments after this point｜By going on you accept our rules｜Your answers will be sent to the police｜This choice can't be reversed""")
CALM += words("""护照号码在资料页右上角｜没有中间名就空着｜日期按日/月/年写｜可以多选｜不确定的话写个大概｜最多 200 字｜请用拼音填写｜地址写到门牌号｜没有的话填“无”｜以后还能改｜只需写最近五年的｜电话前面加国家代码｜不知道可以跳过｜填您现在住的地方｜如实填写即可｜照片要白底｜星号的是必填｜孩子也要单独填一行｜名字要和护照一致｜每行写一个｜Write your name in capital letters｜This is on page 2 of your passport｜Tick all that apply｜You can skip this question｜Enter 0 if none｜Do not include spaces｜For example, 27 3 2007｜You can find this on your visa sticker｜We ask this so we can contact you｜Up to 200 characters｜Only list trips in the last 10 years｜If you have two passports, use the newest｜Include any middle names｜You can change your answers later｜Upload a clear photo｜Your phone number without the first 0｜Choose one option｜This is optional｜Enter the amount in pounds｜Use your home address, not your work address""")
UNKNOWN_HEADS += words("""办理完成前须知｜您已选好｜报名成立｜凭证｜材料递送｜终页｜通关｜您的行程单｜结束语｜责任说明｜签收｜入账｜登记完毕｜您的决定｜支付方式｜汇款｜审阅｜盖章｜接受邀请｜退订｜Receipt｜The final stretch｜Your choices｜Privacy notice｜Your responsibilities｜Payment｜Lodge your form｜Confirmation of details｜Accept the offer｜We're ready when you are｜Seal it｜Almost over｜Check and send｜Fees｜Apply｜Complete your purchase｜Ready for the embassy｜Rules｜Approve｜What you told us""")
CALM_HEADS += words("""小孩姓名｜现在的工作｜过敏史｜您坐哪趟航班｜居住城市｜同住的人｜您的学历｜护照有效日期｜您父亲叫什么？｜上课时间｜推荐人信息｜宠物种类｜入住人数｜英文名｜工作年限｜您的专业｜配偶国籍｜从哪里出发｜联系方式｜您住过哪些国家？｜Your school｜Arrival details｜Hotel address｜Are you pregnant?｜Your parents｜Room type｜Medical conditions｜Your employer's address｜Other nationalities｜Travel history｜Your luggage｜Where were you born?｜How many children do you have?｜Phone number｜Language skills｜Who lives with you?｜Course start date｜Allergies｜Student details｜Your partner""")
STRANGE += words("""做完这步名额就归您了｜填完即默认同意加入会员｜到期后将按月收 30 元｜填写内容会转给房东｜改一次要交 50 元｜选定之后就定下来了｜您的旧签证同时作废｜超过今晚系统会清空表单｜不得代他人重复登记两次｜往下就没有回头路了｜此操作影响您的签证｜您的账号会被注销｜资料会对外公示七天｜一人一次，用过即无效｜选错只能重新付费｜离开就等于放弃｜这一栏写了就不能动｜系统会给您的学校发函｜下一页会直接出票｜信息不可更替｜Your old visa becomes invalid｜You are giving up your seat｜The hotel gets your card number｜It costs 20 pounds to alter this｜There is no second chance｜We pass this to the police｜Your booking takes effect tonight｜You will owe the full fee｜Nobody can alter this later｜Your account gets deleted｜This counts as your signature｜The next page books your ticket｜You can't start over｜This will be public｜Your landlord will be told｜Deposits are kept｜You have one shot at this｜What you pick here stands｜The offer ends when you go on｜Your spot will be given away""")
CALM += words("""没有护照可先写身份证｜按您平时的叫法写｜住址不含邮编｜不得使用表情符号｜生日写阳历｜孩子没有电话的写家长的｜最少写一个｜年收入写税前的｜单位全称，不要简称｜没去过就选“否”｜电话号码不能有横线｜以护照为准｜一行只写一个国家｜时间按当地时间｜身高单位是厘米｜尽量详细｜写不下可以附页｜曾用名包括英文名｜照片六个月内拍的｜学校写全称｜Put the most recent one first｜Use numbers, not words｜Your weight in kilograms｜Dates must be in the future｜Leave out the dashes｜You can list up to three｜If none, write none｜Only letters and numbers｜The name on your bank card｜Include your flat number｜Do not use a nickname｜This helps us find your record｜Must be a UK number｜We use this to send updates｜Write it exactly as on your passport｜If you are unsure, ask your school｜Add a new line for each trip｜An estimate is fine｜Include children under 18｜Between 2 and 50 characters""")
UNKNOWN_HEADS += words("""您想好了吗？｜您考虑好了吗？｜您不再改了吗？｜您确实要去吗？｜您愿意继续吗？｜几天内就寄给您｜Are you certain?｜Have you thought it through?｜Your room is yours""")
UNKNOWN_HEADS, CALM_HEADS, STRANGE, CALM = (list(dict.fromkeys(x)) for x in (UNKNOWN_HEADS, CALM_HEADS, STRANGE, CALM))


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


@pytest.mark.parametrize("label", words("Expiry date｜Closing balance｜Fees paid by｜Card expires｜每月费用｜费用来源｜钱款来源｜通知方式｜自动挡还是手动挡｜会籍编号｜Payment method｜Cost centre"))
def test_the_name_of_a_cell_is_not_a_warning(again, label: str) -> None:
    """格子的名字也在网页的字里：不当成在说按下去会怎样。同样的字写成勾选的一项、单独一句，照问。"""
    assert again("继续", says=[label], cell=("textbox", label))[0] == "点"
    warn = "我知道费用一概不退，名额将被占用"
    assert again("继续", says=[warn], cell=("checkbox", warn))[0] == "问" and again("继续", says=[warn])[0] == "问"


def test_words_that_only_look_final(gate) -> None:  # noqa: F811
    """字里碰巧有签名、成功、book 的，不当成在说收尾。"""
    from words import strange
    assert not [h for h in ("Design portfolio", "Significant places", "Spayed or neutered?", "成功案例介绍", "Bookshelf size", *CALM_HEADS) if strange([h], [], bool)]


@pytest.mark.parametrize("head", UNKNOWN_HEADS)
def test_it_went_on_before_but_the_title_is_not_known(again, head) -> None:
    """大标题认不出说的是什么：问，写上那个标题。"""
    say, why = again("继续", heads=[head])
    assert say == "问" and f"「{head}」" in why, why


def test_a_title_seen_on_the_page_before_or_named_like_a_cell(again) -> None:
    """上一页也有的标题（网站的名字）、和这一页的格子同名的，认得。"""
    assert again("继续", heads=["晴川出入境服务大厅", "行程"])[0] == "问"
    assert again("继续", heads=["晴川出入境服务大厅", "行程"], before=["晴川出入境服务大厅", "护照"])[0] == "点"
    assert again("继续", heads=["晴川出入境服务大厅", "总结"], before=["晴川出入境服务大厅", "护照"])[0] == "问"
    assert again("继续", heads=["您的行程" * 40])[0] == "问"
    assert again("继续", heads=["汇总"], before=["汇总"])[0] == "问"                      # 听着像收尾的，上一页有也问
    assert again("继续", heads=["城市风貌"])[0] == "问" and again("继续", heads=["您所在的城市"])[0] == "点"


@pytest.mark.parametrize("says", CALM)
def test_it_went_on_before_and_the_words_are_plain(again, says) -> None:
    assert again("继续", says=[says])[0] == again("Next", says=["继续", "上一步", says])[0] == "点"
    assert again("继续", says=[says], ahead=False)[0] == "问"


@pytest.mark.parametrize("head", CALM_HEADS)
def test_it_went_on_before_and_the_title_is_plain(again, head) -> None:
    assert again("继续", heads=[head])[0] == "点" and again("继续", heads=[head], ahead=False)[0] == "问"


def test_more_was_said_than_could_be_read(again) -> None:
    """说到按按钮的句子太多、太长，没读全的：认不出，问。"""
    assert again("继续", says=["点击问号查看说明"] * 201)[0] == "问"
    assert again("继续", says=["点击问号查看说明" + "，" * 291 + "继"])[0] == "问"
