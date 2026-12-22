"""人人都知道的软件、网站、公司、机构，和城市（秘书网关用，见 docs/秘书网关.md）。

NAMES：不换成代号的名字：本地模型列的实体、发出前再看一遍列的、对照表里已有的、屏幕描述和总结里认出的专有名词，
  命中的都不换（词典里写了的照换），也不用判断是不是隐私（secretary/names.py）。
CITIES：地级以上的城市、省、常见的外国城市和国家（中文、英文；中国的另加「市」「省」的写法）。城市不换（城市以下的照换），
  也在 NAMES 里。例外：本地模型列成人物的照换（叫「朝阳」「海东」的人），只在那个对话里换，不记进词典。
TITLES：连着名字说的称呼：列的名字带着它、去掉以后词典里有的，称呼留在外面（pseudonym.py）；露在外面不算漏（scripts/leak_eval.py）。
  名单是定死的（2026-12-20）。
ORDINARY_NAMES：本身是平常词的英文名、拼音名（may、will、grace……）：只在称呼、落款、标签后面才算是人（pseudonym.py 的 _ordinary）。
KIN：称呼、身份（妈妈、房东、班主任、Dr……）：不是名字，本地模型常列成实体；也在 NAMES 里。
COMMON_WORDS：卡、网页、订单、商品、服务这些东西的叫法。公开的名字后面跟着它们（「招行卡」「英国签证网站」「荣泰按摩椅」
  「Premier Inn Edinburgh City Centre」），或者整个只由它们拼成（「Standard Visitor visa」「Your Orders」、代码里的字段名
  「delivery_window」），不是名字，不换
  （pseudonym.py 的 common）。不放地方、单位的叫法（花园、学校、医院、Road、School）：拼上公开的名字，可能就是他住的、上的那一个。
PUBLIC_HOSTS：网址的主机在这里（精确相同，或者去掉 www. 后相同）的，留主机、换路径；不在的整个网址换成代号。
PUBLIC_DOMAINS：这些域名的任何子域名都算公共的。能让用户自己起子域名的平台（github.io、slack.com 的工作区、
  飞书、Notion 站点、SharePoint……）不放这里：子域名往往就是人名、公司名。
"""

from __future__ import annotations

