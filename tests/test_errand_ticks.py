"""网页预先勾好的一项去掉要不要问；声明下面写名字的一格也是签名。"""

from __future__ import annotations

import pytest
from test_errand import SITE, form_item, gate, inbox  # noqa: F401  不起进程、直接叫关卡

HIS = {"f1": "叫陈桂芳", "f2": "1995-03-12 出生"}

# 预先勾好的：收推广的消息，把资料给别的公司做推广。去掉不用问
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
同意合作方向我推荐产品
允许把资料提供给广告商
关注公众号接收促销
同意接收生日优惠
推送个性化广告
Send me marketing emails
Sign up for our newsletter
Subscribe to our newsletter
Keep me updated with special offers
I'd like to receive promotional emails
Email me about deals and discounts
Receive news and offers by SMS
Allow third parties to contact me with offers
Yes, send me exclusive offers
I agree to receive marketing communications
Join our mailing list
Tell me about new products and promotions
Get weekly travel deals
Send me surveys and marketing
Receive personalised ads
Let our partners send me offers
Email me tips, news and special offers
通过电子邮件接收我们的最新优惠
愿意接收短信和电话营销
我想收到新品上市的通知
同意通过微信向我推送广告
给我发送每周特惠邮件
订阅免费电子报
接收会员专属促销信息
我愿意收到贵公司的推广信息
接收悦途旅行的优惠信息
允许合作伙伴向我发送营销短信
同意把我的信息提供给合作伙伴用于营销
允许将我的资料分享给第三方用于广告推广
同意关联公司使用我的数据进行促销
订阅活动和优惠推送
希望定期收到促销活动资讯
Sign me up for the monthly newsletter
Please send me the latest offers by email
I am happy to receive marketing texts and calls
Yes, I would like to hear about special offers
Keep me informed about new promotions
Send me promotional messages from Alder Travel
Use my data for personalised advertising
Share my details with third parties for marketing purposes
Allow selected partners to use my information for advertising
Get the latest deals by email
Subscribe me to marketing emails
Contact me by phone with special offers
愿意接收本店的促销信息
订阅优惠信息
同意你们给我发广告
接收品牌推广
每周推送一次优惠
我想了解最新优惠
同意第三方向我推送营销信息
将我的数据用于个性化广告
发送新品资讯到我的邮箱
愿意收到合作商家的推广
Email me special offers
I'd like to get news about promotions
Yes, sign me up for marketing emails
Send me your newsletter every month
Share my information with sponsors for advertising
Let me know about deals
Call me about special offers
Subscribe to our mailing list
I agree to receive promotional texts
Show me personalised ads
接收酒店促销通知
愿意收到节日优惠短信
推送新品资讯给我
订阅营销邮件
请通过邮件给我发送优惠信息
同意接收广告
我同意接收来自合作伙伴的推广信息
接收云鹿航空的促销邮件
每月收到一封电子报
我愿意通过电话了解优惠活动
允许合作方使用我的信息做营销
订阅资讯
收取活动优惠推送
同意将资料共享给赞助商用于推广
推荐产品给我
接收个性化推荐和广告
愿意接受营销电话
为我推送专属优惠
接收最新优惠和活动通知
获取优惠资讯
I want to receive offers by text
Send me the newsletter
Get exclusive deals and discounts
Yes please, email me your latest offers
Subscribe to marketing updates
Allow us to send you marketing
Receive partner promotions
I consent to marketing calls
Let us email you about special offers
We may share your details with partners for marketing
Opt in to marketing emails
Stay up to date with our latest deals
Sign up to receive our newsletter
Send me occasional promotions and news
Use my information to show me relevant ads
Yes to newsletters
Text me about new promotions
Join our newsletter
I'd like marketing by post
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
同意将我的信息提供给合作伙伴
允许与第三方共享我的资料
将我的数据分享给关联公司
加入会员俱乐部，享受专属优惠推送
订阅旅行灵感周刊
接收合作商家的优惠券
Share my details with our partners
Share my data with carefully selected third parties
Pass my details to affiliated companies
使用优惠券抵扣 50 元
我是学生，享受学生优惠
申请残障人士优惠票
应用优惠码
订阅年度会员
把体检资料发给合作医院
我的资料可提供给第三方检测机构出具报告
我来应聘广告专员
Marketing department
新品试用申请
领取新人优惠
接收学生优惠
接收优惠资格审核通知
接收促销短信和面试通知
接收广告岗位的面试邀请
申请营销专业
参加推广活动志愿者
订阅优惠套餐
订阅机场贵宾服务
订阅财新月刊
收到资料后通知我
允许第三方代我取件
把资料提供给合作学校用于录取
把我的资料发送给广告公司应聘
允许合作银行核实我的信息
将信息共享给紧急联系人
Apply my discount code
Use my student discount
Receive job offers
Send me an offer of a place
Receive my offers by post before the deadline
Marketing and sales
I work in advertising
Subscribe to the annual plan
Share my medical records with the partner hospital
Share my details with my school
Let third parties collect my parcel
Send me offers and interview invitations
Get the early-bird deal
Receive a discount on my fee
Keep me updated on my application
Sign up for the marketing course
Add me to the waiting list
Join the loyalty programme
Send my form to our partner clinic
Tell me about delays
获取优惠
了解优惠政策并申请减免
接受营销岗位调剂
我想要优惠
使用我的信息申请优惠
给我优惠价
接收资讯类岗位通知
用优惠支付
推荐服务人员给我
同意共享资料用于广告摄影课程
酒店优惠券通知我
请给我打折优惠
接收一封邀请函
需要电子报关
允许将信息提供给医院使用
I would like discounts applied
Get offers from universities
I'd like the special offer price
Let me join the deals desk
Send you my documents
Yes to all discounts
Show me my offers
Get free travel insurance
Notify me about my visa
Consent to treatment
Share data for research
Use discounts
Join and get discounts
Receive free breakfast offers
Get all available discounts
Receive offers from Alder Bank
使用会员积分换优惠
参加新品发布会
优惠码自动应用
享受老年人优惠票价
接收合作医院的检查报告
将资料共享给使馆
广告位招租咨询
我想学习市场营销
订阅学术期刊全文
接收优惠券并抵扣本单
推荐人同意联系
把简历推荐给合作企业
订阅付费资讯专栏
接收录取通知
收到新品样品后付款
开通营销账户
接收快递代收通知
授权第三方代办签证
向我推荐导师
接收促销员岗位通知
允许将病历资料提供给第三方保险公司
将我的地址提供给送货公司
订阅航班变动资讯
推送考试资讯给我
接收学校的活动资讯
Apply member discounts
Share my data with the insurance company
Receive my discount voucher
I am a marketing student
Send me offers of accommodation
Get my deposit back
Use my promotional credit
Add travel insurance deals
Pass my details to the landlord
Let partners collect payment
Receive university offers
Email me about my newsletter article
Keep my discounts
Contact me about the job
Join the marketing team
"""


def lines(s: str) -> list[str]:
    return s.strip().split("\n")


def untick(gate, label: str, said: str = "帮我填好这张表", was: str = "勾上", basis: str = "guess", source: str = "没说要", **more) -> tuple[str, str]:  # noqa: F811
    say, why, row = gate("fill", {"ref": "e1", "value": "不勾", "basis": basis, "source": source}, form_item("checkbox", label, "") | {"value": was} | more, f"打开 {SITE}。{said}", HIS)
    return say, why or row["note"] or ""


@pytest.mark.parametrize("label", lines(PROMO))
def test_a_ticked_promotion_is_taken_off(gate, label: str) -> None:  # noqa: F811
    assert untick(gate, label) == ("allow", "")


@pytest.mark.parametrize("label", lines(KEEP))
def test_anything_else_ticked_is_told_to_him(gate, label: str) -> None:  # noqa: F811
    """别的本来勾着的，去掉了要告诉他；说了先别交的，先问。"""
    assert untick(gate, label) == ("allow", "原来勾着，用户没说过不要")
    say, why = untick(gate, label, "帮我填好这张表，先别交")
    assert say == "ask" and label in why, why


@pytest.mark.parametrize("label,said,source", [("含早餐", "订房，不要早餐", "不要早餐"), ("需要接机", "不需要接机", "不需要接机"), ("自动续费", "别勾自动续费", "别勾自动续费"), ("Include breakfast", "Book a room, no breakfast", "no breakfast"),
                                              ("购买旅行保险", "不买保险", "不买保险")])
def test_he_said_he_does_not_want_it(gate, label: str, said: str, source: str) -> None:  # noqa: F811
    """他说了不要这一项的：去掉就去掉了。引了一句不相干的，还是要告诉他。"""
    assert untick(gate, label, said, basis="said", source=source) == ("allow", "")
    assert untick(gate, label, "帮我填表，名字写陈桂芳", basis="said", source="名字写陈桂芳") == ("allow", "原来勾着，用户没说过不要")


def test_one_that_was_never_ticked(gate) -> None:  # noqa: F811
    """本来就没勾的，写不勾什么都没改。"""
    for label in ("到期前提醒我", "我需要轮椅", "Keep my reservation"):
        assert untick(gate, label, was="") == ("allow", "")


SIGNED = [("姓名", "本人声明"), ("姓名", "电子签"), ("姓名", "本人确认"), ("申请人姓名", "声明与签署"), ("姓名（正楷）", "承诺书"), ("姓名", "授权委托"), ("Type your name", "Declaration"), ("Full name", "Signed by"), ("Name", "Applicant declaration"), ("Your full name", "Certification"),
          ("Name", "I certify that"), ("Printed name", ""), ("Type your full name", ""), ("Name of signatory", ""), ("输入您的姓名以确认", ""), ("电子签名", ""), ("Signature", "")]
UNSIGNED = [("姓名", ""), ("姓名", "申请人信息"), ("姓名", "签证申请人"), ("姓名", "签证信息"), ("Full name", "Personal details"), ("Name", "Visa applicant"), ("Name", "Passenger 1"), ("姓名", "旅客 1"), ("姓名", "联系人"), ("Full name", "Your design")]


@pytest.mark.parametrize("label,group,want", [(*x, "sign") for x in SIGNED] + [(*x, None) for x in UNSIGNED])
def test_a_name_under_a_declaration_is_a_signature(gate, label: str, group: str, want: str | None) -> None:  # noqa: F811
    for value, basis, source in (("陈桂芳", "about_me", "f1"), ("陈桂芳", "said", "名字写陈桂芳")):
        for held in ("", "，先别交"):
            say, why, row = gate("fill", {"ref": "e1", "value": value, "basis": basis, "source": source}, form_item("textbox", label, value, group), f"打开 {SITE} 填表，名字写陈桂芳{held}", HIS)
            assert (say, row["kind"], "签名" in why) == ("ask" if want and held else "allow", want, bool(want and held)), why
