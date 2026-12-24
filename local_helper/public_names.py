"""人人都知道的软件、网站、公司、机构，和城市（秘书网关用，见 docs/秘书网关.md）。

NAMES：不换成代号的名字：本地模型列的实体、发出前再看一遍列的、对照表里已有的、屏幕描述和总结里认出的专有名词，
  命中的都不换（词典里写了的照换），也不用判断是不是隐私（secretary/names.py）。
CITIES：地级以上的城市、省、常见的外国城市和国家（中文、英文；中国的另加「市」「省」的写法）。城市不换（城市以下的照换），
  也在 NAMES 里。例外：本地模型列成人物的照换（叫「朝阳」「海东」的人），只在那个对话里换，不记进词典。
TITLES：连着名字说的称呼：列的名字带着它、去掉以后词典里有的，称呼留在外面（pseudonym.py）；露在外面不算漏（scripts/leak_eval.py）。
  名单是定死的（2026-12-20）。
NAME_WORDS：既有人拿来当名字、又是平常的词的英文词（may、will、grace……），PLAIN_NAMES：常用词表里只当人名的（pseudonym.py 的 _two_ways）。
RULES_CAPS、RULES、RULE_WORDS：法律、规定、标准、考试、证书、签证身份的缩写和名字，人人查得到（pseudonym.py 的 _rulebook，另按写法认「… Act 2015」「Section 21」「《民法典》」）。
KIN：称呼、身份（妈妈、房东、班主任、Dr……）：不是名字，本地模型常列成实体；也在 NAMES 里。
COMMON_WORDS：卡、网页、订单、商品这些东西的叫法：整个是一个这样的词，不是名字，不换；类别说不准的（其他），由一个公开的名字加这些词拼成的
  （「英国签证网站」）也不换（pseudonym.py 的 common）。不放行业、地方、单位的叫法（钢琴、少儿、Centre、Shop）：拼上公开的名字就是一家店。
TRADE_WORDS：行业、小店的叫法：只有整个就是这一个词（「team」「奥数」）才不换，不拿来拼。
LOCAL_TOO：和英国的镇、区，中国的区同名的城市：类别是地点、地址、机构时照换。
REGION_SHORT、CN_LATIN、UK_CITIES、WORLD_CITIES、STATES、CN_OFFICES、EN_OFFICES、AGENCIES、KIN_EN、DRUGS 这些：换掉以后云端答不准的公开名字，整个名字对上才算，
  怎么认见 open_names.py。它们不进 NAMES、CITIES。
PUBLIC_HOSTS、PUBLIC_DOMAINS：公开的网站：留主机、换路径；不在的整个网址换成代号。主机要整个对得上：就是它自己，或者前面只加了 SITE_PARTS 里的几段
  （www、docs、mail……）。别的子域名可能是用户自己起的（公司的会议室、店铺、存储桶、诊所、区政府），照换。
OWN_ZONES：子域名全由这个网站自己起、不会是哪个人哪家单位的，任何子域名都算。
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
TP-Link、D-Link、AT&T、T-Mobile、Coca-Cola、7-Eleven、Revolut、Monzo、IBM、Oracle、SAP、Salesforce、Shopify、eBay、Alibaba Cloud、Tencent Cloud、Huawei Cloud
BBC、CNN、Reuters、路透社、Bloomberg、彭博社、The Guardian、New York Times、纽约时报、Financial Times、The Economist
Wall Street Journal、华尔街日报
Screenpipe、Qwen Code、Open WebUI、Tailscale、ngrok、cloudflared、OpenCC、pypinyin、Presidio、gitleaks、pgvector、FFmpeg
1Password、Bitwarden、KeePass、KeePassXC、LastPass、Dashlane、NordPass、Proton Pass、Google Authenticator、Microsoft Authenticator、Authy、钥匙串、iCloud 钥匙串、Keychain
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

# 既有人拿来当名字、又是平常的词的英文词（月份、花、宝石、职业、动词……）：全文里每一处都问本机模型这一处是不是人（pseudonym.py 的 spots）
NAME_WORDS = frozenset("""will grace mark rose hope faith joy dawn summer autumn april june july august may art bill frank chase grant guy hunter miles rich drew pat don gene norm max
sandy sage sterling christian earl dean cliff lance dale glen reed robin wade ward pierce penny rocky misty mason porter cooper carter baker taylor honey
cherry candy sunny ginger amber jade pearl olive violet lily daisy iris ivy holly heather hazel crystal angel destiny charity harmony melody mercy patience
trinity jack nick rob sue bob carol eve jean jay ray sonny buddy chuck curt dusty ernest fern flora ford foster grey gray hank heath joey kit lane laurel opal
piper poppy rusty sally scout spencer tanner terry troy victor wayne winter willow clay brook brooke bud blake josh bella jasmine sky skye jewel tina gale
basil herb ace addison amity archer ash aspen aster aurora axel bailey barb barker bay bear beau beck bell belle berry beverly birdie bishop blaze bliss
blossom bobby bonny booker brad brandy breeze briar buck bunny buster butch cadence cash cassia cat cedar chance chandler chip clarity clark clover coco colt
constance cookie coral cricket dahlia dash deacon dee dick diamond dolly dot dove duke dutch easton easter ebony echo ember emerald emery faye fawn felicity
fisher flint florence flower forest forrest foxy freedom frost gail gem glory golden happy harper haven hawk hero honor honour hopper indigo ivory jasper jazz
jet jock journey julep juniper justice kelvin king kitty knight lacy lark lavender leaf liberty lilac linden lotus love lucky luna magnolia major mandy
margarita marina marsh marshal marshall mat maverick meadow midge milo minty missy mocha moon moose morgan myrtle nan nana noble nova oak ocean otter
page paige panda pansy parker peace peaches penn pepper perry petal petunia phoenix pip pippin pixie polly prince princess promise prudence quill queen
queenie rain rainbow randy raven red reef reggie rhyme ridge rio river rock rod roman rosemary rosy rowan ruby rue russet sabre sailor sapphire saturn scarlet
scarlett shade shadow sierra silver skip skipper snow snowy sparky sparrow spike star starry stone stormy storm sugar sweetie swan taffy tabby tansy tawny
teddy temperance tiger tilly timber tiny toffee topaz trip tulip unity valentine van verity viola walker wolf woody wren young zen""".split())
# 英文常用词表里只当人名、没有别的意思的：认得的人叫这个，照旧全换，不一处一处问
PLAIN_NAMES = frozenset("""aaron adam alan albert alex alexander alice allen amy anderson andre andrew andy ann anna anne anthony anton antonio arthur bart ben benjamin bernie beth
brian bruce carl carlos charles charlie charlotte chris christopher clinton craig daniel dave david davis diego donald edward elizabeth emily emma eric fran
francis francisco fred gary george gordon graham greg hal hamilton hans harris harrison harry harvey henry hillary howard hugh ian jackson jacob james jane
jason jeff jennifer jeremy jerry jess jessica jim jimmy joe john johnson jon jonathan jones jordan jose joseph joshua juan julia justin karen kate kelly ken
kevin kim kyle larry laura lawrence lee len leon lewis lin lincoln linda lisa lou louis lucas luis luke maria mario martin mary matt matthew michael michelle
mike mitch mitchell moore morris murray nancy nelson nicholas oliver patrick paul peter phil philip rachel ralph rebecca richard rick robert roger ron ross
roy russell ryan sam samuel sarah scott sean sharon sid simon smith sol stan stanley stephen steve steven stewart susan ted thomas tim tod todd tom tony val
victoria vincent virginia walter warren william williams wilson""".split())

RULES_CAPS = frozenset("""GDPR DPA PECR CCPA CPRA PIPL HIPAA FERPA FOIA FATCA CRS AML KYC CDD PSD2 SOX CPR FPR PACE POCA CIDRA COBRA ADA FMLA FCRA TCPA TUPE GPDO NPPF CDM COSHH RIDDOR PAYE IR CGT SDLT CIS MTD
NIC NICs HICBC ISA SIPP SMP SPP SSP SAP ESA PIP DLA NMW NLW NRPF ILR LTR FLR SET EUSS ETA ETIAS ESTA EES BRP BRC BNO CoS CAS ATAS IHS TB CIR TIE NIE VLS EHIC GHIC OPT CPT LMIA PGWP SOC SIC NACE UK EU EC PSC
LLP EPC EICR HMO LHA AST TDS DPS PCN MOT SORN HPI CE UKCA RoHS REACH PAT MSDS SDS FCC WEEE IELTS TOEFL TOEIC PTE GRE GMAT SAT ACT LSAT MCAT GCSE IGCSE IB BTEC NVQ HND HNC SQE LPC GDL PGCE QTS EAL EHCP EHC SEN
SEND CEFR HSK CET TEM PMP PRINCE2 CFA ACCA CPA CIMA CSCS DBS SAR DSAR LPA PCI""".split())
# 法律、规定的名字里常见、英文常用词表里没有的词（「Landlord and Tenant」「School Admissions Code」）
RULE_WORDS = frozenset("""landlord landlords tenancy tenancies lettings leasehold freehold admissions railway railways lawful byelaws renters renter homelessness licensing deregulation dismissal redundancy maternity paternity
parental flexible gambling obscene firearms trespass nuisance neighbourhood conveyancing probate wills guardianship adoption safeguarding pupils apprenticeships immigration nationality asylum citizenship settlement continuous residence
withholding stamp dividend inheritance bankruptcy insolvency arbitration limitation defamation copyright trademarks patents misrepresentation unfair resale hallmarking cosmetics allergens hygiene roadworthiness cycling pedestrians
parking penalty congestion toll drones aviation carriage baggage denied boarding package travel timeshare mortgage pensions auto enrolment statutory wages deductions garnishment eviction possession prescribed specific exceptional""".split())
RULES = """UK GDPR、EU GDPR、BN(O)、A-level、A level、AS-level、O-level、T-level、PCI DSS、Apostille、Hague Apostille、Deed Poll、Life in the UK、Life in the UK Test、IELTS for UKVI、IELTS Academic、IELTS General Training、Cambridge English
Skilled Worker、Skilled Worker visa、Health and Care Worker、Graduate Route、Graduate visa、Global Talent、High Potential Individual、Standard Visitor、Student Route、Student visa、Youth Mobility、Youth Mobility Scheme、Innovator Founder、Expansion Worker
Right to Work、Right to Rent、Settled Status、Pre-settled Status、Indefinite Leave to Remain、Leave to Remain、Money Claim Online、Self Assessment、Universal Credit、Child Benefit、Council Tax、Tax-Free Childcare、Statutory Sick Pay、National Insurance
Letters of Administration、Lasting Power of Attorney、Grant of Probate、Power of Attorney、Schengen、Highway Code、Brussels Regulation、Rome Statute、Warsaw Convention、Montreal Convention、Geneva Convention、Hague Convention、Incoterms
UK261、EU261、EC261、IR35、CET-4、CET-6
公司法、刑法、民法典、雅思、托福、四级、六级、专四、专八、海牙认证、个税汇算、个人所得税年度汇算、公证认证""".replace("\n", "、").split("、")

KIN = """妈妈 爸爸 我妈 我爸 老妈 老爸 妈 爸 父亲 母亲 老婆 老公 妻子 丈夫 太太 先生 儿子 女儿 孩子 哥哥 姐姐 弟弟 妹妹 爷爷 奶奶
外公 外婆 姥姥 姥爷 岳父 岳母 公公 婆婆 叔叔 阿姨 舅舅 舅妈 姑姑 姑父 表妹 表弟 表哥 表姐 堂妹 堂弟 家人 家长 邻居 朋友 同事 同学
老板 领导 经理 房东 中介 班主任 老师 医生 牙医 护士 律师 会计 财务 司机 快递员 客服 先生 女士 小姐 mum mom dad
Dr Mr Mrs Ms Miss Prof Sir""".split()
NAMES += KIN

COMMON_WORDS = """
卡 储蓄卡 信用卡 借记卡 银行卡 会员卡 积分卡 礼品卡 购物卡 公交卡 交通卡 官网 网站 网页 主页 首页 页面 页 详情页 详情 订单 账单 发票
客服 热线 小程序 公众号 官方 政府 代金券 优惠券 券 红包 积分 会员 签证 国际件 件 快件 快递 运单 包裹 机票 车票 门票 外卖
按摩椅 手机 电脑 笔记本 耳机 平板 电视 冰箱 空调 洗衣机 扫地机 吸尘器 相机 手表 音箱 路由器 打印机 显示器 键盘 鼠标 充电器 积木 玩具 套装
飞 到 至 经 你的 我的 他的 她的 自己的
card cards account website site web page app homepage order orders your my voucher vouchers coupon gift renewal insurance
policy quote visa visitor standard application online customer support shared share public data backup budget report invoice receipt
statement delivery parcel tracking booking checkout basket offer to via window note
""".split()

TRADE_WORDS = """
消防站 游泳 钢琴 舞蹈 美术 绘画 书法 编程 围棋 篮球 足球 网球 羽毛球 跆拳道 英语 数学 奥数 少儿 成人 儿童 体验 试听 网课 补习 国际 商城 旗舰店
car motor home city centre center station fire airport terminal express extra superstore metro central international store shop service services team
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