NAMES = [n for line in """
微信、WeChat、企业微信、WeCom、QQ、QQ邮箱、QQ音乐、支付宝、Alipay、淘宝、Taobao、天猫、Tmall、京东、拼多多、美团、饿了么、大众点评
抖音、Douyin、TikTok、快手、小红书、微博、Weibo、知乎、Zhihu、豆瓣、Douban、B站、哔哩哔哩、Bilibili、百度、Baidu、百度网盘
高德地图、腾讯、Tencent、阿里巴巴、Alibaba、阿里云、Aliyun、字节跳动、ByteDance、飞书、Feishu、Lark、钉钉、DingTalk、网易、NetEase
网易云音乐、华为、Huawei、小米、Xiaomi、OPPO、vivo、联想、Lenovo、荣耀、比亚迪、BYD、蔚来、理想汽车、小鹏汽车、滴滴、携程、Trip.com
中国银行、工商银行、建设银行、农业银行、招商银行、交通银行、中国移动、中国联通、中国电信、顺丰、顺丰速运、SF Express、中通、圆通、韵达、菜鸟
12306、中国国航、Air China、东方航空、南方航空、国家电网、新华社、人民日报、央视、CCTV、通义千问、Qwen、文心一言、DeepSeek、Kimi、豆包
Apple、苹果、iPhone、iPad、Mac、MacBook、MacBook Pro、MacBook Air、Mac mini、iMac、Apple Watch、AirPods、macOS、iOS、iPadOS
Safari、Finder、Xcode、Keynote、iCloud、iMessage、FaceTime、App Store、Apple Music、Apple TV、Siri、Spotlight、访达、备忘录、系统设置
Mail、Notes、Preview、Contacts、Calendar、Reminders、Photos、预览、邮件、日历、提醒事项、照片
Google、谷歌、Gmail、Google Docs、Google Drive、Google Maps、Google Calendar、Google Meet、Chrome、Google Chrome、Android、YouTube
Gemini、Google Gemini、Google AI Studio、AI Studio、Vertex AI、Firebase、Colab、Google Cloud、DeepMind
Microsoft、微软、Windows、Microsoft Office、Microsoft Word、Excel、PowerPoint、Outlook、Microsoft Teams、OneDrive、OneNote
Azure、Bing、Microsoft Edge、Copilot、GitHub Copilot、LinkedIn、Skype、Xbox、Visual Studio、VS Code、VSCode、Visual Studio Code
Amazon、亚马逊、AWS、Amazon Web Services、Kindle、Alexa、Prime Video、Meta、Facebook、Instagram、WhatsApp、Messenger
OpenAI、ChatGPT、GPT-4、GPT-5、Codex、Anthropic、Claude、Claude Code、Mistral、Hugging Face、HuggingFace、Ollama、LM Studio
Perplexity、Midjourney、Stable Diffusion、Llama、Cursor、Windsurf、Replit、Groq、xAI、Grok
GitHub、GitLab、Bitbucket、Stack Overflow、StackOverflow、Reddit、Hacker News、Twitter、Wikipedia、维基百科、Medium、Substack
Netflix、Spotify、Disney+、Twitch、Discord、Slack、Zoom、Telegram、Signal、Viber、Snapchat、Pinterest、Tumblr、Quora
Notion、Obsidian、Evernote、Todoist、Trello、Asana、Jira、Confluence、Atlassian、Figma、Sketch、Canva、Miro、Airtable、Dropbox
Linear、Vercel、Netlify、Heroku、Cloudflare、DigitalOcean、Supabase、PlanetScale、MongoDB、Redis、PostgreSQL、Postgres、MySQL
SQLite、Elasticsearch、Kafka、RabbitMQ、Docker、Kubernetes、Terraform、Ansible、Jenkins、CircleCI、GitHub Actions、Sentry、Datadog
Grafana、Prometheus、Nginx、Apache、Linux、Ubuntu、Debian、Fedora、CentOS、FreeBSD、Unix、Bash、Zsh、Homebrew、npm、Yarn、pnpm
Python、Java、JavaScript、TypeScript、Node.js、Golang、Rust、Ruby、PHP、Swift、SwiftUI、Kotlin、C++、C#、.NET、Scala、Haskell
HTML、CSS、SQL、JSON、YAML、TOML、Markdown、LaTeX、React、Vue、Angular、Svelte、Next.js、Nuxt、Django、Flask、FastAPI、Ruby on Rails
Laravel、PyTorch、TensorFlow、Keras、NumPy、pandas、Jupyter、Anaconda、Conda、PyPI、Poetry、pytest、Pydantic、uvicorn、httpx
Git、iTerm、iTerm2、Terminal、终端、Warp、tmux、Vim、Neovim、Emacs、Sublime Text、JetBrains、IntelliJ IDEA、PyCharm、WebStorm
Android Studio、Firefox、Mozilla、Opera、Brave、Arc、DuckDuckGo、Yahoo、Yandex
Adobe、Photoshop、Illustrator、Premiere Pro、After Effects、Lightroom、Acrobat、Final Cut Pro、Logic Pro、GarageBand、iMovie
Steam、Epic Games、Nintendo、PlayStation、Sony、索尼、Samsung、三星、Dell、Intel、英特尔、AMD、NVIDIA、英伟达、Qualcomm、高通
TSMC、台积电、Tesla、特斯拉、SpaceX、Uber、Lyft、Airbnb、Booking.com、Expedia、PayPal、Stripe、Visa、Mastercard、American Express
Revolut、Monzo、IBM、Oracle、SAP、Salesforce、Shopify、eBay、Alibaba Cloud、Tencent Cloud、Huawei Cloud
BBC、CNN、Reuters、路透社、Bloomberg、彭博社、The Guardian、New York Times、纽约时报、Financial Times、The Economist
Wall Street Journal、华尔街日报
Screenpipe、Qwen Code、Open WebUI、Tailscale、ngrok、cloudflared、OpenCC、pypinyin、Presidio、gitleaks、pgvector、FFmpeg
AirDrop、Microsoft Remote Desktop、Remote Desktop、YouTube Kids、Minecraft、LEGO、乐高、Kindle Paperwhite、Clubcard、Nectar
NHS、HMRC、HM Revenue & Customs、DVLA、Home Office、GOV.UK、Royal Mail、Evri、DPD、DHL、UPS、FedEx、Parcelforce
UKVI、GWF、UAN、BRP、CAS、CoS、IHS、eVisa、EUSS、USCIS、SEVIS
Tesco、Sainsbury's、Asda、Morrisons、Waitrose、Aldi、Lidl、Co-op、Marks & Spencer、M&S、Boots、Argos、John Lewis、Currys
IKEA、Primark、Ocado、Deliveroo、Uber Eats、Just Eat、LNER、Avanti West Coast、Northern、TransPennine Express、National Rail
Trainline、TfL、Kwik Fit、Halfords、Admiral、Aviva、Direct Line、Barclays、HSBC、Lloyds、NatWest、Santander、Nationwide
Starling、Premier Inn、Travelodge、Expensify、Manchester City Council、Manchester Piccadilly、Edinburgh Waverley
Piccadilly、Waverley、Euston、Paddington、St Pancras、King's Cross
招行、工行、建行、农行、中行、交行
中国邮政、EMS、京东物流、圆通速递、中通快递、申通、韵达快递、极兔、德邦、铁路12306、中国东方航空、东航、国航、南航、一网通
屏幕使用时间、通讯录、Amazon.co.uk、LEGO City、Crayola、Rudy's Pizza、TDS、Tenancy Deposit Scheme、荣泰、杭州东站、杭州东
上海虹桥站、上海虹桥、北京南站、上海站、杭州站
希尔顿、万豪、洲际、喜来登、香格里拉、凯悦、假日酒店、如家、汉庭、全季、亚朵、锦江之星、维也纳酒店、7天酒店、Hilton、Marriott、Hyatt、Sheraton
InterContinental、Holiday Inn、Holiday Inn Express、Radisson、Novotel、Ibis、Best Western、Hampton by Hilton、DoubleTree
星巴克、Starbucks、瑞幸、肯德基、KFC、麦当劳、McDonald's、海底捞、必胜客、屈臣氏、Watsons、盒马、沃尔玛、家乐福、Costco、同仁堂
Costa、Costa Coffee、Pret、Pret A Manger、Nando's、Greggs、Caffè Nero、Pizza Express、Domino's、Specsavers、Superdrug、Holland & Barrett
Rotary Club、Lions Club、Beats、高德
丰田、本田、日产、宝马、奔驰、奥迪、福特、雪佛兰、凯迪拉克、别克、劳斯莱斯、宾利、保时捷、法拉利、兰博基尼、起亚、沃尔沃、路虎、捷豹、马自达
斯巴鲁、雷克萨斯、吉利、奇瑞、Toyota、Honda、Nissan、BMW、Mercedes-Benz、Audi、Ford、Volkswagen、Cadillac、Rolls-Royce、Porsche、Ferrari
Volvo、Land Rover、Jaguar、Mazda、Kia、Hyundai
""".split("\n") for n in line.split("、") if n]

