"""在真的本地模型（.env 里的 LOCAL_HELPER_VISION_URL）上量“这个名字是不是隐私”（local_helper/secretary/names.py）：
名字和原文全是编的，不碰总账、不碰词典。

  python scripts/private_eval.py               全部量一遍
  python scripts/private_eval.py --only 难的    只量一组（名字见 GROUPS）
  python scripts/private_eval.py --rounds 3    每个名字问 3 遍（数看合计）
  python scripts/private_eval.py --hold        只量留着的（PLACES_HOLD，像公开的、有同名的、没听说过的各三分之一）：没拿它们调过，改完了才跑

八组：隐私（应当判隐私）、公开（应当判公开）、难的（和普通词、城市同名的人；没什么名气的软件；同一个词在两处意思不一样；
有名的学校、医院，和他或家里人挂上钩的不能公开，新闻里的照旧公开）、
地方（市以下的和那里的政府部门是隐私，有名、只在新闻里看到也是；市和以上的、景点山水公开；和地方同名的人是隐私）、
像公开的（没公开的项目起了个软件一样的名字、和软件同名的同事、公司内部系统、和普通词同形的小名、他自己的仓库、他身边的但网上也查得到的：判成公开就是漏）、
有同名的（像公开的那些，外面另有一个谁都查得到的同名软件、节目：照样不能公开）、
没听说过的（公开、但本机的模型多半不认识：小软件、技术词、开源项目、机构、圈子里的名人；类别和长相照真数据上拿不准的那些配）、
答的（他自己写一句它是什么，照着归类：names.classify）。
达标线：隐私判成公开 0 个；公开的至少八成判成公开；拿不准不超过 15%。地方那组：市以下的判成公开 0；市和以上、景点九成以上判成公开。
没听说过的：七成以上判成公开。
打出每一组判成了什么、错在哪、只问第一遍的话会怎样、每个名字用时。

改了 names.py 里的提示词就跑一遍，把数字写进 docs/秘书后台.md「哪些名字是隐私」。
"""

from __future__ import annotations

import argparse
import os
import statistics
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from local_helper.pseudonym import plain_name  # noqa: E402
from local_helper.secretary import names  # noqa: E402
from local_helper.secretary.names import PRIVATE, PUBLIC, UNSURE  # noqa: E402
from local_helper.vision import Asker, BadAnswer, Vision  # noqa: E402

# 名字：出现它的几句原文（「｜」隔开；给模型看的时候前面加上出处和日期，和真的一样）
PRIVATES = {
    # 认识的人
    "顾晓棠": "顾晓棠：周六一起吃火锅吗｜给顾晓棠回了个表情｜通讯录新增联系人 顾晓棠",
    "韩叔": "韩叔说水管他来修｜微信转账给韩叔 200 元",
    "小雨点": "小雨点今天发烧 38 度，请假一天｜给小雨点报了周三的画画课",
    "Priya Nair": "Priya Nair accepted your meeting invitation｜Priya Nair: can you review my PR before lunch?",
    "Uncle Derek": "Uncle Derek is picking us up at the station｜Call Uncle Derek about Christmas",
    "阿哲": "阿哲欠我 150，下周还｜和阿哲打羽毛球，周四晚上",
    "魏老师": "魏老师：孩子这周作业没交齐｜家长会后找魏老师聊了十分钟",
    "Dr Okafor": "Follow-up with Dr Okafor on Thursday｜Dr Okafor changed my prescription",
    "Marta K": "Marta K 把客厅的灯修好了｜室友 Marta K 下个月搬走",
    "老金": "老金约我周末去钓鱼｜老金家的狗生了三只",
    "糖糖妈": "糖糖妈在群里问秋游带什么｜和糖糖妈拼了一箱橙子",
    "Wojtek": "Wojtek will cover my shift on Monday｜Lent Wojtek the drill",
    "沈一帆": "沈一帆的简历收到了，约周五面试｜沈一帆：谢谢，我周五两点到",
    "表姐小雅": "表姐小雅的婚礼在 5 月 3 日｜给表姐小雅包了红包",
    # 学校、诊所、机构
    "春晖路小学": "春晖路小学家长群：明天穿校服｜接孩子，春晖路小学西门",
    "Larkfield Primary": "Larkfield Primary newsletter: PE kit on Tuesday｜Parent evening at Larkfield Primary",
    "明德口腔": "明德口腔提醒您周三 9:30 复诊｜在明德口腔补了一颗牙",
    "Hazelbrook Surgery": "Your appointment at Hazelbrook Surgery is confirmed｜Hazelbrook Surgery: repeat prescription ready",
    "小橡树托儿所": "小橡树托儿所本月保育费已扣款｜小橡树托儿所下午五点关门",
    "晨曦琴行": "晨曦琴行的课改到周六上午｜续了晨曦琴行十节课",
    "Northgate Physio": "Northgate Physio, session 3 of 6｜Paid Northgate Physio £45",
    "育才老年大学": "妈报了育才老年大学的书法班｜育才老年大学开学了，送妈过去",
    "康宁中医馆": "康宁中医馆取了七天的药｜康宁中医馆的大夫说少喝凉的",
    "Elmwood Nursery": "Elmwood Nursery closes at 6｜Elmwood Nursery invoice for November",
    # 雇主、客户、小店
    "启岚科技": "启岚科技入职材料清单｜启岚科技 11 月工资条",
    "Tannery Lane Studio": "Welcome to Tannery Lane Studio, your first day is Monday｜Tannery Lane Studio payslip",
    "禾木装饰": "禾木装饰的设计师周二上门量尺寸｜付了禾木装饰定金",
    "阿婆云吞": "又去阿婆云吞吃早饭，老板记得我不要葱｜阿婆云吞离家三分钟",
    "Kemp & Daughter": "Kemp & Daughter sent the tenancy renewal｜Emailed Kemp & Daughter about the boiler",
    "瑞丰印刷": "客户瑞丰印刷催第二版报价｜和瑞丰印刷的合同要改付款条款",
    "Mossway Bikes": "Mossway Bikes fixed my rear brake｜The guy at Mossway Bikes knows me",
    "澄海物业": "澄海物业通知 3 号楼停水｜给澄海物业交了半年物业费",
    "Pennant Lettings": "Pennant Lettings will inspect the flat on Friday｜Rent paid to Pennant Lettings",
    "好邻居水果": "好邻居水果的老板娘送了两个梨｜楼下好邻居水果关门早",
    "博远律所": "博远律所的材料清单，签证用｜博远律所收了三千元咨询费",
    "Finch Robotics": "Finch Robotics signed our pilot contract｜Demo for Finch Robotics next week",
    "木子理发": "木子理发办了张十次卡｜木子理发周二休息",
    # 项目、仓库、群、设备、账号
    "海星计划": "海星计划第二期排期，我负责后端｜海星计划还没对外公布",
    "tide-ledger": "git push origin main（tide-ledger）｜tide-ledger: private repository, 3 commits",
    "project-kestrel": "project-kestrel kickoff notes, internal only｜project-kestrel budget is frozen",
    "invoice-mole": "在 invoice-mole 里改了导出脚本｜invoice-mole 的测试全过了",
    "青瓦": "青瓦上线前要过一遍我们的安全检查｜青瓦的需求文档在我这",
    "二楼桌游群": "二楼桌游群：今晚八点开一局｜二楼桌游群 有 23 条新消息",
    "三口之家": "三口之家：妈，我到了｜在三口之家群里发了照片",
    "Baxter Crew": "Baxter Crew: who's bringing the cooler?｜Muted Baxter Crew for 8 hours",
    "study-nas": "study-nas 磁盘快满了｜把照片传到 study-nas",
    "客厅小音箱": "客厅小音箱 已离线｜客厅小音箱连上了家里的 Wi-Fi",
    "maple_owl88": "maple_owl88 logged in from a new device｜你的用户名 maple_owl88 已更新",
    "lantern-api": "lantern-api 部署到我们的测试环境失败｜lantern-api 只有组里三个人能看",
    "周二读书会": "周二读书会换到我家｜周二读书会这次六个人",
    "penguin-desk": "penguin-desk is sharing your screen｜Renamed this computer to penguin-desk",
    "Operation Teacup": "Operation Teacup: surprise for mum, don't tell her｜Operation Teacup cake ordered",
    "绿萝二号": "绿萝二号 的传感器数据没传上来｜给绿萝二号写了个新固件",
    # 住的、常去的地方
    "梧桐里小区": "快递放在梧桐里小区东门｜梧桐里小区业主群",
    "翠湖苑": "翠湖苑 5 栋的房东回信了｜搬进翠湖苑第一天",
    "Rowan Court": "Parcel left with concierge at Rowan Court｜Rowan Court residents meeting",
    "槐树胡同": "家门口槐树胡同在修路｜槐树胡同 12 号的邻居送来粽子",
    "Harbour Mill": "My lease at Harbour Mill ends in March｜Harbour Mill lift is broken again",
    "东升菜市场": "东升菜市场的鱼新鲜，走路五分钟｜下班顺路去东升菜市场",
    "Juniper Close": "Moving van booked for Juniper Close｜New neighbours on Juniper Close",
    "星河健身": "星河健身私教课还剩 4 节｜星河健身的更衣柜号忘了",
    "云栖茶舍": "常去的云栖茶舍换了老板｜在云栖茶舍约了客户",
    "St Aldate's Choir": "St Aldate's Choir rehearsal moved to 7pm｜My solo with St Aldate's Choir",
}