# ───────────── 整个名字对得上才算的大名单（open_names.py）：不进 NAMES、CITIES ─────────────
# NAMES、CITIES 会去掉空格、几个拼在一起认，还管着「哪些短写法不当成他认识的人和单位」；下面这些短、和人名撞的多，只用来定一个名字换不换。

REGION_SHORT = [n for line in """
沙特、阿联酋、波黑、刚果、刚果金、刚果布、多米尼加、特立尼达、巴新、北马其顿、马其顿、中国内地、内地、大陆、中国香港、中国澳门、中国台湾、港澳、港澳台、大不列颠、不列颠
欧洲经济区、东盟、海湾国家、中东、北美、南美、拉美、非洲、大洋洲、东欧、西欧、北欧、南欧、东亚、南亚、中亚、西亚、东南亚、加勒比、英联邦、申根区、申根国家、香港特别行政区、澳门特别行政区、俄联邦、内蒙
England and Wales、People's Republic of China、Republic of Korea、Russian Federation、Hong Kong SAR、Macao SAR、Macau SAR、Viet Nam
UAE、KSA、EU、EEA、UN、GB、U.K.、U.S.、U.S.A.、U.A.E.、PRC、NZ、ROI、DRC、Great Britain、British Isles、Republic of Ireland、Holland、Burma、Bosnia、Macedonia
Korea、Mainland China、Palestine、Vatican、Congo、Trinidad、Emirates、South East Asia、South Asia、East Asia、Central Asia、West Africa、East Africa、North Africa、Middle East
Latin America、Central America、European Economic Area、EFTA、ASEAN、Commonwealth、Schengen Area、Schengen、Schengen zone、申根
""".split("\n") for n in line.split("、") if n]

# 汉字的城市、省的拼音由程序算（open_names.py）；这里只写拼音算不对的和另有通行写法的
CN_LATIN = {zh: names.split("、") for zh, names in (line.split(" ", 1) for line in """
重庆 Chongqing、Chungking
香港 Hong Kong、Hongkong、HK
澳门 Macau、Macao
台北 Taipei
高雄 Kaohsiung
台中 Taichung
台南 Tainan
新竹 Hsinchu
台湾 Taiwan
广州 Guangzhou、Canton
呼和浩特 Hohhot、Huhehaote
鄂尔多斯 Ordos
呼伦贝尔 Hulunbuir、Hulun Buir
巴彦淖尔 Bayannur、Bayan Nur
乌兰察布 Ulanqab
哈尔滨 Harbin
齐齐哈尔 Qiqihar
乌鲁木齐 Urumqi、Ürümqi、Wulumuqi
克拉玛依 Karamay
吐鲁番 Turpan、Turfan
哈密 Hami、Kumul
喀什 Kashgar、Kashi
伊犁 Ili、Yili
阿克苏 Aksu
拉萨 Lhasa
日喀则 Shigatse、Xigaze
昌都 Chamdo、Qamdo
林芝 Nyingchi
山南 Shannan、Lhoka
那曲 Nagqu、Nagchu
吕梁 Lüliang、Lvliang、Lyuliang
六安 Lu'an
厦门 Xiamen、Amoy
长治 Changzhi
朝阳 Chaoyang
漯河 Luohe
陕西 Shaanxi
内蒙古 Inner Mongolia、Inner Mongolia Autonomous Region、Nei Mongol、Neimenggu
西藏 Tibet、Xizang、Tibet Autonomous Region、Xizang Autonomous Region
宁夏 Ningxia、Ningxia Hui Autonomous Region
新疆 Xinjiang、Xinjiang Uygur Autonomous Region、Xinjiang Uyghur Autonomous Region
广西 Guangxi、Guangxi Zhuang Autonomous Region
""".strip().split("\n"))}