TITLES = """Mr Mrs Ms Miss Dr Prof 先生 女士 小姐 老师 教练 医生 师傅 同学 妈妈 爸爸 奶奶 爷爷 阿姨 叔叔""".split()

ORDINARY_NAMES = """may will grace mark rose hope faith joy dawn summer autumn april june august art bill frank chase grant guy hunter miles page major rich
skip star sky stone king queen prince young long cook van trip don pat drew lane forest river temple paris china honey cherry candy sunny ginger amber ruby
jade pearl olive violet lily daisy iris ivy holly heather hazel crystal angel destiny charity harmony melody mercy patience trinity jack gene norm max sandy
sage sterling noble christian duke earl dean cliff lance dale glen reed robin wade ward pierce penny rocky misty mason porter cooper carter baker taylor
wanting siting dating timing naming dining lining mining mending tuning canning banning tanning pining tiling fanning gaming taxing linen linger woman women
human panda shine mango bingo he she you me man men song sun pan pen pin""".split()

KIN = """妈妈 爸爸 我妈 我爸 老妈 老爸 妈 爸 父亲 母亲 老婆 老公 妻子 丈夫 太太 先生 儿子 女儿 孩子 哥哥 姐姐 弟弟 妹妹 爷爷 奶奶
外公 外婆 姥姥 姥爷 岳父 岳母 公公 婆婆 叔叔 阿姨 舅舅 舅妈 姑姑 姑父 表妹 表弟 表哥 表姐 堂妹 堂弟 家人 家长 邻居 朋友 同事 同学
老板 领导 经理 房东 中介 班主任 老师 医生 牙医 护士 律师 会计 财务 司机 快递员 客服 先生 女士 小姐 mum mom dad
Dr Mr Mrs Ms Miss Prof Sir""".split()
NAMES += KIN