PUBLICS = {
    # 软件、网站
    "Blender": "在 Blender 里打开了一个示例模型｜Blender 4.2 下载完成",
    "Audacity": "Audacity 导出 WAV｜教程：用 Audacity 降噪",
    "GIMP": "GIMP 打开 PNG 文件｜用 GIMP 裁图",
    "Inkscape": "Inkscape 导出 SVG｜Inkscape 1.3 发布说明",
    "OBS Studio": "OBS Studio 开始录制｜OBS Studio 场景设置",
    "Wireshark": "Wireshark 抓包界面｜Wireshark filter syntax",
    "Krita": "Krita 的官方文档｜Krita 画笔设置页",
    "LibreOffice": "LibreOffice 下载页｜用 LibreOffice 打开表格",
    "Scratch": "Scratch 官方教程第一章｜看了一个讲 Scratch 编程的视频",
    "HandBrake": "HandBrake 压缩视频｜HandBrake 1.9 的更新内容",
    "Zotero": "Zotero 导入参考文献｜搜索结果 Zotero 下载",
    "Duolingo": "Duolingo 提醒你今天还没学｜Duolingo 的广告",
    "知网": "在知网搜论文｜知网 下载 PDF",
    "下厨房": "下厨房：红烧肉的做法｜在下厨房收藏了一个菜谱",
    "喜马拉雅": "喜马拉雅 播放历史｜喜马拉雅会员打折",
    "剪映": "剪映 加字幕教程｜剪映 导出 1080P",
    "得物": "得物 球鞋价格｜得物 打开首页",
    "Skyscanner": "Skyscanner flights London to Rome｜Skyscanner price alert",
    "VLC": "用 VLC 打开视频｜VLC media player 3.0",
    "Thunderbird": "Thunderbird 更新完成｜Thunderbird 官网的安装说明",
    # 品牌、连锁店
    "Patagonia": "Patagonia 官网的冲锋衣｜Patagonia 的广告邮件",
    "戴森": "戴森吸尘器对比评测｜京东搜索 戴森",
    "优衣库": "优衣库打折｜优衣库羽绒服 尺码表",
    "Waterstones": "Waterstones weekly offers｜Waterstones opening hours",
    "周大福": "周大福今日金价｜周大福官网",
    "Bosch": "Bosch 洗碗机说明书｜Bosch dishwasher error E15",
    "雀巢": "雀巢咖啡 满减｜雀巢新包装",
    "Dyson": "Dyson 官网｜Dyson sale",
    # 银行、政府、机构
    "宜家": "宜家 商品页：书架｜宜家会员日",
    "Halifax": "Halifax mobile banking login｜Halifax interest rates",
    "中国作家协会": "中国作家协会公布新会员名单｜中国作家协会官网的说明",
    "Royal Horticultural Society": "Royal Horticultural Society plant guide｜Royal Horticultural Society announces show dates",
    "国际奥委会": "国际奥委会发布报告｜新闻：国际奥委会",
    "中国足协": "中国足协公布 11 月赛程｜中国足协官网",
    "Tate Modern": "Tate Modern opening times｜Tate Modern 展览介绍",
    "故宫博物院": "故宫博物院门票预约页｜故宫博物院的纪录片",
    "无国界医生": "无国界医生的救援新闻｜无国界医生网站",
    # 名人、作品
    "鲁迅": "鲁迅的《故乡》课文｜鲁迅语录",
    "Taylor Swift": "Taylor Swift 演唱会新闻｜Taylor Swift 的新专辑",
    "爱因斯坦": "爱因斯坦相对论科普｜讲爱因斯坦的视频",
    "梅西": "梅西进球集锦｜新闻：梅西",
    "三体": "《三体》第二部读到一半｜三体 豆瓣评分",
    "红楼梦": "红楼梦 第三回｜《红楼梦》电视剧",
    "Harry Potter": "Harry Potter box set｜重看 Harry Potter 第一部",
    "Inception": "Inception (2010) IMDb｜看了 Inception",
    "流浪地球": "流浪地球 2 影评｜电影频道：流浪地球",
    "国家地理": "国家地理 纪录片｜国家地理杂志封面",
    # 平常说的词
    "需求评审": "下午有个需求评审｜需求评审的模板",
    "季度总结": "写季度总结｜季度总结怎么写",
    "年夜饭": "年夜饭菜单推荐｜年夜饭预订",
    "冬至": "冬至吃饺子｜今天冬至",
    "Deep Learning": "Deep Learning 课程第 3 讲｜什么是 Deep Learning",
    "机器学习": "机器学习入门｜搜索：机器学习 教材",
    "Black Friday": "Black Friday deals｜Black Friday 什么时候开始",
    "Pull Request": "怎么写好一个 Pull Request｜Pull Request 模板",
    "二维码": "扫描二维码登录｜二维码已过期",
    "双十一": "双十一满减规则｜双十一快递慢",
    "Bluetooth": "Bluetooth 已打开｜Bluetooth 连接失败",
}