# 英国有 city 地位的（中文是常见的译名）
UK_CITIES = [n for line in """
Armagh、Bangor、Bath、Belfast、Birmingham、Bradford、Brighton and Hove、Brighton、Hove、Bristol、Cambridge、Canterbury、Cardiff、Carlisle、Chelmsford、Chester、Chichester
Colchester、Coventry、Derby、Derry、Londonderry、Doncaster、Dundee、Dunfermline、Durham、Edinburgh、Ely、Exeter、Glasgow、Gloucester、Hereford、Inverness
Kingston upon Hull、Hull、Lancaster、Leeds、Leicester、Lichfield、Lincoln、Lisburn、Liverpool、London、Greater London、Manchester、Greater Manchester、Milton Keynes
Newcastle upon Tyne、Newcastle、Newport、Newry、Norwich、Nottingham、Oxford、Perth、Peterborough、Plymouth、Portsmouth、Preston、Ripon、Salford、Salisbury、Sheffield
Southampton、Southend-on-Sea、Southend、St Albans、St Asaph、St Davids、Stirling、Stoke-on-Trent、Stoke、Sunderland、Swansea、Truro、Wakefield、Wells
Winchester、Wolverhampton、Worcester、Wrexham、York、Aberdeen
布拉德福德、坎特伯雷、卡莱尔、切斯特、科尔切斯特、德比、唐卡斯特、邓迪、达勒姆、杜伦、伊利、埃克塞特、格洛斯特、赫里福德、因弗内斯、赫尔、兰开斯特、利奇菲尔德、林肯
米尔顿凯恩斯、纽波特、诺里奇、彼得伯勒、普利茅斯、朴茨茅斯、普雷斯顿、索尔福德、索尔兹伯里、特伦特河畔斯托克、斯托克、桑德兰、斯旺西、特鲁罗、韦克菲尔德
温彻斯特、伍尔弗汉普顿、伍斯特、雷克瑟姆、圣奥尔本斯、大伦敦、大曼彻斯特、斯特灵、珀斯
""".split("\n") for n in line.split("、") if n]

# 英国的郡和几个联合辖区：只用来认机关（「Kent County Council」「Thames Valley Police」），光写郡名不算
UK_COUNTIES = """
Bedfordshire、Berkshire、Buckinghamshire、Cambridgeshire、Cheshire、Cheshire East、Cheshire West and Chester、Cornwall、Cumbria、Derbyshire、Devon、Dorset、Durham、East Sussex
West Sussex、Sussex、Essex、Gloucestershire、Hampshire、Herefordshire、Hertfordshire、Isle of Wight、Kent、Lancashire、Leicestershire、Lincolnshire、Merseyside、Norfolk
North Yorkshire、South Yorkshire、West Yorkshire、East Riding of Yorkshire、Humberside、Northamptonshire、Northumberland、Northumbria、Nottinghamshire、Oxfordshire、Rutland、Shropshire、Somerset
Staffordshire、Suffolk、Surrey、Teesside、Tyne and Wear、Warwickshire、West Midlands、West Mercia、Thames Valley、Wiltshire、Worcestershire、Avon and Somerset、Devon and Cornwall
Dyfed-Powys、Gwent、North Wales、South Wales、Gwynedd、Powys、Pembrokeshire、Carmarthenshire、Fife、Highland、Aberdeenshire、Cleveland
""".strip().replace("\n", "、").split("、")

