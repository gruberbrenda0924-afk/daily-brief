# daily-brief · 我的每日选题信息源

一个跑在 GitHub 上的私人选题机器人：每天北京时间清晨自动抓取 The Atlantic / Aeon / Psyche / HBR / Greater Good 等 11 个源的最新文章，去重、按你的 12 个选题方向打分，生成一份可以直接拿去改短视频文案的日报。

**你每天只需要打开一个文件：`digests/日期.md`。**

---

## 一、它每天做什么

```
每天 05:30（北京时间）
        │
        ▼
GitHub Actions 启动（公开仓库免费）
        │
        ▼
scripts/collect.py
   1. 拉取 feeds.json 里全部 RSS / Atom
   2. 丢掉 30 天前的旧文、丢掉已推荐过的链接（state/seen.json）
   3. 用 topics.json 的 12 个方向给每篇打分
      · 关键词命中标题 ×3 分，命中摘要 ×1 分
      · 新鲜度最高 +3 分；标题带 "Why / How / The truth about" 一类钩子 +1.5
      · 每个源有基础权重（The Atlantic、Aeon、HBR = 3，Psychology Today = 1）
   4. 同一来源单日最多占 4 条，防止一个号霸榜
        │
        ▼
提交 digests/日期.md + digests/日期.json  →  GitHub 发邮件通知你
```

日报分三段：

1. **今日精选 Top N**：标题、来源、几天前、命中方向、**开头结构建议**、摘要、原文链接
2. **按选题方向分类**：今天「衰老与死亡」有几条、「领导力」有几条，一眼看出选题缺口
3. **各源动态**：哪个源挂了会明确标出，方便你修 `feeds.json`

---

## 二、上线：3 步，10 分钟

1. **建仓库**：GitHub 新建仓库 `daily-brief`，勾 **Public**（公开仓库的 Actions 完全免费；私有仓库每月 2000 分钟也够用）。
2. **上传文件**：把本目录全部文件传上去，一次 commit 即可。
3. **跑第一次**：仓库 → **Actions** 标签 → 左侧 `daily-digest` → **Run workflow**。
   - 若提示无权限写入：**Settings → Actions → General → Workflow permissions** 选 **Read and write permissions**，再跑一次。

之后每天 05:30 自动跑。GitHub 定时任务有 5–20 分钟延迟，属正常。

---

## 三、每天怎么用（别贪多）

1. 早上手机 GitHub App 收到提交通知，点开 `digests/最新日期.md`。
2. **只在前三条里挑一条**，其余当库存。选完就关掉——信息源的价值在于帮你做减法。
3. 把原文丢给 AI，按 `模板/短视频文案骨架.md` 里的结构出稿。
4. 想做长线的号：把选中的文章建成一个 **Issue**（标题=文章标题，标签=选题方向），放 Projects 看板，走「选题 → 写稿 → 拍摄 → 发布」。

---

## 四、按你的口味改（这是这套东西的真正价值）

### 加一个源：编辑 `feeds.json`

```json
{
  "name": "显示在日报里的名字",
  "url": "https://example.com/feed",
  "weight": 2.0,
  "note": "备注，你自己看"
}
```

找 RSS 的三个办法：

- 直接试 `站点域名/feed`、`/rss`、`/feed.xml`（本仓里 11 个源已实测可用，见文件里的 note）
- 站方没有 RSS：用 **RSSHub** 的现成路由，或用 Google News 兜底：
  `https://news.google.com/rss/search?q=site%3Aapa.org+when%3A7d&hl=en-US&gl=US&ceid=US%3Aen`
  （apa.org 官方 RSS 有反爬，只能用这种间接方式；注意 Google News 给的是跳转链接）
- 有些源只给相对链接：加一行 `"base": "https://hbr.org"` 就能拼成正确地址（HBR 就是这样）

### 改选题口味：编辑 `topics.json`

每个方向是一组英文关键词。**命中标题的词权重最高**，所以：

- 想让某方向更容易上榜 → 加几个会出现在标题里的词
- 想压掉某类噪音 → 删掉太泛的词（比如 `love`、`connection` 这种几乎每篇心理学文章都有的词，就是当前榜单偏「幸福与关系」的原因）
- 改完第二天生效，不用动代码

### 改数量与时效

```bash
python scripts/collect.py --top 15        # 每天推 15 条（默认 20）
python scripts/collect.py --max-age 14    # 只保留两周内的（默认 30 天）
```

改 `.github/workflows/daily.yml` 里的 `--top 20`，或改 `cron` 换推送时间（**UTC**，北京时间 = UTC+8）。

---

## 五、已知限制（先知道，别踩）

| 限制 | 说明 |
|---|---|
| 付费墙 | The Atlantic、HBR 付费内容只能拿到标题+摘要，够选题，不够写稿；写稿靠 AI 或你自己订阅 |
| HBR 官方 RSS 已关 | 走 Feedburner 老源，可能出现滞后或某天为空，属源的问题 |
| apa.org 返回反爬页 | 学术侧用 APS + Greater Good 替代；需要 APA 原文就手动搜 |
| 定时不准时 | GitHub 免费定时任务是“尽力而为”，高峰期晚 20 分钟正常 |
| 摘要质量 | 各源摘要长度不一，有些只有一句话——所以日报的定位是“发现选题”，不是“读完文章” |

---

## 六、想再进一步（按需，不急）

1. **推送到飞书/微信**：在 workflow 末尾加一步，用 `curl` 调群机器人 webhook（密钥放 `Settings → Secrets`）。
2. **AI 自动出 3 个开头**：在 `collect.py` 后接一次 LLM API（key 存 Secrets），对 Top 5 各生成 3 条 15 字以内的钩子标题。
3. **选题库**：把 Top 3 自动建成 Issue，配 `选题` / `已拍` / `已发` 三个标签 + Projects 看板，你的内容生产就闭环了。
4. **周报**：每周日跑一次 `--top 50`，生成“本周各方向热点分布”，用来调整账号内容配比。

---

## 目录结构

```
daily-brief/
├─ feeds.json                 信息源清单（加源改这里）
├─ topics.json                12 个选题方向与关键词（改口味改这里）
├─ scripts/collect.py         采集+打分+生成日报（纯标准库，零依赖）
├─ .github/workflows/daily.yml 每天定时跑
├─ digests/                   日报产物（md 人读 / json 给程序用）
├─ state/seen.json            已推荐过的链接，避免重复
└─ 模板/短视频文案骨架.md       选题→文案的结构模板
```
