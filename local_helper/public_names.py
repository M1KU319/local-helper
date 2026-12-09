"""人人都知道的软件、网站、公司（秘书网关用，见 docs/秘书网关.md）。

NAMES：攒词典候选时，命中的直接进「不换」；屏幕描述、总结里认出的专有名词命中的，最后一查不拿来拦。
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
""".split("\n") for n in line.split("、") if n]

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