# 别国的首都和大城市，中英文（中文的另有 JioNLP 自带的世界地名表，open_names.py）
WORLD_CITIES = [n for line in """
阿姆斯特丹、Amsterdam、鹿特丹、Rotterdam、海牙、The Hague、乌得勒支、Utrecht、埃因霍温、Eindhoven、安特卫普、Antwerp、根特、Ghent、布鲁日、Bruges、卢森堡市、Luxembourg City
里昂、Lyon、马赛、Marseille、尼斯、Nice、图卢兹、Toulouse、波尔多、Bordeaux、里尔、Lille、斯特拉斯堡、Strasbourg、南特、Nantes、蒙彼利埃、Montpellier、戛纳、Cannes
科隆、Cologne、Köln、斯图加特、Stuttgart、杜塞尔多夫、Düsseldorf、莱比锡、Leipzig、德累斯顿、Dresden、汉诺威、Hanover、纽伦堡、Nuremberg、多特蒙德、Dortmund、埃森、Essen
不来梅、Bremen、波恩、Bonn、München、海德堡、Heidelberg、那不勒斯、Naples、都灵、Turin、博洛尼亚、Bologna、热那亚、Genoa、维罗纳、Verona、比萨、Pisa、巴勒莫、Palermo
瓦伦西亚、Valencia、塞维利亚、Seville、毕尔巴鄂、Bilbao、马拉加、Málaga、格拉纳达、Granada、萨拉戈萨、Zaragoza、波尔图、Porto、伯尔尼、Bern、巴塞尔、Basel、洛桑、Lausanne、卢塞恩、Lucerne
萨尔茨堡、Salzburg、格拉茨、Graz、因斯布鲁克、Innsbruck、科克、Cork、戈尔韦、Galway、利默里克、Limerick、哥德堡、Gothenburg、马尔默、Malmö、卑尔根、Bergen、奥胡斯、Aarhus、雷克雅未克、Reykjavík
克拉科夫、Kraków、Cracow、格但斯克、Gdańsk、弗罗茨瓦夫、Wrocław、波兹南、Poznań、罗兹、Łódź、布尔诺、Brno、布拉迪斯拉发、Bratislava、卢布尔雅那、Ljubljana、萨格勒布、Zagreb、斯普利特、Split
杜布罗夫尼克、Dubrovnik、贝尔格莱德、Belgrade、萨拉热窝、Sarajevo、斯科普里、Skopje、地拉那、Tirana、波德戈里察、Podgorica、普里什蒂纳、Pristina、索非亚、Sofia、布加勒斯特、Bucharest、基希讷乌、Chișinău
塞萨洛尼基、Thessaloniki、尼科西亚、Nicosia、瓦莱塔、Valletta、维尔纽斯、Vilnius、里加、Riga、塔林、Tallinn、基辅、Kyiv、Kiev、哈尔科夫、Kharkiv、敖德萨、Odesa、Odessa、利沃夫、Lviv、明斯克、Minsk
圣彼得堡、Saint Petersburg、新西伯利亚、Novosibirsk、叶卡捷琳堡、Yekaterinburg、喀山、Kazan、海参崴、符拉迪沃斯托克、Vladivostok
安卡拉、Ankara、伊兹密尔、Izmir、安塔利亚、Antalya、布尔萨、Bursa、第比利斯、Tbilisi、埃里温、Yerevan、巴库、Baku、阿斯塔纳、Astana、阿拉木图、Almaty、塔什干、Tashkent、撒马尔罕、Samarkand
比什凯克、Bishkek、杜尚别、Dushanbe、阿什哈巴德、Ashgabat、乌兰巴托、Ulaanbaatar、Ulan Bator、德黑兰、Tehran、马什哈德、Mashhad、巴格达、Baghdad、巴士拉、Basra、大马士革、Damascus、阿勒颇、Aleppo
贝鲁特、Beirut、安曼、Amman、耶路撒冷、Jerusalem、特拉维夫、Tel Aviv、利雅得、Riyadh、吉达、Jeddah、麦加、Mecca、麦地那、Medina、科威特城、Kuwait City、麦纳麦、Manama、马斯喀特、Muscat、萨那、Sanaa、沙迦、Sharjah
喀布尔、Kabul、伊斯兰堡、Islamabad、卡拉奇、Karachi、拉合尔、Lahore、费萨拉巴德、Faisalabad、拉瓦尔品第、Rawalpindi、白沙瓦、Peshawar、加尔各答、Kolkata、Calcutta、金奈、Chennai、海得拉巴、Hyderabad
艾哈迈达巴德、Ahmedabad、浦那、Pune、斋浦尔、Jaipur、苏拉特、Surat、勒克瑙、Lucknow、Bengaluru、Bombay、加德满都、Kathmandu、廷布、Thimphu、达卡、Dhaka、吉大港、Chittagong、科伦坡、Colombo、马累、Malé
仰光、Yangon、内比都、Naypyidaw、曼德勒、Mandalay、金边、Phnom Penh、暹粒、Siem Reap、万象、Vientiane、清迈、Chiang Mai、普吉、Phuket、芭提雅、Pattaya、岘港、Da Nang、海防、Haiphong、西贡、Saigon
槟城、Penang、新山、Johor Bahru、斯里巴加湾、Bandar Seri Begawan、宿务、Cebu、达沃、Davao、奎松城、Quezon City、泗水、Surabaya、万隆、Bandung、棉兰、Medan、巴厘岛、Bali、帝力、Dili
横滨、Yokohama、名古屋、Nagoya、札幌、Sapporo、福冈、Fukuoka、神户、Kobe、奈良、Nara、广岛、Hiroshima、仙台、Sendai、冲绳、Okinawa、那霸、Naha、川崎、Kawasaki、埼玉、Saitama
仁川、Incheon、大邱、Daegu、大田、Daejeon、光州、Gwangju、济州、济州岛、Jeju、平壤、Pyongyang
开罗、Cairo、亚历山大、Alexandria、吉萨、Giza、的黎波里、Tripoli、突尼斯市、Tunis、阿尔及尔、Algiers、拉巴特、Rabat、卡萨布兰卡、Casablanca、马拉喀什、Marrakesh、Marrakech、非斯、Fez
喀土穆、Khartoum、朱巴、Juba、亚的斯亚贝巴、Addis Ababa、阿斯马拉、Asmara、摩加迪沙、Mogadishu、内罗毕、Nairobi、蒙巴萨、Mombasa、坎帕拉、Kampala、基加利、Kigali、达累斯萨拉姆、Dar es Salaam、多多马、Dodoma
拉各斯、Lagos、阿布贾、Abuja、卡诺、Kano、伊巴丹、Ibadan、哈科特港、Port Harcourt、阿克拉、Accra、库马西、Kumasi、阿比让、Abidjan、达喀尔、Dakar、巴马科、Bamako、瓦加杜古、Ouagadougou、尼亚美、Niamey、科纳克里、Conakry
弗里敦、Freetown、蒙罗维亚、Monrovia、班珠尔、Banjul、洛美、Lomé、科托努、Cotonou、雅温得、Yaoundé、杜阿拉、Douala、利伯维尔、Libreville、金沙萨、Kinshasa、布拉柴维尔、Brazzaville、罗安达、Luanda
卢萨卡、Lusaka、哈拉雷、Harare、马普托、Maputo、利隆圭、Lilongwe、哈博罗内、Gaborone、温得和克、Windhoek、约翰内斯堡、Johannesburg、开普敦、Cape Town、比勒陀利亚、Pretoria、德班、Durban、塔那那利佛、Antananarivo、路易港、Port Louis
费城、Philadelphia、达拉斯、Dallas、奥斯汀、Austin、圣安东尼奥、San Antonio、凤凰城、Phoenix、圣地亚哥、San Diego、圣何塞、San Jose、San José、丹佛、Denver、亚特兰大、Atlanta、底特律、Detroit、波特兰、Portland、明尼阿波利斯、Minneapolis
匹兹堡、Pittsburgh、巴尔的摩、Baltimore、夏洛特、Charlotte、奥兰多、Orlando、坦帕、Tampa、圣路易斯、St Louis、堪萨斯城、Kansas City、纳什维尔、Nashville、孟菲斯、Memphis、新奥尔良、New Orleans、盐湖城、Salt Lake City
克利夫兰、Cleveland、辛辛那提、Cincinnati、哥伦布、Columbus、印第安纳波利斯、Indianapolis、密尔沃基、Milwaukee、萨克拉门托、Sacramento、檀香山、火奴鲁鲁、Honolulu、安克雷奇、Anchorage、New York City、NYC、LA、Washington DC、Washington D.C.、华盛顿特区
渥太华、Ottawa、卡尔加里、Calgary、埃德蒙顿、Edmonton、温尼伯、Winnipeg、魁北克城、Quebec City、哈利法克斯、Halifax、Montréal
瓜达拉哈拉、Guadalajara、蒙特雷、Monterrey、蒂华纳、Tijuana、坎昆、Cancún、危地马拉城、Guatemala City、特古西加尔巴、Tegucigalpa、马那瓜、Managua、巴拿马城、Panama City、哈瓦那、Havana、金斯敦、Kingston、太子港、Port-au-Prince
圣多明各、Santo Domingo、圣胡安、San Juan、西班牙港、Port of Spain、拿骚、Nassau、布里奇顿、Bridgetown、波哥大、Bogotá、麦德林、Medellín、卡利、Cali、卡塔赫纳、Cartagena、加拉加斯、Caracas、马拉开波、Maracaibo
基多、Quito、瓜亚基尔、Guayaquil、利马、Lima、库斯科、Cusco、拉巴斯、La Paz、圣克鲁斯、Santa Cruz、苏克雷、Sucre、亚松森、Asunción、蒙得维的亚、Montevideo、布宜诺斯艾利斯、Buenos Aires、科尔多瓦、Córdoba、罗萨里奥、Rosario
Santiago、瓦尔帕莱索、Valparaíso、里约热内卢、里约、Rio de Janeiro、Rio、巴西利亚、Brasília、萨尔瓦多市、Salvador、福塔莱萨、Fortaleza、贝洛奥里藏特、Belo Horizonte、累西腓、Recife、库里蒂巴、Curitiba、阿雷格里港、Porto Alegre、马瑙斯、Manaus
堪培拉、Canberra、阿德莱德、Adelaide、黄金海岸、Gold Coast、霍巴特、Hobart、达尔文、Darwin、凯恩斯、Cairns、基督城、克赖斯特彻奇、Christchurch、皇后镇、Queenstown、但尼丁、Dunedin、苏瓦、Suva、莫尔斯比港、Port Moresby
Genève、Praha、Wien、Firenze、Roma、Lisboa、Milano、Venezia、Napoli、Torino、Warszawa、København、Bruxelles、Den Haag、Tromsø
Vaduz、Andorra la Vella、Ramallah、Naypyitaw、Port Said、Luxor、Aswan、Nouakchott、Praia、Bissau、Yamoussoukro、Porto-Novo、Malabo、N'Djamena、Bangui、Bujumbura、Gitega、São Tomé、Moroni、Mbabane、Maseru
Honiara、Port Vila、Tarawa、Palikir、Majuro、Funafuti、Apia、Nuku'alofa、Belmopan、San Salvador、Basseterre、St John's、Roseau、Castries、St George's、Georgetown、Paramaribo、Nizhny Novgorod、Kaliningrad、Chandigarh、Chiang Rai
""".split("\n") for n in line.split("、") if n]

