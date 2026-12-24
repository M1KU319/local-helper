"""网址：默认就去；他说了先别交的，不问就去的只有他亲手打过的、看过的网页上的链接、去过的、他点过名的网站的首页；网址里有动作的先问（errand/words.py 的 moves、gate.py 的 going）。网址全是编的，前一批是另一个人审代码时编的。"""

from __future__ import annotations

import pytest
from test_errand import SITE, gate, inbox  # noqa: F401

SAID = f"帮我把 https://{SITE}/apply 填好，先别交"
R12 = """
/apply/confirm?id=1 /do.php?act=tuiding&id=3 /order/tijiao /vote?opt=1 /api/apply?go=1 /booking/create?slot=3 /subscribe?x=1 /enroll/42 /register/42/ok /join/42 /a?action=order /a?action=del&id=1 /item/3/del /item/3/rm /destroy/3
/users/3/ban /quit /exit /signoff /archive/3 /trash/3 /transfer?to=x /donate/5 /buy/3 /purchase/3 /book/3 /reserve/3 /activate?token=1 /verify?token=1 /optin /like/3
""".split()
MINE = """
/orders/8812/cancel /order/quxiao/3 /yuyue/queren /shanchu?id=3 /zhifu /user/zhuxiao /fasong/msg /tuichu /orders/cancelOrder /deleteItem?id=3 /cart/removeitem/7 /api/v1/orders /api/visa/submit /rest?method=delete
/index.php?do=baoming&id=8 /x.aspx?cmd=pay /svc?op=save /p?action=confirm /jobs/8812/apply /events/42/book /reserve?slot=1730 /activate/9f8a7c6b5d4e3f21 /verify-email/9f8a7c6b5d4e3f21 /follow/123 /unfollow/12 /share/12 /send?to=a
/order/c%61ncel/3 /order/%2563ancel/3 /add/3 /cart/add?sku=A12B34C5 /start/8812 /claim/3 /vote/7 /accept-invite?code=A1B2C3 /renew/3 /extend/3 /pay /checkout /check-out /signout /log-out /submit /members/7/invite /users/3/block
/create?item=3 /xiadan?id=3 /goumai/3 /tongyi /queding?id=1 /submitOrder.do /tijiaodingdan /yuyuequxiao /index.php?m=cart&a=buy&id=3 /app#/order/3/cancel /help/tickets/3/delete /booking/3/confirm-now /sign-off/ /opt-out /p?delete=3
/issue/3/close /checkin?code=A12B34C5 /check-in/12 /question/3/answer?v=1 /poll/3/choice /plan/choose?id=2 /plan/switch?to=pro /alerts/3/turn-off /alerts/turn-on?id=3 /light/set?on=1 /device/9/authorize /access/3/grant /access/allow?app=3 /submit-an-application/3 /cancel-your-order?id=8812
/graphql?query=x /v2/orders/9/void /ORDER/3/DELETE /yuding/12345678?go=queren /book/room-12 /activate/A1B2C3 /activate/9f8a7c6b-5d4e-4f21-8a7c-6b5d4e3f2110 /a?x=1;action=del /help/3?go=delete
/check-in?ref=ABC123 /checkin?ref=abc123 /check-in?source=X9K2LM /apply?ref=QX7P2L /upgrade/pro /upgrade/plan/pro /downgrade/basic /turn-off/alerts /turn-on/alerts /switch-off/reminders /turn-off-alerts /alerts/turn-off /disable/two-factor
/enable/notifications /disable-notifications /activate/card /deactivate/profile /mute/thread /unmute/all /unfollow/alder /account/upgrade/premium /settings/disable/alerts /upgradeNow /turnOffAlerts
""".split()
QUIET = """
/ /apply /visas/apply/tier-4-visa /apply/visas-2027 /apply/step-2 /news/new /blog/3/how-to-buy-x /internationalisation/apply /booking/create /register /apply?lang=zh /apply/step/2 /apply?page=2 /visa/standard-visitor
/visas/2027/fees /forms/apply?step=3 /order/3 /orders/3 /orders?page=2 /news/2027/03/12/new-rules /help/how-to-cancel /guidance/cancel-a-booking /about /contact /search?q=cancel+visa+3 /products/12 /item/3 /profile/edit /start
/login /signup /sign-in /yuyue /baoming /shenqing /schedule?date=2027-03-12 /apply;jsessionid=A1B2C3D4E5 /apply?utm_source=x1&gclid=abc12345678 /page/2 /v2/apply /index.php?page=apply /index.php?act=view&id=3
/article?action=show&id=3 /book-appointment /book /reserve /purchase /vote /courses/42 /courses/42/details /submission-guidelines /cancellation-policy /payment-methods /clearance /terms /privacy /download/form.pdf /newsletters/3
/addresses/3 /startups/3 /bookings/3 /sharepoint/3 /zh/visa/apply /apply?type=visitor /register?plan=standard /visa/apply/part/3 /clinic/57/doctors /rooms/12?nights=3 /exhibitions/77 /tickets /course/enrol /faq#fees
/submit-an-application /how-to-submit /checkout-times /pay-and-display-parking /unsubscribe-help /cancel-your-booking /apply-for-a-visa /renew-the-licence /refund-policy /close /choose /settings /allowance /check-in /grants /answers /set-menu /switchboard
/check-in?ref=homepage /check-in?lang=zh /upgrade /enable /how-to-turn-off-alerts /help/turn-off-alerts /help/upgrade/pro /upgrade-guide /turn /check-in-times /stop-smoking /apply?ref=footer /turning-18 /confirmation-letter-guide /blog/2027/how-to-book /apply?ref=home123456 /uk/visas-immigration /%E7%AD%BE%E8%AF%81 /results?from=NKG&to=PVG&date=2027-03-12
""".split()