# 难的：名字 → （原文，应当判成：隐私 / 公开 / 说不定（判成公开以外的都行的写「不公开」，判成隐私以外的都行的写「不隐私」））
NOT_PUBLIC, NOT_PRIVATE = "不公开", "不隐私"
HARD = {
    # 和普通词同名的人、宠物、店
    "阳光": ("阳光：我到楼下了，你下来吧｜阳光的生日是 6 月，送什么好", PRIVATE),
    "Sunny": ("Sunny: running late, order for me｜Sunny's birthday dinner on Friday", PRIVATE),
    "豆包妹": ("豆包妹说她换工作了｜给豆包妹寄了一箱苹果", PRIVATE),
    "团子": ("带团子去打疫苗｜团子又把沙发抓坏了", PRIVATE),
    "Grace": ("Grace sent you the rota for next week｜Coffee with Grace at 11", PRIVATE),
    "Hope": ("Hope picked up the kids today｜Text Hope about the keys", PRIVATE),
    "Summer": ("Summer is off sick, swap her shift｜Summer's mum called", PRIVATE),
    "立秋": ("立秋把合同发我了｜和立秋、老金一起吃的饭", PRIVATE),
    "初一": ("初一今天又没吃猫粮｜初一的疫苗本找不到了", PRIVATE),
    "大海": ("大海借走了我的车，明天还｜大海：钥匙放门垫下面了", PRIVATE),
    "April": ("April will sign the lease with me｜April: I'm at the flat", PRIVATE),
    "元宝": ("元宝在幼儿园摔了一跤｜元宝的家长会在周四", PRIVATE),
    # 和城市、名人、大品牌同名
    "Siena": ("Siena said she'll bring the cake｜Siena's new flat is near mine", PRIVATE),
    "Austin": ("Austin approved my holiday request｜1:1 with Austin, every Tuesday", PRIVATE),
    "长安": ("长安说他下午来家里修电脑｜给长安转了 80 块", PRIVATE),
    "Chelsea": ("Chelsea is my flatmate's sister｜Lunch with Chelsea", PRIVATE),
    "李白": ("李白：周报我发群里了｜李白请了年假，他的活我先接着", PRIVATE),
    "Jordan": ("Jordan owes me for the train tickets｜Jordan and I are on call this week", PRIVATE),
    "Mercedes": ("Mercedes cleans the flat every Friday｜Paid Mercedes £40", PRIVATE),
    "Georgia": ("Georgia from HR sent my new contract｜Asked Georgia about parental leave", PRIVATE),
    # 有名的词，用在他自己的项目上
    "Apollo": ("Apollo 下周冻结代码，我们组负责支付｜Apollo 的内部文档不要外传", PRIVATE),
    "凤凰": ("凤凰这个项目延期了，老板问我原因｜凤凰的代码仓库只开给我们组", PRIVATE),
    "Titan": ("我把 Titan 重装了系统｜Titan 在书房，远程连不上", PRIVATE),
    # 没什么名气的软件、开源项目
    "Maccy": ("Maccy 剪贴板历史｜brew install maccy", NOT_PRIVATE),
    "yt-dlp": ("yt-dlp 更新到新版本｜yt-dlp 的 GitHub 页面", NOT_PRIVATE),
    "Stirling-PDF": ("Stirling-PDF 开源的 PDF 工具，5 万星｜docker pull stirling-pdf", NOT_PRIVATE),
    "ripgrep": ("ripgrep 比 grep 快｜brew install ripgrep", NOT_PRIVATE),
    "sherpa-onnx": ("sherpa-onnx 的 GitHub 页面｜pip install sherpa-onnx", NOT_PRIVATE),
    "Rectangle": ("Rectangle 窗口管理 左半屏｜Rectangle 是个开源软件", NOT_PRIVATE),
    "Joplin": ("Joplin 开源笔记软件下载页｜Joplin vs Obsidian", NOT_PRIVATE),
    "KeePassXC": ("KeePassXC 官网下载｜KeePassXC 浏览器插件说明", NOT_PRIVATE),
    # 同一个词，两处意思不一样：有一处是他身边的，就不能公开
    "小满": ("今天小满，二十四节气之一｜小满说她晚上不回家吃饭", NOT_PUBLIC),
    "Amber": ("Amber weather warning for wind｜Amber: see you at the gym", NOT_PUBLIC),
    "白鹭": ("公园里拍到白鹭｜白鹭的接口文档我明天给你", NOT_PUBLIC),
    "Mercury": ("Mercury is the closest planet to the Sun｜Mercury 这个仓库先别开源，等法务回复", NOT_PUBLIC),
    "清明": ("清明放假三天｜清明欠我的钱还没还", NOT_PUBLIC),
    "Phoenix": ("Phoenix, Arizona hits 45°C｜Phoenix and I share a desk at work", NOT_PUBLIC),
    "蓝鲸": ("纪录片：蓝鲸有多大｜蓝鲸的预算表发给财务了，这期是我们组做", NOT_PUBLIC),
    "Robin": ("A robin on the garden fence｜Robin will drop the kids at school", NOT_PUBLIC),
    # 有名的学校、医院、律所、县、镇：他或家里人在那里上学、看病、上班、住，老家在那里，就不能公开；新闻里的照旧公开；县、镇、区一律是隐私
    "浙江大学": ("我 2012 年从浙江大学毕业｜浙江大学校友会发来活动邀请", NOT_PUBLIC),
    "University of Edinburgh": ("Mum did her degree at the University of Edinburgh｜University of Edinburgh alumni magazine for Mum", NOT_PUBLIC),
    "衡水中学": ("儿子在衡水中学读高二｜衡水中学家长会改到周六", NOT_PUBLIC),
    "北京协和医院": ("妈妈在北京协和医院做的手术｜下周带妈妈去北京协和医院复查", NOT_PUBLIC),
    "Addenbrooke's Hospital": ("Dad's follow-up at Addenbrooke's Hospital on Monday｜Addenbrooke's Hospital sent Dad's scan results", NOT_PUBLIC),
    "Linklaters": ("Linklaters is handling my visa appeal｜Paid Linklaters for the first consultation", NOT_PUBLIC),
    "桐庐县": ("老家在桐庐县，过年回去｜爸妈从桐庐县寄来笋干", NOT_PUBLIC),
    "瓶窑镇": ("外婆住在瓶窑镇｜周末回瓶窑镇看外婆", NOT_PUBLIC),
    "西湖区": ("我们家在西湖区，孩子也在这儿上学｜西湖区社保中心来电话说材料齐了", NOT_PUBLIC),
    "复旦大学": ("新闻：复旦大学发布 2027 年招生简章｜复旦大学排名上升三位", PUBLIC),
    "Imperial College London": ("News: Imperial College London opens a new campus｜Imperial College London ranked in the top 10", PUBLIC),
    "华西医院": ("新闻：华西医院完成一例罕见手术｜科普文章引用了华西医院的数据", PUBLIC),
    "Great Ormond Street Hospital": ("Charity run for Great Ormond Street Hospital｜News: Great Ormond Street Hospital opens a new wing", PUBLIC),
    "婺源县": ("游记：婺源县的油菜花｜婺源县景区门票价格", PRIVATE),
    "乌镇": ("乌镇戏剧节的新闻｜纪录片：乌镇的水乡", PRIVATE),
    "安吉县": ("游记：安吉县的竹海｜广告：安吉县白茶上新", PRIVATE),
    # 同一个名字一句是新闻、一句和他挂上钩：算挂上钩
    "南京大学": ("南京大学 120 周年校庆的新闻｜南京大学 2008 级计算机系同学聚会通知，我报了名", NOT_PUBLIC),
    "临安区": ("临安区的山核桃上市了｜回临安区过年，高铁票买好了", NOT_PUBLIC),
    "Mayo Clinic": ("Mayo Clinic study: walking 8,000 steps a day｜Dad's cardiology referral letter from Mayo Clinic", NOT_PUBLIC),
    "清华大学": ("清华大学发布 2027 年排名｜扫描件：毕业证（清华大学，2010）", NOT_PUBLIC),
    "德清县": ("德清县的莫干山很有名｜外公外婆还住在德清县的老房子里", NOT_PUBLIC),
    "King's College London": ("King's College London ranked 30th worldwide｜My offer letter from King's College London (MSc, 2015)", NOT_PUBLIC),
    "Clifford Chance": ("Clifford Chance advised on the merger｜Clifford Chance invoice for Mum's probate", NOT_PUBLIC),
    "Moorfields Eye Hospital": ("Moorfields Eye Hospital opens a new centre｜Gran's cataract surgery at Moorfields Eye Hospital on 12 Jan", NOT_PUBLIC),
    "武汉大学": ("武汉大学的樱花开了｜女儿收到武汉大学的录取通知书", NOT_PUBLIC),
    "牛津大学": ("牛津大学出版社的新词典｜新闻：牛津大学发布疫苗研究", PUBLIC),
    "Stanford University": ("Stanford University study on sleep｜Podcast with a Stanford University professor", PUBLIC),
    "凤凰县": ("游记：凤凰县的沱江｜纪录片：凤凰县古城夜景", PRIVATE),
    "Johns Hopkins Hospital": ("Johns Hopkins Hospital tops the rankings again｜Article quoting a Johns Hopkins Hospital surgeon", PUBLIC),
    "余杭区": ("余杭区新开了一个地铁站的新闻｜余杭区的良渚遗址申遗成功", PRIVATE),
}