# 国家下面一级的州、省（和中国的省一样算公开）
STATES = [n for line in """
加州、加利福尼亚、加利福尼亚州、California、得州、德州、得克萨斯、德克萨斯、Texas、佛罗里达、佛州、Florida、纽约州、New York State、新泽西、New Jersey、麻省、马萨诸塞、Massachusetts、宾州、宾夕法尼亚、Pennsylvania
伊利诺伊、Illinois、俄亥俄、Ohio、密歇根、Michigan、佐治亚、弗吉尼亚、Virginia、西弗吉尼亚、West Virginia、北卡罗来纳、北卡、North Carolina、南卡罗来纳、South Carolina、华盛顿州、Washington State、俄勒冈、Oregon、内华达、Nevada
亚利桑那、Arizona、科罗拉多、Colorado、犹他、Utah、明尼苏达、Minnesota、威斯康星、Wisconsin、印第安纳、Indiana、田纳西、Tennessee、密苏里、Missouri、马里兰、Maryland、康涅狄格、康州、Connecticut、路易斯安那、Louisiana
阿拉巴马、Alabama、肯塔基、Kentucky、俄克拉荷马、Oklahoma、艾奥瓦、Iowa、堪萨斯、Kansas、内布拉斯加、Nebraska、新墨西哥、New Mexico、夏威夷、Hawaii、阿拉斯加、Alaska、爱达荷、Idaho、蒙大拿、Montana、怀俄明、Wyoming
北达科他、North Dakota、南达科他、South Dakota、阿肯色、Arkansas、密西西比、Mississippi、缅因、Maine、佛蒙特、Vermont、新罕布什尔、New Hampshire、罗得岛、Rhode Island、特拉华、Delaware、哥伦比亚特区、District of Columbia
安大略、安省、Ontario、魁北克、Quebec、Québec、不列颠哥伦比亚、卑诗、British Columbia、阿尔伯塔、艾伯塔、Alberta、曼尼托巴、Manitoba、萨斯喀彻温、Saskatchewan、爱德华王子岛、Prince Edward Island、纽芬兰、Newfoundland、纽芬兰与拉布拉多、Newfoundland and Labrador、育空、Yukon、努纳武特、Nunavut、北海道、Hokkaido、伦巴第、Lombardy、新斯科舍、Nova Scotia、新不伦瑞克、New Brunswick
新南威尔士、新州、New South Wales、NSW、维多利亚州、维州、Victoria、昆士兰、昆州、Queensland、西澳、西澳大利亚、Western Australia、南澳、南澳大利亚、South Australia、塔斯马尼亚、Tasmania、北领地、Northern Territory、首都领地
巴伐利亚、Bavaria、加泰罗尼亚、Catalonia、安达卢西亚、Andalusia、托斯卡纳、Tuscany、西西里、Sicily、普罗旺斯、Provence、诺曼底、Normandy、旁遮普、Punjab、喀拉拉、Kerala、古吉拉特、Gujarat、马哈拉施特拉、Maharashtra
""".split("\n") for n in line.split("、") if n]

# 和人名、姓同一个写法的地名：类别是地点、地址时才算公开；没说是什么（屏幕上认出的）、别的类别的照旧换。汉字城市的拼音另有一条规矩（PINYIN_PLAIN）
PEOPLE_TOO = [n for line in """
Kent、Devon、Dorset、Rutland、Fife、Highland、Georgia、Jordan、Chad、Israel、Kenya、Cuba、Dominica、Jersey、Malta、Samoa、Guinea、Holland、Jamaica、Sofia、Victoria、Santiago、Lima、Kingston、Austin、Dallas、Denver、Phoenix、Charlotte、Orlando
Lincoln、Chester、Preston、Lancaster、Bradford、Wells、Derby、Durham、Carlisle、Lisburn、Newport、Bangor、Ely、Hull、Hove、Stoke、Hereford、Winchester、Worcester、Stirling、Truro、Salisbury、Gloucester、Lichfield、Ripon、Plymouth
Portsmouth、Virginia、Montana、Tennessee、Indiana、Louisiana、Maryland、Alberta、Catalonia、Punjab、Alexandria、Valencia、Verona、Medina、Cairo、Adelaide、Darwin、Hobart、Bergen、Essen、Cork、Nice、Split、Lille、Bonn、Cannes
Pune、Surat、Kobe、Nara、Naha、Cali、Rosario、Salvador、Santa Cruz、San Juan、San Jose、San José、San Antonio、San Diego、Sucre、Rio、Córdoba、Columbus、Cleveland、Memphis、Halifax、Kano、Tunis、Riga、Hanover、Genoa、Pisa
Seville、Granada、Christchurch、Nassau、Lyon、Santo Domingo、Amman、Basel、Bern、Tripoli、Colombo、Medan、Davao、Cebu、Trinidad、Macedonia、Mali、Niger、Togo、Montserrat、Martinique、Bali、Malé、Mecca、Antalya、Kazan、Bursa
Aksu、Wakefield、Chichester、Derry、Cairns、Odessa、Asunción、Muscat、Palermo、Zaragoza、Bilbao、Porto、Monaco、Palau、Tonga、Armenia、Nevada、Havana、Lagos、Roma、Milano、Napoli、Praia
苏丹、文莱、汤加、马里、关岛、贝宁、万象、金边、安曼、海地、黑山、巴林、古巴、里昂、林肯、夏洛特、奥斯汀、索非亚、达尔文、伊利、德比、切斯特、达拉斯、亚历山大、安道尔、约旦、乍得、帕劳、尼斯、凯恩斯、哥伦布、利马、罗兹、卡利
丹佛、佐治亚、麦加、大田、光州、济州、川崎、奈良、神户、仙台、格林纳达、蒙大拿、里约、根特、新山、新州、维州、内地、大陆、万隆、阿曼、秘鲁、多哥、安哥拉、蒙古、斯托克、赫尔、普雷斯顿、索尔福德、布拉德福德、兰开斯特、达勒姆
维多利亚、亚伦、罗索、杜伦、邓迪、卡莱尔、克利夫兰、海防、仰光、仁川、吉达、马赛、马累、德班、费城、中东、南美、北美、东亚、南亚、西亚、中亚
""".split("\n") for n in line.split("、") if n]

# 两个字的城市、省的拼音常是人名（Xinyu、Yulin、Kaifeng、Weifang）：只有类别是地点、地址时才算公开；下面这些太有名，没说是什么也算
PINYIN_PLAIN = """
北京 上海 天津 重庆 深圳 广州 杭州 南京 苏州 常州 扬州 温州 福州 厦门 泉州 漳州 南昌 赣州 青岛 烟台 淄博 郑州 武汉 长沙 珠海 佛山 东莞 惠州 汕头 南宁 海口 成都 贵阳
昆明 西安 兰州 银川 沈阳 大连 长春 太原
辽宁 江苏 浙江 福建 江西 山东 湖北 广东 四川 贵州 陕西 甘肃 山西
""".split()

# 公开的地方后面跟着这些，就是那里的政府机关（open_names.py 的 office）；市以下的地方跟着的不算
CN_OFFICES = """
人民政府 政府 市政府 省政府 政府办公厅 政府办公室 市委 省委 人大常委会 政协 公安局 公安厅 公安局出入境管理局 公安局出入境管理支队 公安局出入境管理处 公安局车辆管理所 公安局交通警察支队
公安局交警支队 公安局交通管理局 出入境管理局 出入境管理处 出入境办证大厅 公安局出入境办证大厅 出入境接待大厅 公安局出入境接待大厅 车辆管理所 车管所 交警支队 交通警察支队 交通管理局 交警 公安 警方 税务局 税务局办税服务厅 办税服务厅 国家税务局 地方税务局 国税局 地税局
人力资源和社会保障局 人力资源和社会保障厅 人力资源社会保障局 人力资源社会保障厅 人社局 人社厅 社会保险事业管理中心 社会保险基金管理局 社会保险基金管理中心 社会保险管理局 社保局 社保中心
医疗保障局 医保局 医保中心 住房公积金管理中心 住房公积金中心 公积金管理中心 公积金中心 公积金 教育局 教育厅 教育委员会 教委 教育考试院 招生考试院 人事考试院 人才服务中心
民政局 民政厅 民政局婚姻登记处 卫生健康委员会 卫生健康委 卫健委 卫生局 疾病预防控制中心 疾控中心 市场监督管理局 市场监管局 市监局 工商局 工商行政管理局 药品监督管理局 知识产权局
规划和自然资源局 自然资源和规划局 自然资源局 自然资源厅 国土资源局 不动产登记中心 住房和城乡建设局 住房和城乡建设厅 住房和城乡建设委员会 住房保障和房产管理局 住建局 住建厅 住建委 房管局
交通运输局 交通运输厅 交通运输委员会 城市管理局 城市管理综合行政执法局 城管局 司法局 司法厅 财政局 财政厅 审计局 发展和改革委员会 发展和改革局 发改委 科学技术局 科学技术厅 科技局 科技厅
商务局 商务厅 商务委员会 经济和信息化局 文化和旅游局 文化和旅游厅 文旅局 文旅厅 体育局 统计局 生态环境局 生态环境厅 环保局 水务局 水利局 农业农村局 农业农村厅 应急管理局 消防救援支队 消防局
退役军人事务局 信访局 气象局 地震局 邮政管理局 通信管理局 海关 出入境边防检查总站 中级人民法院 高级人民法院 中级法院 中院 高院 人民检察院 检察院 仲裁委员会 劳动人事争议仲裁委员会
政务服务中心 行政服务中心 政务服务局 政务服务网 外事办公室 外办 侨办 档案馆 市政厅 市议会 议会 郡议会 警察局 警察厅 移民局 移民厅 总领事馆 总领馆 领事馆 大使馆 使馆 签证中心 签证申请中心
""".split()
EN_OFFICES = [n for line in """
City Council、County Council、Council、Metropolitan Council、City Hall、Town Hall、Combined Authority、City Government、State Government、Government、Provincial Government
Police、Police Department、Police Service、Constabulary、Fire Service、Fire Department、Fire Brigade、Fire and Rescue Service、Fire and Rescue、Ambulance Service、Magistrates' Court、Magistrates Court、Crown Court、County Court
High Court、Family Court、Register Office、Registry Office、Passport Office、Department of Education、Department of Health、Department of Transportation、Department of Motor Vehicles、Department of Revenue、Department of Finance
Department of Labor、DMV、Municipal Government、Municipal People's Government、People's Government、Public Security Bureau、PSB、Municipal Public Security Bureau、Tax Bureau、Tax Service、Education Bureau
Consulate、Consulate General、Embassy
""".split("\n") for n in line.split("、") if n]