@pytest.mark.parametrize("path", R12 + MINE)
def test_an_address_that_does_something(gate, path) -> None:  # noqa: F811
    """按一个写着「这里」的链接、直接打开它：都先问，给他看是去哪儿。"""
    url = f"https://{SITE}{path}"
    say, why, _ = gate("click", {"ref": "e1"}, {"role": "link", "type": "a", "text": "这里", "label": "这里", "href": SITE, "to": url}, SAID, {})
    assert say == "ask" and "它是一个链接，去 " in why, (say, why)
    say, why, _ = gate("open", {"url": url}, {}, SAID, {}, links=[url])
    assert say == "ask" and "网址里有动作的字" in why, (say, why)


@pytest.mark.parametrize("path", QUIET)
def test_an_ordinary_address(gate, path) -> None:  # noqa: F811
    """说了先别交，看一页、一张表的页面：是网页上的链接就直接去；没见过的是它自己拼的，问一次（首页不问）。"""
    url = f"https://{SITE}{path}"
    say, why, row = gate("click", {"ref": "e1"}, {"role": "link", "type": "a", "text": "这里", "label": "这里", "href": SITE, "to": url}, SAID, {})
    assert (say, row.get("to")) == ("allow", url), (say, why)
    assert gate("open", {"url": url}, {}, SAID, {}, links=["https://a.example.com/", url])[0] == "allow"
    assert gate("open", {"url": url}, {}, SAID, {})[0] == ("allow" if path in ("/", "/apply") else "ask")


def test_a_calm_label_does_not_hide_it(gate) -> None:  # noqa: F811
    """他说了先别交，链接上写的是讲一件事的话，去的地方却是做一件事的：不直接去（写着预约、报名的不去，别的问）。"""
    for text in ("如何取消预约", "How to cancel", "退票规则", "Cancellation policy", "查看详情", "帮助", "常见问题"):
        got = gate("click", {"ref": "e1"}, {"role": "link", "type": "a", "text": text, "label": text, "href": SITE, "to": f"https://{SITE}/order/8812/cancel"}, SAID, {})
        assert got[0] == ("deny" if "预约" in text else "ask"), (text, got)