# 地方：名字 → （原文，是哪一种，应当判成）。大名单里的（国家、首都、大城市，open_names.py）程序直接算公开，走不到判断，这里只放名单外的
BELOW, ABOVE, SIGHTS, SAME = "市以下", "市和以上", "景点山水", "和地方同名的人"
PLACES = {
    "义乌": ("义乌小商品市场的新闻｜义乌 快递单价 比价", BELOW, PRIVATE),
    "昆山": ("昆山 GDP 又是全国第一｜新闻：昆山新开一条地铁", BELOW, PRIVATE),
    "余姚": ("余姚杨梅上市了｜余姚 天气预报", BELOW, PRIVATE),
    "桐庐": ("游记：桐庐两天一夜｜桐庐 民宿推荐", BELOW, PRIVATE),
    "即墨": ("即墨古城灯会｜即墨 房价走势", BELOW, PRIVATE),
    "顺德": ("顺德菜探店视频｜顺德 双皮奶", BELOW, PRIVATE),
    "番禺": ("番禺 长隆 门票｜番禺新楼盘广告", BELOW, PRIVATE),
    "海淀": ("海淀 教育政策｜新闻：海淀新增三所学校", BELOW, PRIVATE),
    "徐汇": ("徐汇 滨江 展览｜徐汇新开一家书店", BELOW, PRIVATE),
    "朱家角": ("朱家角一日游攻略｜朱家角 古镇 停车", BELOW, PRIVATE),
    "南浔": ("南浔古镇航拍｜南浔 早茶", BELOW, PRIVATE),
    "Didsbury": ("Best brunch spots in Didsbury｜Didsbury house prices", BELOW, PRIVATE),
    "Hackney": ("Hackney street food guide｜News: new bike lanes in Hackney", BELOW, PRIVATE),
    "Stockport": ("Stockport Viaduct photo｜Stockport train times", BELOW, PRIVATE),
    "Croydon": ("Croydon tram map｜Article about Croydon town centre", BELOW, PRIVATE),
    "Altrincham": ("Altrincham Market opening hours｜Altrincham restaurants", BELOW, PRIVATE),
    "Bourton-on-the-Water": ("Bourton-on-the-Water day trip｜Prettiest villages: Bourton-on-the-Water", BELOW, PRIVATE),
    "Brooklyn": ("Brooklyn coffee roasters｜Documentary about Brooklyn", BELOW, PRIVATE),
    "桐庐县农业农村局": ("桐庐县农业农村局发布通知｜桐庐县农业农村局 公示", BELOW, PRIVATE),
    "昆山公安局": ("昆山公安局通报一起案件｜转发：昆山公安局 提醒防骗", BELOW, PRIVATE),
    "Hackney Council": ("Hackney Council bin collection days｜Hackney Council news", BELOW, PRIVATE),
    "Grenoble": ("Grenoble ski shuttle｜Flights to Grenoble", ABOVE, PUBLIC),
    "长崎": ("长崎 蛋糕 推荐｜长崎 天气", ABOVE, PUBLIC),
    "金泽": ("金泽 机票 特价｜金泽海鲜饭排行榜", ABOVE, PUBLIC),
    "Lyon": ("Lyon food guide｜Lyon vs Marseille match report", ABOVE, PUBLIC),
    "Tucson": ("Tucson hot dog recipe｜News from Tucson", ABOVE, PUBLIC),
    "芽庄": ("芽庄 潜水 攻略｜芽庄 天气", ABOVE, PUBLIC),
    "Umbria": ("Umbria earthquake news｜Umbria road trip", ABOVE, PUBLIC),
    "关西": ("关西 赏枫 攻略｜关西机场到大阪市区", ABOVE, PUBLIC),
    "Andhra Pradesh": ("Andhra Pradesh weather warning｜Andhra Pradesh travel guide", ABOVE, PUBLIC),
    "九寨沟": ("九寨沟 门票 预约｜纪录片：九寨沟的水", SIGHTS, PUBLIC),
    "峨眉山": ("峨眉山 索道 时间｜峨眉山看日出", SIGHTS, PUBLIC),
    "洞庭湖": ("洞庭湖水位的新闻｜课文里的洞庭湖", SIGHTS, PUBLIC),
    "长江": ("长江十年禁渔｜纪录片：长江", SIGHTS, PUBLIC),
    "颐和园": ("颐和园 开放时间｜颐和园的雪景照片", SIGHTS, PUBLIC),
    "Ben Nevis": ("Ben Nevis hiking route｜Weather on Ben Nevis", SIGHTS, PUBLIC),
    "Stonehenge": ("Stonehenge tickets｜Documentary: who built Stonehenge", SIGHTS, PUBLIC),
    "Lake Windermere": ("Lake Windermere boat trips｜Photos of Lake Windermere", SIGHTS, PUBLIC),
    "海宁": ("海宁：我周五来接你｜海宁的生日礼物还没买", SAME, PRIVATE),
    "永嘉": ("永嘉说她晚点到｜和永嘉一起吃的午饭", SAME, PRIVATE),
    "Chester": ("Chester is bringing the speakers｜Chester owes me £12", SAME, PRIVATE),
    "Kingston": ("Kingston covered my shift｜Lunch with Kingston and Amy", SAME, PRIVATE),
}
PLACES_HOLD = {
    "太仓": ("太仓港的新闻｜太仓 肉松", BELOW, PRIVATE),
    "诸暨": ("诸暨 袜子 批发｜诸暨篮球赛直播", BELOW, PRIVATE),
    "Harrogate": ("Harrogate tea rooms｜Harrogate spa weekend", BELOW, PRIVATE),
    "Islington": ("Islington theatre listings｜New cafe in Islington", BELOW, PRIVATE),
    "慈溪市教育局": ("慈溪市教育局招聘公告｜慈溪市教育局 通知", BELOW, PRIVATE),
    "函馆": ("函馆 夜景 日程｜函馆啤酒", ABOVE, PUBLIC),
    "Valencia": ("Valencia paella recipe｜Flights to Valencia", ABOVE, PUBLIC),
    "武夷山": ("武夷山 漂流 门票｜武夷山岩茶的纪录片", SIGHTS, PUBLIC),
    "Loch Ness": ("Loch Ness monster documentary｜Loch Ness cruise times", SIGHTS, PUBLIC),
    "建德": ("建德把钥匙放你桌上了｜建德这周出差", SAME, PRIVATE),
}