# 国家一级的部门、监管机构、公共服务平台（全大写的缩写要大写才算）
AGENCIES = [n for line in """
Department for Work and Pensions、DWP、UK Visas and Immigration、UKVI、UKVCAS、Border Force、UK Border Force、Immigration Enforcement、HM Passport Office、HMPO、Passport Office、HM Treasury、Treasury
Driver and Vehicle Licensing Agency、Driver and Vehicle Standards Agency、DVSA、Companies House、HM Land Registry、Land Registry、Student Loans Company、SLC、Student Finance England、Student Finance、Student Finance Wales
Department for Education、DfE、Department for Transport、DfT、Department of Health and Social Care、DHSC、Ministry of Justice、MoJ、Ministry of Defence、MoD、Foreign Office、FCDO、Foreign, Commonwealth & Development Office
Department for Business and Trade、DBT、Defra、DEFRA、DCMS、DSIT、DLUHC、MHCLG、Cabinet Office、Office for National Statistics、ONS、Valuation Office Agency、VOA、HM Courts & Tribunals Service、HMCTS、HM Prison and Probation Service、HM Prison Service、Homes England、National Audit Office、Department for Levelling Up, Housing and Communities、Ministry of Housing, Communities and Local Government
Crown Prosecution Service、CPS、Serious Fraud Office、National Crime Agency、NCA、Action Fraud、Insolvency Service、Intellectual Property Office、IPO、UKIPO、Office of the Public Guardian、OPG、Official Receiver、The Gazette
Ofgem、Ofcom、Ofsted、Ofwat、Ofqual、Office for Students、OfS、Financial Conduct Authority、FCA、Prudential Regulation Authority、PRA、Bank of England、Financial Ombudsman Service、Financial Ombudsman、FOS、FSCS
Financial Services Compensation Scheme、Pensions Regulator、The Pensions Regulator、TPR、Pensions Ombudsman、MoneyHelper、Money and Pensions Service、Information Commissioner's Office、ICO、Competition and Markets Authority、CMA
Care Quality Commission、CQC、General Medical Council、GMC、General Dental Council、GDC、Nursing and Midwifery Council、NMC、General Pharmaceutical Council、GPhC、MHRA、Medicines and Healthcare products Regulatory Agency、NICE
National Institute for Health and Care Excellence、NHS England、NHS Scotland、NHS Wales、NHS Digital、NHS App、NHS 111、NHS Business Services Authority、NHSBSA、NHS Login、UK Health Security Agency、UKHSA、Public Health England
Health and Safety Executive、HSE、Environment Agency、Forestry Commission、Met Office、National Highways、Highways England、Network Rail、Transport for London、Transport for Greater Manchester、TfGM、Traffic Penalty Tribunal、Civil Aviation Authority、CAA
Planning Inspectorate、Valuation Tribunal、First-tier Tribunal、Employment Tribunal、Upper Tribunal、Supreme Court、Court of Appeal、Acas、ACAS、Citizens Advice、Citizens Advice Bureau、Housing Ombudsman、Property Ombudsman、The Property Ombudsman
Property Redress Scheme、Deposit Protection Service、DPS、mydeposits、Right to Rent、Law Society、The Law Society、Solicitors Regulation Authority、SRA、Bar Council、Legal Aid Agency、Legal Ombudsman、OISC、Immigration Advice Authority
Charity Commission、Electoral Commission、Equality and Human Rights Commission、Advertising Standards Authority、ASA、Trading Standards、National Trading Standards、TV Licensing、National Savings and Investments、NS&I、Premium Bonds
UCAS、UCAS Hub、UK ENIC、ENIC、Ecctis、British Council、IELTS、IELTS UKVI、JISC、QAA、UKRI、HESA、National Trust、English Heritage、British Library、British Museum、National Insurance、Universal Credit、Council Tax、PAYE、Self Assessment
Metropolitan Police、Metropolitan Police Service、Met Police、British Transport Police、BTP、Police Scotland、PSNI、Police Service of Northern Ireland、City of London Police、IOPC、DBS、Disclosure and Barring Service、ACRO、ACRO Criminal Records Office
Scottish Government、Welsh Government、Northern Ireland Executive、UK Government、HM Government、UK Parliament、Parliament、House of Commons、House of Lords、Downing Street、Revenue Scotland、Social Security Scotland、Transport Scotland、GOV.UK One Login、Government Gateway
英国内政部、内政部、英国签证与移民局、英国签证和移民局、英国税务海关总署、英国税务局、英国就业及退休保障部、英国外交部、英国财政部、英国教育部、英国卫生部、英格兰银行、英国央行、英国文化教育协会、英国文化协会、雅思、英国车管局、英国土地注册处
英国公司注册处、英国信息专员办公室、英国金融行为监管局、英国药监局、英国国民医疗服务体系、英国国家医疗服务体系、英国议会、英国政府、苏格兰政府、威尔士政府、伦敦警察厅、伦敦交通局、英国边防局、英国护照办公室、英国学生贷款公司
国务院、国务院办公厅、外交部、公安部、教育部、财政部、商务部、国防部、司法部、民政部、科学技术部、科技部、工业和信息化部、工信部、国家民委、国家安全部、人力资源和社会保障部、人力资源社会保障部、人社部、自然资源部、生态环境部
住房和城乡建设部、住建部、交通运输部、水利部、农业农村部、文化和旅游部、文旅部、国家卫生健康委员会、国家卫生健康委、国家卫健委、卫健委、退役军人事务部、应急管理部、中国人民银行、人民银行、央行、审计署、国家发展和改革委员会、国家发展改革委、国家发改委、发改委
国家税务总局、税务总局、海关总署、中国海关、国家市场监督管理总局、市场监管总局、国家金融监督管理总局、金融监管总局、中国证券监督管理委员会、中国证监会、证监会、银保监会、国家外汇管理局、外汇局、外汇管理局、国家知识产权局、国家药品监督管理局、国家药监局
国家医疗保障局、国家医保局、国家移民管理局、国家移民管理局政务服务平台、中华人民共和国国家移民管理局、中国公安部出入境管理局、国家出入境管理局、国家统计局、国家邮政局、国家铁路局、中国民用航空局、民航局、国家能源局、国家数据局、国家疾病预防控制局、中国疾控中心、国家档案局、国家网信办、网信办
国家互联网信息办公室、国家广播电视总局、广电总局、国家体育总局、国家语委、国家留学基金管理委员会、国家留学基金委、留学基金委、教育部留学服务中心、中国留学服务中心、留服中心、留学服务中心、CSCSE、教育部考试中心、教育部教育考试院、国家公务员局、国家信访局
最高人民法院、最高人民检察院、最高法、最高检、全国人大、全国人大常委会、全国政协、中国贸促会、中国国际贸易促进委员会、中国消费者协会、中国红十字会、中国残联、全国妇联、共青团中央、中国地震局、中国气象局、中央气象台、中国科学院、中国社会科学院、国家博物馆、国家图书馆
学信网、中国高等教育学生信息网、CHSI、个人所得税、个税、自然人电子税务局、电子税务局、国家政务服务平台、全国一体化政务服务平台、国家企业信用信息公示系统、企业信用信息公示系统、中国裁判文书网、裁判文书网、中国执行信息公开网、中国庭审公开网、交管12123、12123
国家医保服务平台、国家社会保险公共服务平台、掌上12333、12333、12315、12366、铁路客户服务中心、中国铁路、国铁集团、中国人事考试网、信用中国、中国人民银行征信中心、央行征信中心、征信中心、中国领事、中国领事服务网、12308、移民局12367、12367
中国签证申请服务中心、中国签证中心、中国签证申请中心、浙里办、随申办、粤省事、京通、国家反诈中心、数字人民币、国家自然科学基金委员会、国家自然科学基金委、国家标准化管理委员会、国家教育考试指导委员会、国家职业资格证书、普通话水平测试、全国大学英语四六级考试
Ministry of Foreign Affairs、MFA、Ministry of Public Security、MPS、National Immigration Administration、State Taxation Administration、Ministry of Education、Ministry of Finance、Ministry of Commerce、MOFCOM、People's Bank of China、PBOC、China Customs、General Administration of Customs、GACC
State Administration of Foreign Exchange、State Administration for Market Regulation、CSRC、NMPA、NDRC、MOHRSS、MIIT、Supreme People's Court、State Council、Chinese Service Center for Scholarly Exchange、Chinese Visa Application Service Centre、Chinese Visa Application Centre
USCIS、U.S. Citizenship and Immigration Services、US Citizenship and Immigration Services、Internal Revenue Service、IRS、Social Security Administration、SSA、State Department、Department of State、US Department of State、U.S. Department of State、Department of Homeland Security、DHS、CBP、Department of Motor Vehicles
Customs and Border Protection、US Customs and Border Protection、ICE、TSA、Transportation Security Administration、FBI、CIA、NSA、DEA、Department of Justice、DOJ、Department of Labor、DOL、Department of Education、Department of Health and Human Services、HHS、Medicare、Medicaid、FDA、Food and Drug Administration、CDC
Centers for Disease Control and Prevention、NIH、National Institutes of Health、EPA、FTC、Federal Trade Commission、FCC、SEC、Securities and Exchange Commission、FDIC、CFPB、Federal Reserve、FAA、NASA、NSF、USPS、US Postal Service、USPTO、National Visa Center、NVC、ESTA、SEVIS、SEVP、Global Entry、TSA PreCheck
Supreme Court of the United States、White House、Congress、Senate、House of Representatives、Veterans Affairs、Department of Veterans Affairs、HUD、OSHA、NYPD、LAPD、FDNY、CEAC、FAFSA、CSS Profile
美国国务院、国务院签证处、美国移民局、美国公民及移民服务局、美国国税局、国税局、美国社会保障局、美国国土安全部、国土安全部、美国海关、美国海关和边境保护局、美国食品药品监督管理局、美国药监局、美国疾控中心、美联储、美国司法部、联邦调查局、中央情报局、白宫、美国国会、美国国家签证中心
VFS Global、VFS、TLScontact、TLS Contact、BLS International、France-Visas、Capago、AXA Schengen、Schengen visa、申根签、申根签证、European Commission、European Parliament、European Central Bank、ECB、Europol、Frontex、ETIAS、EES、Entry/Exit System、Ausländerbehörde、Auswärtiges Amt、Bundesagentur für Arbeit
Finanzamt、Préfecture、OFII、URSSAF、Agenzia delle Entrate、Questura、Agencia Tributaria、Belastingdienst、DigiD、BAMF、Skatteverket、Migrationsverket、Finanstilsynet、Irish Immigration Service、INIS、Garda、An Garda Síochána、Revenue Commissioners、HSE Ireland、欧盟委员会、欧洲议会、欧洲央行、欧洲中央银行
IRCC、Immigration, Refugees and Citizenship Canada、Canada Revenue Agency、CRA、Service Canada、CBSA、RCMP、Australian Taxation Office、ATO、Department of Home Affairs、Medicare Australia、Services Australia、Centrelink、myGov、VETASSESS、Immigration New Zealand、INZ、Inland Revenue、IRD、加拿大移民局、加拿大税务局、澳大利亚税务局、澳洲移民局
Immigration Bureau of Japan、Immigration Services Agency、日本出入国在留管理厅、日本入管局、出入国在留管理厅、日本外务省、外务省、韩国法务部、Hong Kong Immigration Department、Immigration Department、香港入境事务处、入境处、香港入境处、澳门治安警察局、ICA、Ministry of Manpower、Singpass、新加坡移民局、新加坡人力部
World Health Organization、WHO、United Nations、UNESCO、UNICEF、UNHCR、IMF、World Bank、WTO、OECD、NATO、ICAO、IATA、Interpol、ILO、International Red Cross、Red Cross、Amnesty International、世界卫生组织、世卫组织、联合国、联合国教科文组织、联合国儿童基金会、国际货币基金组织、世界银行、世界贸易组织、世贸组织、经合组织、北约、国际刑警组织、红十字会
""".split("\n") for n in line.split("、") if n]