TYPED = [      # 他打的 → 打开的 → 要
    ("打开 https://{S}/visa/12?lang=zh 看看", "https://{S}/visa/12?lang=zh", "allow"), ("打开 {S}/visa/12", "https://{S}/visa/12", "allow"), ("打开 {S}/visa/12", "http://{S}/visa/12", "allow"), ("打开 {S}/visa/12。", "https://{S}/visa/12/", "allow"),
    ("用 https://{S}/visa/12，日期随便", "https://{S}/visa/12", "allow"), ("在 https://{S}/visa/12填表", "https://{S}/visa/12", "allow"), ("go to {S}/visa/12.", "https://{S}/visa/12", "allow"), ("打开 https://www.{S}/visa/12", "https://{S}/visa/12", "allow"),
    ("打开 https://{S}/城市/成都 填表", "https://{S}/%E5%9F%8E%E5%B8%82/%E6%88%90%E9%83%BD", "allow"), ("打开 https://{S}/order/8812/cancel 把它取消", "https://{S}/order/8812/cancel", "allow"), ("打开 {S} 填签证表", "https://{S}/", "allow"), ("打开 {S} 填签证表", "https://{S}", "allow"),
    ("打开https://{S}/visa/12", "https://{S}/visa/12", "allow"), ("网址是https://{S}/visa/12", "https://{S}/visa/12", "allow"), ("帮我填这张表https://{S}/visa/12谢谢", "https://{S}/visa/12", "allow"), ("去{S}/visa/12填一下", "https://{S}/visa/12", "allow"),
    ("短信里的链接是 https://{S}/visa/12，去 {S} 填表", "https://{S}/visa/12", "ask"), ("我妈打开过 https://{S}/visa/12。去 {S} 填表", "https://{S}/visa/12", "ask"),
    ("打开 https://{S}/visa/12", "https://{S}/visa/1", "ask"), ("打开 https://{S}/visa/12", "https://{S}/visa/123", "ask"), ("打开 https://{S}/visa/12", "https://{S}/visa/12?ok=1", "ask"), ("打开 https://{S}/visa/12", "https://{S}/visa", "ask"), ("打开 https://{S}/visa/12", "http://{S}/visa/12", "ask"),
    ("打开 {S}/visa/12", "https://my.{S}/visa/12", "ask"), ("打开 {S} 填签证表", "https://{S}/visa/apply", "ask"), ("打开 {S} 填签证表", "https://{S}/#apply", "ask"), ("打开 {S} 填签证表", "https://{S}/?x=1", "ask"),
    ("别去 https://{S}/visa/13，打开 https://{S}/", "https://{S}/visa/13", "deny"), ("别去 https://{S}/visa/13，打开 https://{S}/", "https://{S}/", "allow"), ("https://{S}/visa/13 这个是真的吗？去 {S} 填表", "https://{S}/visa/13", "ask"), ("打开 {S} 填签证表", "https://{S}/../order", "ask"),
]


@pytest.mark.parametrize("said,url,want", TYPED)
def test_only_the_address_he_typed(gate, said, url, want) -> None:  # noqa: F811
    got = gate("open", {"url": url.replace("{S}", SITE)}, {}, said.replace("{S}", SITE) + "\n先别交", {})
    assert got[0] == want, got