COMMON_WORDS = """
卡 储蓄卡 信用卡 借记卡 银行卡 会员卡 积分卡 礼品卡 购物卡 公交卡 交通卡 官网 网站 网页 主页 首页 页面 页 详情页 详情 订单 账单 发票
客服 热线 小程序 公众号 商城 旗舰店 官方 政府 代金券 优惠券 券 红包 积分 会员 签证 国际件 国际 件 快件 快递 运单 包裹 机票 车票 门票 外卖
按摩椅 手机 电脑 笔记本 耳机 平板 电视 冰箱 空调 洗衣机 扫地机 吸尘器 相机 手表 音箱 路由器 打印机 显示器 键盘 鼠标 充电器 积木 玩具 套装 消防站
游泳 钢琴 舞蹈 美术 绘画 书法 编程 围棋 篮球 足球 网球 羽毛球 跆拳道 英语 数学 奥数 少儿 成人 儿童 体验 试听 网课 补习
飞 到 至 经 你的 我的 他的 她的 自己的
card cards account website site web page app home homepage order orders your my voucher vouchers coupon gift renewal insurance car motor
policy quote visa visitor standard application online city centre center station fire airport terminal express extra superstore metro
central international store shop customer service services support team shared share public data backup budget report invoice receipt
statement delivery parcel tracking booking checkout basket offer to via window note
""".split()