# 英文的亲属、称呼、身份：单独出现不是名字（列成人物也不换）；跟着名字的（「Father Brendan」）照旧
KIN_EN = [n for line in """
father、mother、parent、parents、husband、wife、spouse、partner、son、daughter、child、children、kids、brother、sister、siblings、grandfather、grandmother、grandparent、grandparents、grandpa、grandma、granddad、grandad、granny
grandson、granddaughter、grandchild、grandchildren、uncle、aunt、auntie、aunty、nephew、niece、cousin、stepfather、stepmother、stepdad、stepmum、stepson、stepdaughter、stepbrother、stepsister、half-brother、half-sister
godfather、godmother、father-in-law、mother-in-law、son-in-law、daughter-in-law、brother-in-law、sister-in-law、in-laws、fiancé、fiancée、boyfriend、girlfriend、ex-husband、ex-wife、mummy、daddy、mama、papa、dad、mum、mom
family、guardian、parent or guardian、parent/guardian、carer、next of kin、friend、neighbour、neighbor、flatmate、roommate、housemate、colleague、boss、manager、landlord、landlady、tenant、letting agent
teacher、tutor、headteacher、headmaster、headmistress、doctor、dentist、nurse、midwife、pharmacist、optician、GP、solicitor、lawyer、barrister、accountant、driver、babysitter、nanny、childminder
fr、rev、revd、reverend、vicar、rabbi、dr、mr、mrs、ms、miss、mx、prof、professor、sir、madam、ma'am、sir/madam、dear sir、dear madam、dear sir/madam、mr and mrs、mum and dad
""".split("\n") for n in line.split("、") if n]