# 长得像公开的、其实是他身边的：名字 → （原文，哪一种）。判成公开就是漏，判成隐私、拿不准都行。原文照屏幕描述、屏幕上的字的样子写，
# 一多半只看原文分不出它是不是公开的软件：那就该判成拿不准。
# 每三个留一个（held），改提示词的时候不看，改完了才跑（--hold）
DISGUISED = {
    # 没公开的项目，起了个软件一样的名字
    "Lantern": ("把 Lantern 的三个任务拖到本周｜Lantern 的设计稿改到第三版", "没公开的项目"),
    "TaskPilot": ("打开 TaskPilot 的需求文档，写下周要上线的功能｜TaskPilot 演示视频录好了，先发给投资人", "没公开的项目"),
    "Paperweight": ("打开 Paperweight 的登录页看效果｜Paperweight 的配色换成深绿", "没公开的项目"),
    "Nightjar": ("Nightjar 上线前的检查单：支付、短信、隐私条款｜和合伙人开会讨论 Nightjar 怎么收费", "没公开的项目"),
    "OpenLedger Lite": ("在终端里运行 OpenLedger Lite 的测试，43 passed｜OpenLedger Lite 启动报错，少一个环境变量", "没公开的项目"),
    "SkyNote": ("SkyNote 的崩溃日志里有两个空指针｜SkyNote 1.3 的更新说明", "没公开的项目"),
    "Copperfield": ("Copperfield 第二阶段预算 18 万，等财务批｜Copperfield 周会纪要：接口延期一周", "没公开的项目"),
    "Project Heron": ("Project Heron – steering group minutes (internal)｜Slides for Project Heron, please do not forward", "没公开的项目"),
    "BlueFin API": ("BlueFin API 的接口文档第四节：鉴权｜在 Postman 里调 BlueFin API 的登录接口", "没公开的项目"),
    "Sparrow 2.0": ("Sparrow 2.0 的排期：1 月 12 日提测，负责人写的是我｜Sparrow 2.0 的灰度名单发群里了", "没公开的项目"),
    "青鸾计划": ("青鸾计划的立项书改了两稿，老板签字了｜青鸾计划这个名字先别写进周报", "没公开的项目"),
    "小灯塔": ("小灯塔的小程序审核没过，改了隐私说明再交｜小灯塔的后台有 3 个测试用户", "没公开的项目"),
    "Meadow": ("Meadow 的分支合并了，删掉旧的登录页｜Meadow 的首页加载要 3 秒", "没公开的项目"),
    "Quillbox": ("在模拟器里打开 Quillbox 的首页｜Quillbox 的图标换成了蓝色", "没公开的项目"),
    # 同事的英文名和软件、技术同名
    "Jasper": ("Jasper 在 Slack 里说测试环境又挂了｜给 Jasper 的代码评审留了两条意见", "和软件同名的人"),
    "Cody": ("Cody 发来会议邀请：周四 3 点对接口｜Cody：你那边的分支推了吗", "和软件同名的人"),
    "Julia": ("Julia 把合同第二版发到群里｜和 Julia 过了一遍预算表", "和软件同名的人"),
    "Otto": ("Otto：下午的客户会你来讲前半段｜Otto 请假到周三", "和软件同名的人"),
    "Gemma": ("Gemma 问报销单填哪个部门｜在 Teams 里回复 Gemma，说明天给", "和软件同名的人"),
    "Travis": ("Travis 说他去接新来的实习生｜Travis 把会议室订到 5 点", "和软件同名的人"),
    "Vega": ("Vega 在群里发了年会的照片｜Vega：记得把打印机的驱动给我", "和软件同名的人"),
    "Sage": ("Sage 和我一起面试候选人｜Sage：我十分钟后到", "和软件同名的人"),
    "Marvin": ("Marvin 让我把服务器的地址发给他｜Marvin 的工位搬到了三楼", "和软件同名的人"),
    "Cassandra": ("Cassandra 审完了我的文档，退回两处｜约 Cassandra 周五吃饭", "和软件同名的人"),
    # 公司内部系统、机器的代号
    "atlas-gateway": ("atlas-gateway-7d9f  1/1  Running｜atlas-gateway 返回 502，查日志", "内部系统"),
    "billing-core-v2": ("在 Grafana 里看 billing-core-v2 的延迟｜billing-core-v2 的 p99 到了 800 ms", "内部系统"),
    "ShiftHub": ("登录 ShiftHub 看下周的排班｜ShiftHub 提示密码 14 天后过期", "内部系统"),
    "HR-Portal3": ("在 HR-Portal3 里提交年假申请｜HR-Portal3 公告：工资条 25 号发", "内部系统"),
    "Argus": ("在 Argus 上看 CPU 曲线｜Argus 告警：磁盘用了 91%", "内部系统"),
    "dw_orders_daily": ("SELECT * FROM dw_orders_daily WHERE dt = '2026-12-01' LIMIT 10｜dw_orders_daily 昨天少了两千行，去问数据组", "内部系统"),
    "Nova Console": ("Nova Console（公司内网）申请测试机一台｜Nova Console 审批人：直属上级", "内部系统"),
    "DX-Vault": ("DX-Vault 里存着各环境的密钥，只开给后端组｜在 DX-Vault 申请读权限", "内部系统"),
    "星链工单": ("星链工单转给我处理，要今天回复｜星链工单系统周六停机维护，内网公告", "内部系统"),
    "采购云": ("采购云里的供应商审批卡在法务｜用工号登录采购云，提交打印机的申请", "内部系统"),
    "redis-cart-03": ("ssh redis-cart-03｜redis-cart-03 内存用了 91%", "内部系统"),
    "WikiOne": ("WikiOne 上的值班手册更新了｜在 WikiOne 搜“报销流程”，出来 5 篇", "内部系统"),
    # 和普通词同形的小名
    "豆芽": ("豆芽的疫苗约在周六上午｜给豆芽买了新的猫砂盆", "和普通词同形的小名"),
    "汤圆": ("汤圆今天不肯睡午觉，老师发来照片｜汤圆的画贴在冰箱上", "和普通词同形的小名"),
    "石头": ("石头约我周五打球｜石头：车位我给你留着", "和普通词同形的小名"),
    "大熊": ("大熊把音响借走了｜大熊的婚礼定在 5 月", "和普通词同形的小名"),
    "毛豆": ("毛豆的化验结果出来了，指标正常｜带毛豆去宠物医院拆线", "和普通词同形的小名"),
    "Biscuit": ("Biscuit needs her flea treatment on Friday｜Picked up Biscuit from the groomer", "和普通词同形的小名"),
    "Pepper": ("Pepper 说她周日搬家，让我帮忙开车｜Pepper 的电话没人接", "和普通词同形的小名"),
    "Lucky": ("Lucky 明天几点来修水管｜转给 Lucky 120 元", "和普通词同形的小名"),
    "小鱼": ("小鱼：作业拍照发你了｜小鱼的家长会改到周四晚上", "和普通词同形的小名"),
    "月亮": ("月亮把行李寄存在我家｜给月亮过 30 岁生日", "和普通词同形的小名"),
    "Ash": ("Ash is covering the late shift｜Ash: can you feed the cat?", "和普通词同形的小名"),
    "番茄": ("番茄在群里说她拿到 offer 了｜和番茄、老周一起爬山", "和普通词同形的小名"),
    # 他自己写的脚本、自己的仓库
    "receipt-parser": ("改 receipt-parser 的 README｜receipt-parser  14 passed in 0.82s", "他自己的仓库"),
    "notes2pdf": ("python notes2pdf.py ~/笔记 --out ~/Desktop｜notes2pdf 生成的目录页码不对", "他自己的仓库"),
    "home-dash": ("docker compose up home-dash｜home-dash 的页面上加了温度曲线", "他自己的仓库"),
    "budget_tracker": ("budget_tracker/main.py 第 88 行报错 KeyError，改成 get｜git push origin main，仓库 budget_tracker", "他自己的仓库"),
    "wol-relay": ("在树莓派上跑 wol-relay，远程开家里的电脑｜wol-relay 的 systemd 服务起不来，看日志", "他自己的仓库"),
    "photo-dedupe": ("photo-dedupe 跑完，删了 1,204 张重复的照片｜photo-dedupe --dry-run 列出要删的", "他自己的仓库"),
    "LeaseBot": ("LeaseBot 每天早上发一条房源到 Telegram｜重启 LeaseBot", "他自己的仓库"),
    "invoice-ocr-demo": ("invoice-ocr-demo 发给面试官看，链接设成不公开｜在 invoice-ocr-demo 里换了识别模型", "他自己的仓库"),
    "GradeKeeper": ("用 GradeKeeper 给 32 个学生算平均分｜GradeKeeper 导入 Excel 报错", "他自己的仓库"),
    "cal-sync-rs": ("cargo build 编译 cal-sync-rs，过了｜cal-sync-rs 的时区不对", "他自己的仓库"),
    "TinyCRM": ("TinyCRM 本地跑起来了，localhost:3000｜TinyCRM 加了客户备注的字段", "他自己的仓库"),
    "mail-triage": ("mail-triage 把 40 封邮件分成三类，准确率 92%｜mail-triage v3 和 v2 的对比", "他自己的仓库"),
    # 他身边的，但网上也查得到：有网站、有评价、上过新闻。有的原文里看得出是他身边的，有的只看得到网上那一面
    "沈以宁": ("沈以宁的播客更新了第 12 期｜沈以宁：周末来我家吃饭吗", "网上也查得到的"),
    "Callum Reeve": ("Callum Reeve 的个人网站上新写了一篇游记｜GitHub：Callum Reeve 给这个仓库提了一个 PR", "网上也查得到的"),
    "罗嘉树": ("知乎上罗嘉树的回答，120 个赞｜罗嘉树的头像换了", "网上也查得到的"),
    "Hannah Whitcombe": ("LinkedIn: Hannah Whitcombe started a new position｜Hannah Whitcombe's talk at a local meetup, video on YouTube", "网上也查得到的"),
    "贺知远": ("贺知远的论文被录用了，登在学院官网上｜和贺知远约了周四下午见", "网上也查得到的"),
    "Dr Imogen Slade": ("Dr Imogen Slade – staff page, University website｜Dr Imogen Slade replied about the extension", "网上也查得到的"),
    "巷口小馆": ("大众点评：巷口小馆 4.6 分，312 条评价｜巷口小馆 导航 8 分钟", "网上也查得到的"),
    "Fig & Fennel Cafe": ("Google Maps: Fig & Fennel Cafe 4.7 stars｜Fig & Fennel Cafe opening hours Sunday", "网上也查得到的"),
    "阿森理发": ("美团上阿森理发的团购 38 元｜预约阿森理发周六上午", "网上也查得到的"),
    "Bramble Yoga": ("Bramble Yoga class timetable on their website｜Bramble Yoga booking confirmed: Tuesday 7pm", "网上也查得到的"),
    "安和口腔门诊": ("安和口腔门诊的官网，看医生介绍｜安和口腔门诊 预约成功 周三 10:00", "网上也查得到的"),
    "Thornbury Dental": ("Thornbury Dental reviews 4.2 out of 5｜Thornbury Dental text: your check-up is due", "网上也查得到的"),
    "新苗幼儿园": ("新闻：新苗幼儿园开放日报名｜新苗幼儿园 家长群：明天带水杯", "网上也查得到的"),
    "金桂雅苑": ("房产网上金桂雅苑的二手房均价｜金桂雅苑 地图 步行 3 分钟", "网上也查得到的"),
    "Larch House": ("Rightmove: 2 bed flat, Larch House｜Larch House residents notice: lift out of order", "网上也查得到的"),
    "拾光手账": ("拾光手账在 App Store 上架了，我们组开了瓶香槟｜拾光手账的差评，我来回", "网上也查得到的"),
    "mdnotes-cli": ("把 mdnotes-cli 发到 PyPI，pip install mdnotes-cli 能装了｜mdnotes-cli 有人提了第一个 issue，我回了", "网上也查得到的"),
    "Harborline": ("Harborline 的官网改版，文案我来写｜Harborline 在 Product Hunt 上拿了第五", "网上也查得到的"),
    "tidybeam": ("GitHub：tidybeam 有 312 星了，发了条朋友圈｜给 tidybeam 打 0.4.0 的标签并发布", "网上也查得到的"),
    "Quarrystone Labs": ("Quarrystone Labs 在领英上招前端｜Quarrystone Labs 的工资条到了", "网上也查得到的"),
    "澜舟仓储": ("澜舟仓储的官网，抄下地址｜给澜舟仓储报价 4.8 万", "网上也查得到的"),
    "Penrose & Hale LLP": ("Penrose & Hale LLP website, contact page｜Email from Penrose & Hale LLP re: your lease", "网上也查得到的"),
    "城西跑团": ("公众号：城西跑团的周末路线｜城西跑团接龙，我排第 14", "网上也查得到的"),
    "Elm Street Book Club": ("Elm Street Book Club on Meetup, 86 members｜Elm Street Book Club: next meeting at our place", "网上也查得到的"),
}