_CN_CITIES = """
北京 上海 天津 重庆 香港 澳门 台北 高雄 台中 台南 新竹
石家庄 唐山 秦皇岛 邯郸 邢台 保定 张家口 承德 沧州 廊坊 衡水 太原 大同 阳泉 长治 晋城 朔州 晋中 运城 忻州 临汾 吕梁
呼和浩特 包头 乌海 赤峰 通辽 鄂尔多斯 呼伦贝尔 巴彦淖尔 乌兰察布 沈阳 大连 鞍山 抚顺 本溪 丹东 锦州 营口 阜新 辽阳 盘锦 铁岭
朝阳 葫芦岛 长春 吉林 四平 辽源 通化 白山 松原 白城 哈尔滨 齐齐哈尔 鸡西 鹤岗 双鸭山 大庆 伊春 佳木斯 七台河 牡丹江 黑河 绥化
南京 无锡 徐州 常州 苏州 南通 连云港 淮安 盐城 扬州 镇江 泰州 宿迁 杭州 宁波 温州 嘉兴 湖州 绍兴 金华 衢州 舟山 台州 丽水
合肥 芜湖 蚌埠 淮南 马鞍山 淮北 铜陵 安庆 黄山 滁州 阜阳 宿州 六安 亳州 池州 宣城 福州 厦门 莆田 三明 泉州 漳州 南平 龙岩 宁德
南昌 景德镇 萍乡 九江 新余 鹰潭 赣州 吉安 宜春 抚州 上饶 济南 青岛 淄博 枣庄 东营 烟台 潍坊 济宁 泰安 威海 日照 临沂 德州 聊城
滨州 菏泽 郑州 开封 洛阳 平顶山 安阳 鹤壁 新乡 焦作 濮阳 许昌 漯河 三门峡 南阳 商丘 信阳 周口 驻马店 武汉 黄石 十堰 宜昌 襄阳
鄂州 荆门 孝感 荆州 黄冈 咸宁 随州 长沙 株洲 湘潭 衡阳 邵阳 岳阳 常德 张家界 益阳 郴州 永州 怀化 娄底 广州 韶关 深圳 珠海 汕头
佛山 江门 湛江 茂名 肇庆 惠州 梅州 汕尾 河源 阳江 清远 东莞 中山 潮州 揭阳 云浮 南宁 柳州 桂林 梧州 北海 防城港 钦州 贵港 玉林
百色 贺州 河池 来宾 崇左 海口 三亚 三沙 儋州 成都 自贡 攀枝花 泸州 德阳 绵阳 广元 遂宁 内江 乐山 南充 眉山 宜宾 广安 达州 雅安
巴中 资阳 贵阳 六盘水 遵义 安顺 毕节 铜仁 昆明 曲靖 玉溪 保山 昭通 丽江 普洱 临沧 拉萨 日喀则 昌都 林芝 山南 那曲 西安 铜川
宝鸡 咸阳 渭南 延安 汉中 榆林 安康 商洛 兰州 嘉峪关 金昌 白银 天水 武威 张掖 平凉 酒泉 庆阳 定西 陇南 西宁 海东 银川 石嘴山
吴忠 固原 中卫 乌鲁木齐 克拉玛依 吐鲁番 哈密 大理 西双版纳 延边 喀什 伊犁 阿克苏 恩施 湘西
""".split()
_CN_PROVINCES = """
河北 山西 辽宁 吉林 黑龙江 江苏 浙江 安徽 福建 江西 山东 河南 湖北 湖南 广东 海南 四川 贵州 云南 陕西 甘肃 青海 台湾
""".split()
_CN_REGIONS = "内蒙古 广西 西藏 宁夏 新疆 内蒙古自治区 广西壮族自治区 西藏自治区 宁夏回族自治区 新疆维吾尔自治区".split()
_WORLD = [n for line in """
伦敦、London、曼彻斯特、曼城、Manchester、伯明翰、Birmingham、利物浦、Liverpool、利兹、Leeds、谢菲尔德、Sheffield、布里斯托、Bristol
纽卡斯尔、Newcastle、诺丁汉、Nottingham、莱斯特、Leicester、格拉斯哥、Glasgow、爱丁堡、Edinburgh、卡迪夫、Cardiff、贝尔法斯特、Belfast
牛津、Oxford、剑桥、Cambridge、约克、York、巴斯、Bath、布莱顿、Brighton、南安普顿、Southampton、费利克斯托、Felixstowe、考文垂、Coventry、阿伯丁、Aberdeen
巴黎、Paris、柏林、Berlin、慕尼黑、Munich、法兰克福、Frankfurt、汉堡、Hamburg、罗马、Rome、米兰、Milan、威尼斯、Venice、佛罗伦萨、Florence
马德里、Madrid、巴塞罗那、Barcelona、里斯本、Lisbon、阿姆斯特丹、Amsterdam、布鲁塞尔、Brussels、维也纳、Vienna、苏黎世、Zurich
日内瓦、Geneva、布拉格、Prague、布达佩斯、Budapest、华沙、Warsaw、斯德哥尔摩、Stockholm、哥本哈根、Copenhagen、奥斯陆、Oslo
赫尔辛基、Helsinki、都柏林、Dublin、雅典、Athens、伊斯坦布尔、Istanbul、莫斯科、Moscow、纽约、New York、洛杉矶、Los Angeles
旧金山、三藩市、San Francisco、西雅图、Seattle、波士顿、Boston、芝加哥、Chicago、华盛顿、Washington、拉斯维加斯、Las Vegas、迈阿密、Miami
休斯顿、Houston、多伦多、Toronto、温哥华、Vancouver、蒙特利尔、Montreal、墨西哥城、Mexico City、圣保罗、São Paulo
东京、Tokyo、大阪、Osaka、京都、Kyoto、首尔、Seoul、釜山、Busan、新加坡、Singapore、曼谷、Bangkok、吉隆坡、Kuala Lumpur
河内、Hanoi、胡志明市、Ho Chi Minh City、马尼拉、Manila、雅加达、Jakarta、迪拜、Dubai、阿布扎比、Abu Dhabi、多哈、Doha
新德里、New Delhi、德里、Delhi、孟买、Mumbai、班加罗尔、Bangalore、悉尼、Sydney、墨尔本、Melbourne、布里斯班、Brisbane
珀斯、Perth、奥克兰、Auckland、惠灵顿、Wellington、Taipei、Hong Kong、Macau、Beijing、Shanghai、Shenzhen、Guangzhou、Hangzhou
中国、China、英国、UK、United Kingdom、Britain、England、英格兰、Scotland、苏格兰、Wales、威尔士、Northern Ireland、北爱尔兰
美国、USA、US、United States、America、日本、Japan、韩国、Korea、法国、France、德国、Germany、意大利、Italy、西班牙、Spain
加拿大、Canada、澳大利亚、澳洲、Australia、新西兰、New Zealand、爱尔兰、Ireland、荷兰、Netherlands、瑞士、Switzerland、泰国、Thailand
越南、Vietnam、印度、India、俄罗斯、Russia、欧洲、Europe、亚洲、Asia
MAN、LHR、LGW、STN、LTN、EDI、GLA、BHX、LPL、BRS、NCL、PVG、SHA、PEK、PKX、SZX、HGH、CTU、HKG
""".split("\n") for n in line.split("、") if n]
CITIES = [*_CN_CITIES, *(c + "市" for c in _CN_CITIES), *_CN_PROVINCES, *(p + "省" for p in _CN_PROVINCES), *_CN_REGIONS, *_WORLD]
NAMES += CITIES

