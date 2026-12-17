# 全自动离线表格工具官网（Cloudflare Pages + GitHub Actions SEO 自动发文推流）

> **一句话架构**：单源公共核心 `src/core-engine.js` 驱动首页 + 3 个独立场景工具页免费体验，每周二/周五自动生成实测教程并通过部署验证后官方推流，正规平台（面包多主站优先，爱发电备用）全自动收款发 Pro 单文件。**0 固定服务器费、零外部运行依赖、付费 Pro 导出代码与公开仓 100% 物理隔离。**

---

## 5 分钟上线清单（只做这 4 步）

### 第 1 步：把付费 Pro 单文件上架到自动收款发货平台
- 在内部私有目录运行 `python D:\gemini-workspace\excel-doc-studio\build_pro.py` 确认最新 Pro 文件已生成于 `D:\gemini-workspace\excel-doc-studio\tools\表格离线合并与对账工具.html`（**严禁放入本公开网站仓库！**）。
- 上传至 **面包多主站（mbd.pub）**（首选，具体费率与提现规则以创作者后台实时规则为准；**爱发电**备用），标价 `¥29.9`，获取商品购买页链接，并务必用真实微信/支付宝自购或合规测试单完整验证一次「扫码付款 → 自动下载 `.html` → 断网双击运行」。

### 第 2 步：更新 `site.config.json` 中的生产参数
1. `site_url`：填入真实上线域名（**切勿保留占位 `your-site.pages.dev`**；注：`*.pages.dev` 在国内网络可达性与百度收录偏弱，实测后按需绑定独立域名）
2. `checkout_url_cn`：填入第 1 步的面包多真实商品页链接
3. `indexnow_key`：填入 32 位随机小写字母数字（如 `a1b2c3d4...`）

### 第 3 步：推送 GitHub 并配置 Secrets
1. 推送 `offline-tool-site/` 至 GitHub 仓库；
2. 在 **Settings → Secrets and variables → Actions** 新增：
   - 必填：`LLM_API_KEY`（个人自有 DeepSeek API Key）
   - 可选：`LLM_BASE_URL`（默认 `https://api.deepseek.com/v1`）、`LLM_MODEL`（默认 `deepseek-flash`）、`BAIDU_PUSH_URL`（百度搜索资源平台官方推送地址）
3. 首次可在 **Actions → Scheduled SEO Publish & Verified Search Push** 手动触发一次 `dry_run=true` 演练，以及 1 次真实烟测确认 `deepseek-flash` 正常返回 JSON。

### 第 4 步：绑定 Cloudflare Pages & 免费访问观测
1. Cloudflare 控制台 → **Workers & Pages → Pages → Connect to Git** 选中本仓库：
   - **Build command**：`python3 scripts/build_site.py`
   - **Build output directory**：`dist`
2. 在 Cloudflare Pages 项目后台 **Analytics → Web Analytics** 一键开启免费无 Cookie 访问统计（由 Cloudflare 边缘自动注入，不向源码添加外部脚本依赖）；并同步开通免费的 **Bing Webmaster Tools**。

---

## 本地构建与自动化验收命令

```powershell
# 1. 构建全站（输出首页 + 3 个场景页 + 教程库 + 404.html + sitemap.xml）
python scripts/build_site.py

# 2. 核心账目与 XLSX 回归测试（21 组脏数据与边界用例）
node tests/test_core_engine.mjs

# 3. 静态站、安全防泄漏与部署推流验证全链路测试（16 项，完全离线零外部请求）
python tests/test_site_pipeline.py
```
