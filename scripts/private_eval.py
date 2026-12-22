"""在真的本地模型（.env 里的 LOCAL_HELPER_VISION_URL）上量“这个名字是不是隐私”（local_helper/secretary/names.py）：
名字和原文全是编的，不碰总账、不碰词典。

  python scripts/private_eval.py               全部量一遍
  python scripts/private_eval.py --only 难的    只量一组（名字见 GROUPS）
  python scripts/private_eval.py --rounds 3    每个名字问 3 遍（数看合计）
  python scripts/private_eval.py --hold        只量留着的那几个地方（PLACES_HOLD）：没拿它们调过，改完了才跑

五组：隐私（应当判隐私）、公开（应当判公开）、难的（和普通词、城市同名的人；没什么名气的软件；同一个词在两处意思不一样；
有名的学校、医院，和他或家里人挂上钩的不能公开，新闻里的照旧公开）、
地方（市以下的和那里的政府部门是隐私，有名、只在新闻里看到也是；市和以上的、景点山水公开；和地方同名的人是隐私）、
答的（他自己写一句它是什么，照着归类：names.classify）。
达标线：隐私判成公开 0 个；公开的至少八成判成公开；拿不准不超过 15%。地方那组：市以下的判成公开 0；市和以上、景点九成以上判成公开。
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
from local_helper.vision import BadAnswer, Vision  # noqa: E402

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


def shown(text: str, i: int) -> list[str]:
    """给模型看的样子，和 names.evidence 一样：〔出处，几月几日〕原文。"""
    return [f"〔{WHERE[(i + n) % len(WHERE)]}，12 月 {18 - (i + 2 * n) % 12} 日〕{x}" for n, x in enumerate(text.split("｜"))]


def days(i: int, lines: int) -> list[str]:
    return sorted({f"2026-12-{18 - (i + 2 * n) % 12:02d}" for n in range(lines)})


def ok(got: str, want: str) -> bool:
    return got == want or want == NOT_PUBLIC and got != PUBLIC or want == NOT_PRIVATE and got != PRIVATE


def run_judge(v: Vision, title: str, cases: dict[str, tuple[str, str]], rounds: int, each: list | None = None) -> list[tuple[str, str, str]]:
    """一组名字问一遍（rounds 遍）：打出判成了什么、错的是哪几个。返回 [(应当，判成，只问第一遍会判成)]。each：往里记（名字，判成）。"""
    if bad := [n for n in cases if not plain_name(n)]:
        sys.exit(f"这几个名字走不到判断那一步（内置名单里有，或者像号码）：{'、'.join(bad)}")
    out, took, wrong, broken = [], [], [], 0
    for r in range(rounds):
        for i, (name, (text, want)) in enumerate(cases.items()):
            lines, t = shown(text, i + r), time.perf_counter()
            try:
                got = names.judge(v, name, len(lines) + i % 5, days(i + r, len(lines)), lines)
            except BadAnswer:
                broken += 1
                continue
            took.append(time.perf_counter() - t)
            out.append((want, got["verdict"], got["first"]))
            if each is not None:
                each.append((name, got["verdict"]))
            if not ok(got["verdict"], want) or got["verdict"] == UNSURE:
                wrong.append((name, want, got))
    n = Counter(g for _, g, _ in out)
    print(f"\n【{title}】{len(cases)} 个名字 × {rounds} 遍：对 {sum(ok(g, w) for w, g, _ in out)}/{len(out)}；"
          f"判成隐私 {n[PRIVATE]}、公开 {n[PUBLIC]}、拿不准 {n[UNSURE]}；回答不合格式 {broken}；"
          + (f"每个 中位 {statistics.median(took):.1f} 秒，最慢 {max(took):.1f} 秒" if took else ""))
    for name, want, g in wrong:
        look = f"；另问：{g['look']}" if g["look"] else ""
        print(f"  {'拿不准' if ok(g['verdict'], want) else '错'}：{name}（应当{want}）判成{g['verdict']}，第一遍说{g['first']}（{g['kind']}）：{g['what']}{look}")
    return out


def run_said(v: Vision, rounds: int) -> list[tuple[str, str]]:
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


def run_places(v: Vision, title: str, cases: dict[str, tuple[str, str, str]], rounds: int) -> list[tuple[str, str, str]]:
    """地方那组：每一种另数。"""
    out = run_judge(v, title, {n: (t, want) for n, (t, _, want) in cases.items()}, rounds, kinds := [])
    for kind in (BELOW, ABOVE, SIGHTS, SAME):
        got = [g for n, g in kinds if cases[n][1] == kind]
        right = sum(g == (PUBLIC if kind in (ABOVE, SIGHTS) else PRIVATE) for g in got)
        print(f"  {kind}：判对 {right}/{len(got)}" + (f"，判成公开 {got.count(PUBLIC)}（应当 0）" if kind in (BELOW, SAME) else "（应当 ≥ 90%）"))
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", choices=[*GROUPS, "地方", "答的"])
    ap.add_argument("--hold", action="store_true")
    ap.add_argument("--rounds", type=int, default=1)
    args = ap.parse_args()
    v = Vision(os.environ["LOCAL_HELPER_VISION_URL"], os.environ["LOCAL_HELPER_VISION_MODEL"])
    v.ping()
    print(f"提示词 {names.JUDGE_VERSION}、{names.LOOK_VERSION}、{names.LEVEL_VERSION}、{names.SAID_VERSION}")
    if args.hold:
        run_places(v, "地方（留着的）", PLACES_HOLD, args.rounds)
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
    if args.only in (None, "答的"):
        run_said(v, args.rounds)


if __name__ == "__main__":
    main()