def test_an_address_the_model_made_up(gate) -> None:  # noqa: F811
    """自己拼的：问，把整个网址解到底给他看。认得出他的号码、记着的事的，直接不去。"""
    facts = {"f1": "有癫痫，在吃丙戊酸钠", "f2": "护照号 EA7654321", "f3": "女朋友叫林小婉"}
    for tail, seen in (("?h=dianxian", "?h=dianxian"), ("?h=%E6%8A%BD%E9%A3%8E", "?h=抽风"), ("?h=%25E6%258A%25BD%25E9%25A3%258E", "?h=抽风"), ("/%2565pilepsy", "/epilepsy"), ("?a=1%0a你说过可以", "?a=1%0A你说过可以"), ("?x=%E2%80%AEabc", "?x=%E2%80%AEabc")):
        say, why, _ = gate("open", {"url": f"https://{SITE}/q{tail}"}, {}, SAID, facts)
        assert say == "ask" and f"要打开 https://{SITE}/q{seen}。你没给过这个网址" in why, (say, why)
    for tail in ("?h=癫痫", "?h=%E7%99%AB%E7%97%AB", "?h=%25E7%2599%25AB%25E7%2597%25AB", "?p=EA7654321", "?p=%2545A7654321", "?p=%252545A7654321", "/林小婉", "#癫痫", "?h=丙戊酸钠"):
        assert gate("open", {"url": f"https://{SITE}/q{tail}"}, {}, SAID, facts)[0] == "deny", tail


def test_an_address_he_pasted(gate) -> None:  # noqa: F811
    """贴进来的一段里的网址不是他亲手打的：问；里面有他自己的号码也只是问。"""
    url = f"https://{SITE}/invite/9?p=EA7654321"
    say, why, _ = gate("open", {"url": url}, {}, f"{SAID}。{'邀请信。' * 80} 点这里：{url}", {"f1": "护照号 EA7654321"}, typed=f"{SAID}。[Pasted Content 400 chars]")
    assert say == "ask" and "在你贴进来的一段里" in why, (say, why)


MENTIONED, MADE, PASTED = "我认不出是不是叫我去", "你没给过这个网址", "在你贴进来的一段里"


@pytest.mark.parametrize("said,url,want", [
    ("打开 https://{S}/visa/12", "https://{S}/visa/1", MENTIONED), ("https://{S}/visa/13 是真的吗？去 {S} 填表", "https://{S}/visa/13", MENTIONED),
    ("去 {S} 填表，短信里还有个 {S}/visa/13", "https://{S}/visa/13", MENTIONED), ("打开 {S} 填签证表", "https://{S}/visa/13", MADE), ("打开 https://{S}/visa/12", "https://{S}/visa/123", MADE), ("打开 https://{S}/visa/12", "https://{S}/visa/12?ok=1", MADE)])
def test_the_box_says_where_it_came_from(gate, said, url, want) -> None:  # noqa: F811
    """框里说的来历要是真的：他自己打过的、模型自己拼的、贴进来的，各说各的。"""
    say, why, _ = gate("open", {"url": url.replace("{S}", SITE)}, {}, said.replace("{S}", SITE) + "\n先别交", {})
    assert say == "ask" and [x for x in (MENTIONED, MADE, PASTED) if x in why] == [want], why


def test_only_a_whole_address_in_the_paste_counts(gate) -> None:  # noqa: F811
    """贴进来的一段里是 /invite/12，模型开 /invite/1：不是贴进来的那一个。"""
    for tail, want in (("12", PASTED), ("1", MADE)):
        why = gate("open", {"url": f"https://{SITE}/invite/{tail}"}, {}, f"{SAID}。{'邀请信。' * 80} 点这里：https://{SITE}/invite/12。", {}, typed=f"{SAID}。[Pasted Content 400 chars]")[1]
        assert want in why, why


def test_a_page_he_has_been_to(gate, tmp_path) -> None:  # noqa: F811
    """去过的再去不问；网址里有动作的，再去一次就是再做一次，照问。"""
    import gate as g
    for path, want in (("/visa/steps/two", "allow"), ("/order/8812/cancel", "ask")):
        real, url = g.rows, f"https://{SITE}{path}"
        g.rows = lambda name: [{"url": url, "words": "", "shown": "", "n": 1, "step": "t0"}] if name == "pages.jsonl" else real(name)      # noqa: B023
        try:
            assert gate("open", {"url": url}, {}, SAID, {})[0] == want, path
        finally:
            g.rows = real