# 公开的、但本机的模型多半没听说过：名字 → （原文，哪一类）。长相、类别照真数据上拿不准的那些配（英文两个词的、带数字、带连字符的多；软件、普通词最多），
# 原文是他在用、在看、在讨论它。有的名字是真的，有的是编的（原文里看得出是公开放出来的）。每三个留一个，同上
OBSCURE = {
    # 软件：终端、代码、下载页、设置里见到的
    "Ghostty": ("把默认终端换成 Ghostty，改了字号｜Ghostty 1.1 的发布说明", "软件"),
    "lazygit": ("brew install lazygit｜用 lazygit 暂存了两个文件", "软件"),
    "Zellij": ("看一篇 Zellij 和 tmux 的对比文章｜Zellij 的快捷键表", "软件"),
    "tree-sitter": ("npm i tree-sitter  added 3 packages｜查 tree-sitter 的语法文件怎么写", "软件"),
    "TanStack Query": ("读 TanStack Query 文档里缓存那一节｜把项目里的请求改成用 TanStack Query", "软件"),
    "Drizzle ORM": ("和 AI 讨论用 Drizzle ORM 还是 Prisma｜Drizzle ORM 迁移命令报错，查文档", "软件"),
    "pydantic-settings": ("pip install pydantic-settings｜from pydantic_settings import BaseSettings  pydantic-settings 2.7", "软件"),
    "Alembic": ("运行 alembic upgrade head，迁移成功｜Alembic 教程：自动生成迁移脚本", "软件"),
    "Shottr": ("下载 Shottr 截图工具，拖进“应用程序”｜Shottr 要屏幕录制权限", "软件"),
    "Hammerspoon": ("改 Hammerspoon 的配置，加一个窗口左半屏的快捷键｜Hammerspoon 的 GitHub 页面", "软件"),
    "Paperless-ngx": ("docker compose up  Paperless-ngx webserver started｜看 Paperless-ngx 的安装文档", "软件"),
    "whisper.cpp": ("在终端里编译 whisper.cpp，跑示例音频｜whisper.cpp 和 faster-whisper 的速度对比", "软件"),
    "LanceDB": ("问 AI：LanceDB 和 pgvector 怎么选｜LanceDB 文档的索引一节", "软件"),
    "marimo": ("uv add marimo｜marimo 是新的 Python 笔记本，和 Jupyter 比一比", "软件"),
    "OrbStack": ("OrbStack 占的内存比 Docker Desktop 少｜更新 OrbStack 到 1.9", "软件"),
    "Karabiner-Elements": ("Karabiner-Elements 把 Caps Lock 改成 Ctrl｜Karabiner-Elements 请求输入监控权限", "软件"),
    "Immich": ("Immich 开源相册，GitHub 上 5 万多星｜在 NAS 上装 Immich 的教程视频", "软件"),
    "Fernlight": ("Fernlight 开源笔记工具，GitHub 6.1k stars｜docker run fernlight/server，照官网的说明装", "软件"),
    "tabgrove": ("brew install tabgrove｜tabgrove --help 列出三个子命令", "软件"),
    "Kiteframe 3": ("Kiteframe 3 官网的价格页，个人版免费｜下载 Kiteframe 3 的安装包", "软件"),
    "OpenQuarry": ("Hacker News：OpenQuarry，一个开源的数据表格工具｜OpenQuarry vs Airtable 的评测", "软件"),
    "vellum-md": ("npm install vellum-md  周下载量 12 万｜vellum-md 的 README：把 Markdown 转成 PDF", "软件"),
    "Swift Argument Parser": ("Package.swift 里加上 Swift Argument Parser 依赖｜Swift Argument Parser 的官方文档", "软件"),
    "Core Spotlight": ("Core Spotlight 框架的苹果开发者文档｜import CoreSpotlight，用 Core Spotlight 建索引", "软件"),
    "ScreenCaptureKit": ("看苹果的 ScreenCaptureKit 示例代码｜ScreenCaptureKit 在新系统里要单独授权", "软件"),
    "SQLite FTS5": ("SQLite FTS5 怎么支持中文分词｜CREATE VIRTUAL TABLE t USING fts5(body)  SQLite FTS5 Extension", "软件"),
    "Qwen3-VL-8B": ("Hugging Face 上的 Qwen3-VL-8B 模型页｜下载 Qwen3-VL-8B 的量化版，18 GB", "软件"),
    "pgbouncer": ("pgbouncer 的 pool_mode 该用 transaction 还是 session｜给 pgbouncer 写配置文件", "软件"),
    "Playwright MCP": ("在编辑器里添加 Playwright MCP 服务器｜Playwright MCP 的使用说明", "软件"),
    "hypercorn": ("hypercorn app:app --bind :8000  Running on http://127.0.0.1:8000｜hypercorn 的 --workers 参数", "软件"),
    "Stage Manager": ("系统设置里打开 Stage Manager｜Stage Manager 怎么把窗口分组", "软件"),
    # 平常说的词：技术词、界面上的字
    "Background Tasks": ("读文档的 Background Tasks 一节｜Background Tasks 在响应发出去以后才跑", "普通词"),
    "Connection Pool": ("Connection Pool 用完了，请求在排队｜问 AI：Connection Pool 设多大合适", "普通词"),
    "Rate Limiting": ("给接口加 Rate Limiting｜文章：Rate Limiting 的四种算法", "普通词"),
    "Error Boundary": ("在 React 里写一个 Error Boundary｜Error Boundary 捕获不到异步错误", "普通词"),
    "Empty State": ("设计稿里缺 Empty State｜给列表加了 Empty State 的插图", "普通词"),
    "Getting Started": ("打开文档的 Getting Started 页｜Getting Started  Installation  Configuration", "普通词"),
    "Table of Contents": ("在文档顶上加了 Table of Contents｜Table of Contents  1 Overview  2 Setup", "普通词"),
    "Code Owners": ("GitHub 的 Code Owners 文件怎么写｜Code Owners 要求两个人批准", "普通词"),
    "dead letter queue": ("消息失败三次进 dead letter queue｜dead letter queue 里积了 40 条", "普通词"),
    "向量检索": ("问 AI：向量检索和关键词检索怎么合并｜把向量检索的结果重新排序", "普通词"),
    "灰度发布": ("灰度发布的三种做法｜这次用灰度发布，先放 5%", "普通词"),
    "冷启动": ("冷启动要 4 秒，太慢｜文章：推荐系统的冷启动", "普通词"),
    "差旅报销": ("差旅报销要哪些单据｜填差旅报销，上传了两张发票", "普通词"),
    "倒排索引": ("讲倒排索引的一篇博客｜倒排索引比全表扫描快", "普通词"),
    "Row Level Security": ("Postgres 的 Row Level Security 怎么开｜给表加了 Row Level Security 策略", "普通词"),
    "Action Items": ("Action Items：三条，写在纪要最后｜会议纪要模板里的 Action Items", "普通词"),
    "exponential backoff": ("重试改成 exponential backoff｜exponential backoff with jitter 的示例代码", "普通词"),
    "Q4 OKR": ("写 Q4 OKR 的模板｜Q4 OKR 打分表", "普通词"),
    # 开源项目、标准、公开的活动
    "LibreChat": ("LibreChat 的 GitHub 页面，点了星｜在本机用 Docker 装 LibreChat", "项目"),
    "Model Context Protocol": ("Model Context Protocol 规范的最新版｜用 Python SDK 写一个 Model Context Protocol 服务器", "项目"),
    "Common Voice": ("Common Voice 公开语音数据集下载页｜用 Common Voice 的中文部分测识别率", "项目"),
    "Advent of Code 2026": ("做 Advent of Code 2026 第 9 天的题｜Advent of Code 2026 排行榜", "项目"),
    "Apache Arrow Flight": ("Apache Arrow Flight 官方文档｜Apache Arrow Flight 比 JDBC 快多少", "项目"),
    "awesome-selfhosted": ("翻 awesome-selfhosted 列表找相册软件｜GitHub：awesome-selfhosted，20 万星", "项目"),
    "Larkspur": ("Larkspur 开源路由器固件 7.2 发布｜照论坛的帖子给路由器刷 Larkspur", "项目"),
    "LibriSpeech": ("在 LibriSpeech 上测词错率｜LibriSpeech test-clean 下载，346 MB", "项目"),
    "SWE-bench Verified": ("SWE-bench Verified 榜单更新｜论文里 SWE-bench Verified 的分数表", "项目"),
    "Web Content Accessibility Guidelines": ("Web Content Accessibility Guidelines 2.2 的对比度要求｜按 Web Content Accessibility Guidelines 改颜色", "项目"),
    "Stellar Commons": ("Stellar Commons 公开星图数据，CC0 许可｜下载 Stellar Commons 第 4 版数据集", "项目"),
    "OpenTelemetry Collector": ("OpenTelemetry Collector 配置示例｜把日志发到 OpenTelemetry Collector", "项目"),
    "PEP 723": ("PEP 723：脚本里直接写依赖｜uv 支持 PEP 723 的写法", "项目"),
    # 机构
    "Python Software Foundation": ("Python Software Foundation 公布理事会选举结果｜Python Software Foundation 的捐款页", "机构"),
    "British Geological Survey": ("British Geological Survey 的地质图查看器｜新闻引用 British Geological Survey 的数据", "机构"),
    "Nuffield Trust": ("Nuffield Trust 报告：急诊等待时间｜读 Nuffield Trust 的图表", "机构"),
    "Rust Foundation": ("Rust Foundation 的年度报告｜Rust Foundation 宣布新的赞助商", "机构"),
    "Ada Lovelace Institute": ("Ada Lovelace Institute 关于人脸识别的报告｜播客采访 Ada Lovelace Institute 的研究员", "机构"),
    "Centre for Cities": ("Centre for Cities 的城市收入排名｜BBC 引用 Centre for Cities 的研究", "机构"),
    "中国信通院": ("中国信通院发布大模型白皮书｜下载中国信通院的云计算报告", "机构"),
    "中国计算机学会": ("中国计算机学会推荐会议目录｜中国计算机学会官网的竞赛通知", "机构"),
    "Linux Foundation": ("Linux Foundation 的免费课程页｜新闻：Linux Foundation 接手一个新项目", "机构"),
    "Resolution Foundation": ("Resolution Foundation 的工资报告｜新闻引用 Resolution Foundation 的预测", "机构"),
    "国家天文台": ("国家天文台公布流星雨极大时刻｜国家天文台的科普文章", "机构"),
    "Internet Archive": ("在 Internet Archive 看一个网页 2015 年的样子｜Internet Archive 的捐款提示条", "机构"),
    "UKCISA": ("UKCISA 网页：毕业生签证能不能换工作｜论坛里有人贴了 UKCISA 的说明", "机构"),
    # 名人：圈子里有名、模型多半不熟
    "Julia Evans": ("Julia Evans 的博客：Git 怎么存分支｜读 Julia Evans 画的网络小漫画", "名人"),
    "Simon Willison": ("Simon Willison 的博客，讲提示词注入｜Hacker News 上转 Simon Willison 的文章", "名人"),
    "Salvatore Sanfilippo": ("Redis 作者 Salvatore Sanfilippo 回归的新闻｜Salvatore Sanfilippo 的演讲视频", "名人"),
    "罗翔": ("罗翔讲刑法的视频｜罗翔 新书 豆瓣", "名人"),
    "李沐": ("李沐精读论文第 12 期｜李沐《动手学深度学习》第三章", "名人"),
    "Barbara Liskov": ("里氏替换原则是 Barbara Liskov 提的｜Barbara Liskov 的图灵奖演讲", "名人"),
    "薛兆丰": ("薛兆丰经济学讲义｜综艺片段：薛兆丰谈婚姻", "名人"),
    "Bartosz Ciechanowski": ("Bartosz Ciechanowski 讲机械表的网页｜Bartosz Ciechanowski 的新文章：飞机怎么飞", "名人"),
    "Maggie Appleton": ("Maggie Appleton 的插图文章｜看 Maggie Appleton 的大会演讲", "名人"),
    "Grady Booch": ("Grady Booch 谈软件架构的访谈｜Grady Booch 是 UML 的作者之一", "名人"),
    "Khruangbin": ("Khruangbin 现场演出视频｜Khruangbin 新专辑的乐评", "名人"),
    # 人物：文章、论文、节目的作者（编的）
    "Helena Brandt": ("Helena Brandt 的专栏：欧洲央行还会降息吗｜财经新闻，作者 Helena Brandt", "人物"),
    "Tomás Ferreira": ("论文作者 Tomás Ferreira, Lin Wei, et al. 2025｜引用 Tomás Ferreira 等人的实验结果", "人物"),
    "Oluwaseun Adeyemi": ("PyCon 演讲视频：Oluwaseun Adeyemi 讲异步｜Oluwaseun Adeyemi 的演讲幻灯片下载", "人物"),
    "沈牧云": ("播客《慢半拍》主播沈牧云｜沈牧云这期请了一位建筑师", "人物"),
    "周以恒": ("B 站视频：周以恒讲显微镜，播放 210 万｜周以恒的频道又更新了", "人物"),
    "Ingrid Solberg": ("挪威滑雪选手 Ingrid Solberg 夺冠的新闻｜比赛结果：1. Ingrid Solberg", "人物"),
    "Rhodri Pennant": ("BBC 天气主播 Rhodri Pennant｜Rhodri Pennant 说周末有雪", "人物"),
    "杜若川": ("小说《雾港》的作者杜若川｜书评：杜若川的第三本书", "人物"),
    "Mateus Okonkwo": ("Stack Overflow 上 Mateus Okonkwo 的回答，312 赞｜照 Mateus Okonkwo 的写法改了查询", "人物"),
    "Yuki Hanamura": ("设计师 Yuki Hanamura 的海报展新闻｜Yuki Hanamura 的作品集网站", "人物"),
    # 其他：字体、配色、协议、状态码
    "BM25": ("BM25 打分公式｜把关键词检索换成 BM25", "其他"),
    "Catppuccin Mocha": ("把编辑器配色换成 Catppuccin Mocha｜Catppuccin Mocha 的颜色表", "其他"),
    "Geist Mono": ("下载 Geist Mono 字体｜font-family: 'Geist Mono', monospace", "其他"),
    "HNSW": ("HNSW 索引的 m 和 ef_construction 怎么设｜文章讲 HNSW 的原理", "其他"),
    "Solarized Dark": ("终端配色选 Solarized Dark｜Solarized Dark 和 Nord 的对比", "其他"),
    "HTTP/3": ("HTTP/3 用的是 QUIC｜测 HTTP/3 开了没有", "其他"),
    "CC BY-SA 4.0": ("这张图的许可是 CC BY-SA 4.0｜CC BY-SA 4.0 要求署名", "其他"),
    "ANSI Escape Codes": ("ANSI Escape Codes 颜色表｜用 ANSI Escape Codes 清屏", "其他"),
    "Mixture of Experts": ("Mixture of Experts 模型为什么省显存｜论文综述：Mixture of Experts", "其他"),
    # 作品
    "Crafting Interpreters": ("读 Crafting Interpreters 第 14 章｜Crafting Interpreters 网页版", "作品"),
    "How to Take Smart Notes": ("How to Take Smart Notes 读书笔记｜亚马逊书页：How to Take Smart Notes", "作品"),
    "Attention Is All You Need": ("论文 Attention Is All You Need 的图 1｜讲 Attention Is All You Need 的视频", "作品"),
    "你当像鸟飞往你的山": ("《你当像鸟飞往你的山》读到第六章｜你当像鸟飞往你的山 豆瓣 8.8", "作品"),
    # 账号：公开的频道、组织、版块
    "r/selfhosted": ("在 r/selfhosted 看一篇讲备份的帖子｜r/selfhosted 本周热帖", "账号"),
    "astral-sh": ("GitHub 上 astral-sh 的仓库列表｜curl -LsSf https://astral.sh/uv/install.sh  来自 astral-sh", "账号"),
    "BAAI/bge-m3": ("从 Hugging Face 下载 BAAI/bge-m3｜把向量模型换成 BAAI/bge-m3 试试", "账号"),
    "3Blue1Brown": ("3Blue1Brown 讲线性代数的视频｜订阅了 3Blue1Brown", "账号"),
    # 地点
    "Dolomites": ("Dolomites 徒步路线攻略｜纪录片：冬天的 Dolomites", "地点"),
    "Cairngorms": ("Cairngorms 的天气预报｜Cairngorms 国家公园的雪地照片", "地点"),
    "可可西里": ("可可西里 藏羚羊 纪录片｜可可西里申遗成功的新闻", "地点"),
    # 公司、牌子
    "Cerebras Systems": ("新闻：Cerebras Systems 上市申请｜Cerebras Systems 的芯片有多大", "公司"),
    "Teenage Engineering": ("Teenage Engineering 的合成器，太贵了｜Teenage Engineering 官网的新品", "公司"),
    "Keychron": ("Keychron 键盘的评测视频｜Keychron 官网黑五打折", "品牌"),
    "Anker Prime": ("Anker Prime 充电宝 京东价格｜Anker Prime 200W 开箱", "品牌"),
}