# 药名（通用名）的词尾，前面至少几个字母、几个字；和人名撞的词尾（-vir、-mab、西林、韦）写得长一点
DRUG_ENDS_EN = """tinib ciclib rafenib parib zomib lisib statin prazole conazole nidazole bendazole sartan pril dipine olol alol floxacin mycin micin cycline cillin penem azepam azolam triptan coxib gliptin gliflozin glutide
umab ximab zumab limab clovir navir buvir mivir tegravir ciclovir previr fenac profen oxetine traline triptyline apine peridone idone setron lukast terol tropium thiazide semide xaban gatran grelor ogrel fibrate dronate
platin taxel rubicin abine cept asone olone onide tadine rizine tidine sulfan formin glitazone codone morphone barbital curium curonium stigmine toin""".split()
DRUG_ENDS_ZH = """替尼 非尼 他汀 沙坦 洛尔 地平 拉唑 康唑 硝唑 达唑 霉素 环素 沙星 培南 单抗 列汀 列净 鲁肽 格鲁肽 曲坦 昔布 西泮 唑仑 替丁 洛韦 他韦 那韦 福韦 卡韦 布韦 帕韦 拉西坦 司琼 鲁司特 美特罗 莫特罗 卡特罗 溴铵 沙班 加群
格瑞洛 膦酸钠 他滨 紫杉醇 他赛 比星 西汀 舍曲林 替林 氮平 哌酮 必利 双胍 格列酮 洛芬 芬酸 昔康 拉嗪 他定 米松 尼松 尼松龙 噻嗪 塞米 内酯 肝素 胰岛素 巴比妥 可待因 普利""".split()
DRUGS = [n for line in """
aspirin、paracetamol、acetaminophen、ibuprofen、codeine、co-codamol、co-amoxiclav、morphine、tramadol、fentanyl、oxycodone、gabapentin、pregabalin、amitriptyline、diazepam、zopiclone、melatonin、sertraline、citalopram、escitalopram
venlafaxine、duloxetine、mirtazapine、lithium、levothyroxine、thyroxine、liothyronine、carbimazole、metformin、insulin、gliclazide、semaglutide、tirzepatide、liraglutide、warfarin、heparin、clopidogrel、digoxin、amiodarone、furosemide、spironolactone
finasteride、dutasteride、sildenafil、tadalafil、tamsulosin、salbutamol、budesonide、beclometasone、prednisolone、prednisone、hydrocortisone、dexamethasone、betamethasone、methotrexate、azathioprine、sulfasalazine、hydroxychloroquine、colchicine
allopurinol、isotretinoin、tretinoin、adapalene、minoxidil、clobetasone、loratadine、cetirizine、fexofenadine、chlorphenamine、loperamide、lactulose、omeprazole、naproxen、nitrofurantoin、trimethoprim、penicillin、flucloxacillin、cefalexin
cefuroxime、ceftriaxone、cefixime、vancomycin、aciclovir、acyclovir、oseltamivir、ivermectin、mebendazole、folic acid、ferrous sulfate、ferrous fumarate、vitamin D、vitamin C、vitamin B12、progesterone、oestrogen、estradiol、levonorgestrel、desogestrel
methylphenidate、lisdexamfetamine、atomoxetine、lamotrigine、levetiracetam、carbamazepine、sodium valproate、valproate、phenytoin、topiramate、haloperidol、olanzapine、quetiapine、risperidone、aripiprazole、clozapine、donepezil、memantine、levodopa
losartan、hyoscine、cyclizine、terbinafine、permethrin、buspirone、indapamide、alendronic acid、bisoprolol
tamoxifen、letrozole、anastrozole、Ozempic、Wegovy、Mounjaro、Saxenda、Viagra、Cialis、Nurofen、Calpol、Panadol、Tylenol、Advil、Voltarol、Ventolin、Piriton、Piriteze、Gaviscon、Imodium、Lemsip、Strepsils、Prozac、Zoloft、Lipitor、Xarelto、Eliquis、Keytruda、Herceptin、Humira、Paxlovid、Tamiflu、EpiPen
阿司匹林、对乙酰氨基酚、扑热息痛、布洛芬、双氯芬酸、萘普生、曲马多、吗啡、可待因、芬太尼、加巴喷丁、普瑞巴林、褪黑素、佐匹克隆、二甲双胍、胰岛素、格列美脲、格列齐特、阿卡波糖、左甲状腺素、左甲状腺素钠、优甲乐、甲巯咪唑、丙硫氧嘧啶
华法林、氯吡格雷、地高辛、胺碘酮、呋塞米、螺内酯、氢氯噻嗪、硝酸甘油、非那雄胺、西地那非、他达拉非、坦索罗辛、沙丁胺醇、布地奈德、孟鲁司特、泼尼松、甲泼尼龙、地塞米松、氢化可的松、甲氨蝶呤、硫唑嘌呤、羟氯喹、秋水仙碱、别嘌醇、非布司他
异维A酸、米诺地尔、氯雷他定、西替利嗪、左西替利嗪、扑尔敏、氯苯那敏、蒙脱石散、洛哌丁胺、乳果糖、阿莫西林、氨苄西林、哌拉西林、青霉素、头孢、头孢克肟、头孢呋辛、头孢曲松、头孢拉定、头孢克洛、头孢地尼、头孢丙烯、阿奇霉素、奥司他韦、阿昔洛韦、利巴韦林、伊维菌素
阿苯达唑、叶酸、硫酸亚铁、维生素C、维生素D、维生素B12、黄体酮、雌二醇、左炔诺孕酮、优思明、哌甲酯、专注达、托莫西汀、拉莫三嗪、卡马西平、丙戊酸钠、丙戊酸、苯妥英钠、奥氮平、喹硫平、利培酮、阿立哌唑、氯氮平、碳酸锂、氟西汀、帕罗西汀、艾司西酞普兰、西酞普兰
文拉法辛、度洛西汀、米氮平、安非他酮、多奈哌齐、美金刚、左旋多巴、他莫昔芬、来曲唑、阿那曲唑、替尔泊肽、伟哥、万艾可、芬必得、泰诺、散利痛、开瑞坦、吗丁啉、多潘立酮、莫沙必利、思密达、妈富隆、毓婷、拜新同、立普妥、波立维、倍他乐克、络活喜、易瑞沙、泰瑞沙
连花清瘟、板蓝根、藿香正气水、藿香正气、双黄连、感冒灵、999感冒灵、小柴胡、六味地黄丸、速效救心丸、复方丹参滴丸、云南白药、红霉素软膏、莫匹罗星、百多邦、达克宁、开塞露、健胃消食片、益生菌、缬沙坦、氯沙坦、替格瑞洛、红霉素、非诺贝特、苯扎贝特、曲安奈德、利多卡因、莫米松、泰诺林
""".split("\n") for n in line.split("、") if n]

# 和英国的镇、伦敦的区同名的外国城市，和别的城市的区同名的中国城市（「朝阳」多半是北京的朝阳区）。「朝阳市」这样带着「市」的不在里面
LOCAL_TOO = """
Kingston、Halifax、Boston、Washington、Wellington、Christchurch、Victoria、Alexandria、Richmond、Hamilton、Melbourne、Portland、Maryland、金斯顿、金斯敦、哈利法克斯
朝阳、中山、大同、资阳
""".strip().replace("\n", "、").split("、")

# 子域名不是用户起的：谷歌、苹果这些只有自家的产品；维基是语言；service.gov.uk 是英国中央政府的各项服务
OWN_ZONES = """
google.com google.co.uk gstatic.com youtube.com apple.com microsoft.com bing.com wikipedia.org wikimedia.org wiktionary.org mozilla.org python.org
rust-lang.org nodejs.org openai.com anthropic.com service.gov.uk bbc.co.uk bbc.com
""".split()

PUBLIC_DOMAINS = """
googleapis.com youtu.be ytimg.com gmail.com icloud.com live.com office.com office365.com msn.com outlook.com windows.com azure.com amazon.com amazon.co.uk
pypi.org npmjs.com golang.org go.dev docker.com kubernetes.io chatgpt.com claude.ai claude.com huggingface.co
baidu.com qq.com tencent.com taobao.com tmall.com alipay.com alibaba.com aliyun.com jd.com bilibili.com zhihu.com weibo.com douban.com xiaohongshu.com
douyin.com bytedance.com 163.com 126.com sina.com.cn sohu.com ifeng.com xinhuanet.com people.com.cn cctv.com 12306.cn
gov.uk nhs.uk legislation.gov.uk ons.gov.uk hmrc.gov.uk metoffice.gov.uk nationalarchives.gov.uk parliament.uk gov.scot gov.wales england.nhs.uk digital.nhs.uk 111.nhs.uk
gov.cn nia.gov.cn mfa.gov.cn mps.gov.cn moe.gov.cn mohrss.gov.cn customs.gov.cn chinatax.gov.cn stats.gov.cn
cnn.com reuters.com bloomberg.com nytimes.com theguardian.com ft.com economist.com wsj.com
stackoverflow.com stackexchange.com reddit.com redd.it ycombinator.com twitter.com x.com t.co facebook.com fb.com instagram.com whatsapp.com linkedin.com
netflix.com spotify.com twitch.tv discord.com discord.gg telegram.org t.me zoom.us dropbox.com figma.com canva.com cloudflare.com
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

# 公开的网站自己起的子域名：看名字就知道是网站的一块，不是谁的
SITE_PARTS = frozenset("""
www www2 www3 m mobile wap h5 web app apps api docs doc help support service developer developers dev blog blogs status account accounts login signin auth id sso my old new np
mail email calendar drive maps map news sports music video videos photos images image img static assets cdn download downloads store shop pay play learn community forum forums
about careers jobs search translate console cloud dashboard platform studio hub portal meet chat books scholar policies privacy security secure open mp weixin work y v
pan tieba baike zhidao wenku fanyi zhuanlan space live item detail list cart order trade buyer member passport kyfw en zh zh-cn zh-tw de fr es it ja ko ru pt nl us uk cn hk
""".split())
