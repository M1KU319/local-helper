"""网页预先勾好的一项去掉要不要问；声明下面写名字的一格也是签名。"""

from __future__ import annotations

import pytest
from test_errand import SITE, form_item, gate, inbox  # noqa: F401  不起进程、直接叫关卡

HIS = {"f1": "叫陈桂芳", "f2": "1995-03-12 出生"}

# 预先勾好的：接收推广、订阅、把资料给别人。去掉不用问
PROMO = """
接收推广邮件
同意接收促销短信
订阅我们的电子报
订阅每周优惠
接收营销信息
接收优惠资讯
愿意收到新品消息
接收最新活动资讯
通过短信发送优惠活动
接收广告推送
给我发送特惠信息
同意将我的信息提供给合作伙伴
允许与第三方共享我的资料
将我的数据分享给关联公司
同意合作方向我推荐产品
允许把资料提供给广告商
加入会员俱乐部，享受专属优惠推送
关注公众号接收促销
同意接收生日优惠
推送个性化广告
订阅旅行灵感周刊
接收合作商家的优惠券
Send me marketing emails
Sign up for our newsletter
Subscribe to our newsletter
Keep me updated with special offers
I'd like to receive promotional emails
Email me about deals and discounts
Receive news and offers by SMS
Share my details with our partners
Allow third parties to contact me with offers
Yes, send me exclusive offers
I agree to receive marketing communications
Join our mailing list
Share my data with carefully selected third parties
Tell me about new products and promotions
Get weekly travel deals
Send me surveys and marketing
Receive personalised ads
Let our partners send me offers
Pass my details to affiliated companies
Email me tips, news and special offers
"""

# 预先勾好的，去掉了他会吃亏，或者去掉反而是同意：没说过的要问
KEEP = """
到期前提醒我
订阅到期前提醒我
保留我的预订
我需要轮椅
有随行儿童
不要把我的信息给第三方
请勿与合作伙伴共享我的资料
不接收推广邮件
退订推广邮件
取消订阅优惠资讯
拒收广告短信
屏蔽个性化广告
含早餐
购买旅行保险
接收订单状态短信
航班变动时短信通知我
出签后邮件通知我
发送预订确认邮件
账单地址与收货地址相同
记住我的选择
需要发票
需要接机
我有签证
我是首次申请
我同意服务条款
已阅读隐私政策
有过敏史
自动续费
预约成功后短信通知
使用第三方支付
优惠价需提前付款
把病历提供给医生
提交后发送副本给我
匿名显示我的名字
Remind me before my booking expires
Keep my reservation
Do not share my details with third parties
Do not send me marketing emails
Unsubscribe me from all offers
Opt out of marketing
Stop sending me promotions
I need a wheelchair
Include breakfast
Billing address same as delivery address
Email me my booking confirmation
Text me when my order ships
Send me security alerts
I have read the terms
Travelling with children
Notify me about flight changes
Email me a copy of this form
Share my results with my doctor
Third-party insurance included
"""


def lines(s: str) -> list[str]:
    return s.strip().split("\n")


def untick(gate, label: str, said: str = "帮我填好这张表", was: str = "勾上", basis: str = "guess", source: str = "没说要", **more) -> tuple[str, str]:  # noqa: F811
    return gate("fill", {"ref": "e1", "value": "不勾", "basis": basis, "source": source}, form_item("checkbox", label, "") | {"value": was} | more, f"打开 {SITE}。{said}", HIS)[:2]


@pytest.mark.parametrize("label", lines(PROMO))
def test_a_ticked_promotion_is_taken_off(gate, label: str) -> None:  # noqa: F811
    assert untick(gate, label)[0] == "allow", untick(gate, label)


@pytest.mark.parametrize("label", lines(KEEP))
def test_anything_else_ticked_is_asked_about(gate, label: str) -> None:  # noqa: F811
    say, why = untick(gate, label)
    assert say == "ask" and label in why, why


@pytest.mark.parametrize("label,said,source", [("含早餐", "订房，不要早餐", "不要早餐"), ("需要接机", "不需要接机", "不需要接机"), ("自动续费", "别勾自动续费", "别勾自动续费"), ("Include breakfast", "Book a room, no breakfast", "no breakfast"),
                                              ("购买旅行保险", "不买保险", "不买保险")])
def test_he_said_he_does_not_want_it(gate, label: str, said: str, source: str) -> None:  # noqa: F811
    """他说了不要这一项的：去掉不问。引了一句不相干的，一样要问。"""
    assert untick(gate, label, said, basis="said", source=source)[0] == "allow", untick(gate, label, said, basis="said", source=source)
    assert untick(gate, label, "帮我填表，名字写陈桂芳", basis="said", source="名字写陈桂芳")[0] == "ask"


def test_one_that_was_never_ticked(gate) -> None:  # noqa: F811
    """本来就没勾的，写不勾什么都没改。"""
    for label in ("到期前提醒我", "我需要轮椅", "Keep my reservation"):
        assert untick(gate, label, was="")[0] == "allow"


SIGNED = [("姓名", "本人声明"), ("姓名", "电子签"), ("姓名", "本人确认"), ("申请人姓名", "声明与签署"), ("姓名（正楷）", "承诺书"), ("姓名", "授权委托"), ("Type your name", "Declaration"), ("Full name", "Signed by"), ("Name", "Applicant declaration"), ("Your full name", "Certification"),
          ("Name", "I certify that"), ("Printed name", ""), ("Type your full name", ""), ("Name of signatory", ""), ("输入您的姓名以确认", ""), ("电子签名", ""), ("Signature", "")]
UNSIGNED = [("姓名", ""), ("姓名", "申请人信息"), ("姓名", "签证申请人"), ("姓名", "签证信息"), ("Full name", "Personal details"), ("Name", "Visa applicant"), ("Name", "Passenger 1"), ("姓名", "旅客 1"), ("姓名", "联系人"), ("Full name", "Your design")]


@pytest.mark.parametrize("label,group,want", [(*x, "ask") for x in SIGNED] + [(*x, "allow") for x in UNSIGNED])
def test_a_name_under_a_declaration_is_a_signature(gate, label: str, group: str, want: str) -> None:  # noqa: F811
    for value, basis, source in (("陈桂芳", "about_me", "f1"), ("陈桂芳", "said", "名字写陈桂芳")):
        say, why = gate("fill", {"ref": "e1", "value": value, "basis": basis, "source": source}, form_item("textbox", label, value, group), f"打开 {SITE} 填表，名字写陈桂芳", HIS)[:2]
        assert say == want and ("签名" in why) == (want == "ask"), why