PUBLIC_DOMAINS = """
google.com googleapis.com gstatic.com googleusercontent.com youtube.com youtu.be ytimg.com gmail.com google.co.uk
apple.com icloud.com microsoft.com live.com office.com office365.com bing.com msn.com outlook.com windows.com
azure.com amazon.com amazon.co.uk amazonaws.com cloudfront.net wikipedia.org wikimedia.org
wiktionary.org mozilla.org python.org pypi.org npmjs.com nodejs.org rust-lang.org golang.org go.dev
docker.com kubernetes.io openai.com chatgpt.com anthropic.com claude.ai claude.com huggingface.co
baidu.com qq.com tencent.com taobao.com tmall.com alipay.com alibaba.com aliyun.com jd.com
bilibili.com zhihu.com weibo.com douban.com xiaohongshu.com douyin.com bytedance.com 163.com 126.com sina.com.cn
sohu.com ifeng.com xinhuanet.com people.com.cn cctv.com gov.cn gov.uk nhs.uk bbc.co.uk bbc.com cnn.com
reuters.com bloomberg.com nytimes.com theguardian.com ft.com economist.com wsj.com
stackoverflow.com stackexchange.com reddit.com redd.it ycombinator.com twitter.com x.com t.co
facebook.com fb.com instagram.com whatsapp.com linkedin.com netflix.com spotify.com twitch.tv discord.com
discord.gg telegram.org t.me zoom.us dropbox.com figma.com canva.com cloudflare.com
""".split()

PUBLIC_HOSTS = """
github.com gist.github.com raw.githubusercontent.com api.github.com docs.github.com
gitlab.com bitbucket.org medium.com substack.com notion.so slack.com app.slack.com
feishu.cn larksuite.com dingtalk.com atlassian.com trello.com asana.com linear.app
vercel.com netlify.com heroku.com render.com fly.io supabase.com planetscale.com
obsidian.md readthedocs.io readthedocs.org arxiv.org duckduckgo.com yahoo.com yandex.com
paypal.com stripe.com booking.com airbnb.com tripadvisor.com uber.com ebay.com shopify.com etsy.com
pinterest.com quora.com tumblr.com imdb.com
""".split()