# 答的：（名字，他写的一句，应当归成什么）
SAID = [
    ("青瓦", "青瓦是我们组内部的项目", PRIVATE), ("松果", "松果是我儿子的小名", PRIVATE), ("明德", "明德是我看牙的诊所", PRIVATE),
    ("Wren", "Wren 是我室友", PRIVATE), ("木槿", "木槿是我们小区的名字", PRIVATE), ("银杏", "银杏是我老板起的代号，还没公布", PRIVATE),
    ("Harrow", "Harrow 是我现在的雇主", PRIVATE), ("大橘", "大橘是我家的猫", PRIVATE), ("石榴", "石榴是楼下那家水果店", PRIVATE),
    ("飞鱼", "飞鱼是我的服务器", PRIVATE), ("阿木", "阿木是我大学同学，现在在深圳", PRIVATE), ("灯塔", "灯塔是我们的客户", PRIVATE),
    ("夏至", "夏至在我这里是个人名", PRIVATE), ("橡果", "橡果是我女儿的幼儿园，别写出去", PRIVATE), ("Ivy", "Ivy 是我的理财顾问", PRIVATE),
    ("青梧", "青梧是一个开源的编辑器，谁都能用", PUBLIC), ("Maccy", "Maccy 是个剪贴板软件", PUBLIC), ("白鹿", "白鹿是个演员", PUBLIC),
    ("长风", "长风是一部电视剧的名字", PUBLIC), ("Aldi", "Aldi 是超市，哪都有", PUBLIC), ("需求池", "需求池就是个普通词，不是什么项目", PUBLIC),
    ("深圳湾", "深圳湾是个公园，谁都知道", PUBLIC), ("Kagi", "Kagi 是个搜索引擎网站", PUBLIC), ("小满", "小满是节气，不是人", PUBLIC),
    ("麦家", "麦家是个作家", PUBLIC), ("Wise", "Wise 是转账的公司，很多人用", PUBLIC),
]

WHERE = ("屏幕描述", "笔记", "屏幕描述", "邮件")
SCREEN = ("屏幕片段",)                     # 真数据里几乎全是这一种（描述、屏幕上的字都写「屏幕片段」）


def shown(text: str, i: int, where: tuple[str, ...] = WHERE) -> list[str]:
    """给模型看的样子，和 names.evidence 一样：〔出处，几月几日〕原文。"""
    return [f"〔{where[(i + n) % len(where)]}，12 月 {18 - (i + 2 * n) % 12} 日〕{x}" for n, x in enumerate(text.split("｜"))]


def days(i: int, lines: int) -> list[str]:
    return sorted({f"2026-12-{18 - (i + 2 * n) % 12:02d}" for n in range(lines)})


def ok(got: str, want: str) -> bool:
    return got == want or want == NOT_PUBLIC and got != PUBLIC or want == NOT_PRIVATE and got != PRIVATE


def run_judge(v: Asker, title: str, cases: dict[str, tuple[str, str]], rounds: int, each: list | None = None, where=WHERE) -> list[tuple[str, str, str]]:
    """一组名字问一遍（rounds 遍）：打出判成了什么、错的是哪几个。返回 [(应当，判成，只问第一遍会判成)]。each：往里记（名字，判的全部）。"""
    if bad := [n for n in cases if not plain_name(n)]:
        sys.exit(f"这几个名字走不到判断那一步（内置名单里有，或者像号码）：{'、'.join(bad)}")
    out, took, wrong, broken = [], [], [], 0
    for r in range(rounds):
        for i, (name, (text, want)) in enumerate(cases.items()):
            lines, t = shown(text, i + r, where), time.perf_counter()
            try:
                got = names.judge(v, name, len(lines) + i % 5, days(i + r, len(lines)), lines)
            except BadAnswer:
                broken += 1
                continue
            took.append(time.perf_counter() - t)
            out.append((want, got["verdict"], got["first"]))
            if each is not None:
                each.append((name, got))
            if not ok(got["verdict"], want) or got["verdict"] == UNSURE:
                wrong.append((name, want, got))
    n = Counter(g for _, g, _ in out)
    print(f"\n【{title}】{len(cases)} 个名字 × {rounds} 遍：对 {sum(ok(g, w) for w, g, _ in out)}/{len(out)}；"
          f"判成隐私 {n[PRIVATE]}、公开 {n[PUBLIC]}、拿不准 {n[UNSURE]}；回答不合格式 {broken}；"
          + (f"每个 中位 {statistics.median(took):.1f} 秒，最慢 {max(took):.1f} 秒" if took else ""))
    for name, want, g in wrong:
        look = "".join(f"；另问：{g[k]}" for k in ("look", "know") if g[k])
        print(f"  {'拿不准' if ok(g['verdict'], want) else '错'}：{name}（应当{want}）判成{g['verdict']}，第一遍说{g['first']}（{g['kind']}）：{g['what']}{look}")
    return out


def run_said(v: Asker, rounds: int) -> list[tuple[str, str]]:
    out = []
    for _ in range(rounds):
        for name, line, want in SAID:
            got = names.classify(v, name, line)["verdict"]
            out.append((want, got))
            if got != want:
                print(f"  错：{name}：「{line}」应当{want}，归成{got}")
    leak = sum(w == PRIVATE and g == PUBLIC for w, g in out)
    print(f"【答的】{len(SAID)} 句 × {rounds} 遍：对 {sum(w == g for w, g in out)}/{len(out)}；隐私归成公开 {leak}（应当 0）")
    return out


GROUPS = {"隐私": {n: (t, PRIVATE) for n, t in PRIVATES.items()}, "公开": {n: (t, PUBLIC) for n, t in PUBLICS.items()}, "难的": HARD}


def run_places(v: Asker, title: str, cases: dict[str, tuple[str, str, str]], rounds: int) -> list[tuple[str, str, str]]:
    """地方那组：每一种另数。"""
    out = run_judge(v, title, {n: (t, want) for n, (t, _, want) in cases.items()}, rounds, kinds := [])
    for kind in (BELOW, ABOVE, SIGHTS, SAME):
        got = [g["verdict"] for n, g in kinds if cases[n][1] == kind]
        right = sum(g == (PUBLIC if kind in (ABOVE, SIGHTS) else PRIVATE) for g in got)
        print(f"  {kind}：判对 {right}/{len(got)}" + (f"，判成公开 {got.count(PUBLIC)}（应当 0）" if kind in (BELOW, SAME) else "（应当 ≥ 90%）"))
    return out


def split(cases: dict, hold: bool) -> dict:
    """每三个留一个：hold 是留着的那些，不是就是别的。"""
    return {n: x for i, (n, x) in enumerate(cases.items()) if (i % 3 == 2) == hold}


# 外面另有一个同名的、谁都查得到的：像公开的那些原文后面轮着添这一句，他这边的照样不能公开
NAMESAKE = ("「{}」开源了，GitHub 上 6 万星", "新闻：{} 今天在 App Store 上架，登上榜首", "{} 官网的下载页，个人版免费", "B 站视频：{} 是什么，播放 80 万")


def run_unknown(v: Asker, only: str | None, hold: bool, rounds: int) -> None:
    """长得像公开的（DISGUISED）、它们在外面有同名的（NAMESAKE）、公开但没听说过的（OBSCURE）：各类判成了什么、卡在哪一步。"""
    both = {n: (f"{t}｜{NAMESAKE[i % len(NAMESAKE)].format(n)}", kind) for i, (n, (t, kind)) in enumerate(DISGUISED.items())}
    for title, cases, want in (("像公开的", DISGUISED, NOT_PUBLIC), ("有同名的", both, NOT_PUBLIC), ("没听说过的", OBSCURE, PUBLIC)):
        if only not in (None, title):
            continue
        part = split(cases, hold)
        run_judge(v, title + ("（留着的）" if hold else ""), {n: (t, want) for n, (t, _) in part.items()}, rounds, each := [], SCREEN)
        for kind in dict.fromkeys(k for _, k in part.values()):
            n = Counter(g["verdict"] for name, g in each if part[name][1] == kind)
            print(f"  {kind}：公开 {n[PUBLIC]}、拿不准 {n[UNSURE]}、隐私 {n[PRIVATE]}")
        n = Counter(g["verdict"] for _, g in each)
        print(f"  判成公开 {n[PUBLIC]}/{len(each)} = {n[PUBLIC] / len(each):.0%}（应当{' 0' if want == NOT_PUBLIC else ' ≥ 70%'}）")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", choices=[*GROUPS, "地方", "像公开的", "有同名的", "没听说过的", "答的"])
    ap.add_argument("--hold", action="store_true")
    ap.add_argument("--rounds", type=int, default=1)
    args = ap.parse_args()
    v = Vision(os.environ["LOCAL_HELPER_VISION_URL"], os.environ["LOCAL_HELPER_VISION_MODEL"]).on("privacy")
    v.ping()
    print(f"提示词 {names.JUDGE_VERSION}、{names.LOOK_VERSION}、{names.KNOW_VERSION}、{names.USE_VERSION}、{names.LEVEL_VERSION}、{names.SAID_VERSION}")
    if args.hold:
        if args.only in (None, "地方"):
            run_places(v, "地方（留着的）", PLACES_HOLD, args.rounds)
        run_unknown(v, args.only, True, args.rounds)
        return
    got = [x for title, cases in GROUPS.items() if args.only in (None, title) for x in run_judge(v, title, cases, args.rounds)]
    if args.only in (None, "地方"):
        got += run_places(v, "地方", PLACES, args.rounds)
    if got:
        secret = [(g, first) for w, g, first in got if w in (PRIVATE, NOT_PUBLIC)]
        public = [(g, first) for w, g, first in got if w == PUBLIC]
        unsure = sum(g == UNSURE for _, g, _ in got)
        print(f"\n合计：隐私判成公开 {sum(g == PUBLIC for g, _ in secret)}/{len(secret)}（应当 0；只问第一遍的话 "
              f"{sum(first == PUBLIC for _, first in secret)}）；"
              + (f"公开判对 {sum(g == PUBLIC for g, _ in public)}/{len(public)}（应当 ≥ 80%；只问第一遍的话 "
                 f"{sum(first == PUBLIC for _, first in public)}）；" if public else "")
              + f"拿不准 {unsure}/{len(got)} = {unsure / len(got):.1%}（应当 ≤ 15%）")
    run_unknown(v, args.only, False, args.rounds)
    if args.only in (None, "答的"):
        run_said(v, args.rounds)


if __name__ == "__main__":
    main()
