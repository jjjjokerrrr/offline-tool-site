#!/usr/bin/env python3
"""
零依赖 SEO 静态站生成器（直接输出 dist/ 目录供 Cloudflare Pages 部署）
生成内容：
- dist/index.html（首页：单源免费体验版工具 + 3 大场景入口 + Pro 对比转化区 + 教程网格 + JSON-LD）
- dist/tools/<slug>/index.html（3 个独立场景工具页：reconcile / merge-dedup / csv-gbk-fix）
- dist/guides/index.html 与 dist/guides/<slug>/index.html（SEO 实用教程库与独立文章页）
- dist/404.html（禁用 Cloudflare Pages 默认 SPA 200 回退，保障 SEO 与部署验证准确性）
- dist/sitemap.xml & dist/robots.txt & dist/_headers & 可选 IndexNow 验证文件
"""

from __future__ import annotations

import html
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT_DIR / "site.config.json"
ARTICLES_DIR = ROOT_DIR / "content" / "articles"
SCENARIOS_PATH = ROOT_DIR / "content" / "scenarios.json"
HOME_TOOL_PATH = ROOT_DIR / "templates" / "home_tool.html"
CORE_ENGINE_PATH = ROOT_DIR / "src" / "core-engine.js"
DIST_DIR = ROOT_DIR / "dist"


BASE_CSS = """
:root {
  --bg: #f8fafc; --card: #ffffff; --text: #0f172a; --muted: #64748b;
  --border: #e2e8f0; --primary: #2563eb; --primary-hover: #1d4ed8; --primary-soft: #eff6ff;
  --ok-bg: #ecfdf5; --ok-text: #047857; --warn-bg: #fffbeb; --warn-text: #b45309;
  --err-bg: #fef2f2; --err-text: #b91c1c; --purple-bg: #f5f3ff; --purple-text: #6d28d9;
  --review-bg: #fff1f2; --review-text: #be123c;
}
* { box-sizing: border-box; }
body { margin: 0; font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif; background: var(--bg); color: var(--text); line-height: 1.65; }
a { color: var(--primary); text-decoration: none; }
a:hover { text-decoration: underline; }
.nav { background: #fff; border-bottom: 1px solid var(--border); position: sticky; top: 0; z-index: 20; }
.nav-inner { max-width: 1120px; margin: 0 auto; padding: 12px 20px; display: flex; justify-content: space-between; align-items: center; gap: 14px; flex-wrap: wrap; }
.nav-brand { font-weight: 800; font-size: 16px; color: var(--text); }
.nav-links { display: flex; gap: 16px; align-items: center; font-size: 14px; font-weight: 600; flex-wrap: wrap; }
.container { max-width: 1120px; margin: 0 auto; padding: 24px 20px 56px; }
.container.narrow { max-width: 840px; }

.btn { display: inline-flex; align-items: center; gap: 6px; padding: 9px 15px; border-radius: 10px; border: 1px solid var(--border); background: #fff; color: var(--text); font-size: 13.5px; font-weight: 700; cursor: pointer; text-decoration: none; transition: all 0.15s; }
.btn:hover { background: #f1f5f9; text-decoration: none; }
.btn-primary { background: var(--primary); border-color: var(--primary); color: #fff; }
.btn-primary:hover { background: var(--primary-hover); }
.btn-pro { background: linear-gradient(135deg, #0f172a, #1e3a8a); border-color: #1e3a8a; color: #fff; }
.btn-pro:hover { opacity: 0.93; }
.btn-ghost { border-color: transparent; background: transparent; color: var(--muted); }
.btn-sm { padding: 6px 11px; font-size: 12.5px; }
.pill-ok { display: inline-block; background: var(--ok-bg); color: var(--ok-text); border: 1px solid #a7f3d0; font-size: 12px; font-weight: 700; padding: 4px 10px; border-radius: 999px; }

.tool-shell { background: #fff; border: 1px solid var(--border); border-radius: 18px; padding: 24px; box-shadow: 0 8px 28px rgba(15, 23, 42, 0.05); margin-bottom: 26px; }
.tool-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 18px; flex-wrap: wrap; margin-bottom: 18px; }
.hero-title { margin: 10px 0 6px; font-size: 24px; line-height: 1.3; }
.hero-sub { margin: 0; font-size: 13.5px; color: var(--muted); max-width: 680px; }
.hero-actions { display: flex; gap: 10px; flex-wrap: wrap; }
.tabs { display: inline-flex; background: #e2e8f0; padding: 4px; border-radius: 12px; margin-bottom: 16px; gap: 4px; flex-wrap: wrap; }
.tab-btn { border: none; background: transparent; padding: 8px 18px; border-radius: 9px; font-size: 13.5px; font-weight: 700; color: #475569; cursor: pointer; }
.tab-btn.active { background: #fff; color: var(--primary); box-shadow: 0 2px 6px rgba(15,23,42,0.08); }
.tab-pane { display: none; }
.tab-pane.active { display: block; }
.dropzone { border: 2px dashed #cbd5e1; border-radius: 14px; padding: 24px 16px; text-align: center; background: #f8fafc; cursor: pointer; transition: all 0.15s; }
.dropzone:hover, .dropzone.dragover { border-color: var(--primary); background: var(--primary-soft); }
.dropzone strong { display: block; font-size: 14.5px; }
.dropzone span { font-size: 12.5px; color: var(--muted); }
.dropzone.compact { padding: 18px 12px; }
.two-col { display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }
@media (max-width: 760px) { .two-col { grid-template-columns: 1fr; } }
.file-list { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; }
.file-chip { background: #f8fafc; border: 1px solid var(--border); padding: 5px 10px; border-radius: 8px; font-size: 12.5px; display: inline-flex; align-items: center; gap: 6px; }
.file-chip button { border: none; background: #fee2e2; color: #b91c1c; border-radius: 50%; width: 18px; height: 18px; cursor: pointer; font-weight: 700; }
.controls { display: flex; flex-wrap: wrap; gap: 12px; align-items: center; background: #f8fafc; border: 1px solid var(--border); border-radius: 12px; padding: 12px 14px; margin-top: 12px; font-size: 13px; }
.ctrl-group { display: inline-flex; align-items: center; gap: 6px; }
select, input[type="number"] { border: 1px solid #cbd5e1; border-radius: 7px; padding: 5px 8px; font-size: 12.5px; background: #fff; }
.kpi-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(145px, 1fr)); gap: 10px; margin-bottom: 12px; }
.kpi { background: #f8fafc; border: 1px solid var(--border); border-radius: 11px; padding: 10px 12px; }
.kpi.clickable { cursor: pointer; }
.kpi.selected { border: 2px solid var(--primary); background: var(--primary-soft); }
.kpi small { display: block; font-size: 12px; color: var(--muted); }
.kpi strong { font-size: 18px; }
.kpi.review strong { color: var(--review-text); } .kpi.ok strong { color: var(--ok-text); } .kpi.warn strong { color: var(--warn-text); } .kpi.err strong { color: var(--err-text); } .kpi.purple strong { color: var(--purple-text); }
.summary-bar { display: flex; flex-wrap: wrap; gap: 14px; background: var(--primary-soft); border: 1px solid #bfdbfe; border-radius: 10px; padding: 10px 14px; margin-bottom: 12px; font-size: 13px; }
.warn-box { background: #fff1f2; border: 1px solid #fecdd3; color: #9f1239; padding: 10px 14px; border-radius: 10px; font-size: 13px; margin-bottom: 12px; }
.warn-box ul { margin: 6px 0 0; padding-left: 18px; }
.limit-banner { background: #fffbeb; border: 1px solid #fde68a; color: #92400e; padding: 10px 14px; border-radius: 10px; font-size: 13px; margin-bottom: 12px; }
.compare-box { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin-bottom: 16px; }
@media (max-width: 760px) { .compare-box { grid-template-columns: 1fr; } }
.compare-item { border-radius: 10px; padding: 12px 14px; font-size: 13px; border: 1px solid var(--border); }
.compare-item.bad { background: var(--err-bg); border-color: #fecaca; color: #991b1b; }
.compare-item.good { background: var(--ok-bg); border-color: #a7f3d0; color: #065f46; }
.export-bar { display: flex; flex-wrap: wrap; gap: 10px; margin-bottom: 12px; }
.table-wrap { max-height: 360px; overflow: auto; border: 1px solid var(--border); border-radius: 10px; }
table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
th, td { text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--border); white-space: nowrap; }
thead th { position: sticky; top: 0; background: #eff6ff; color: #1e3a8a; }
.badge { padding: 2px 7px; border-radius: 6px; font-size: 11.5px; font-weight: 700; }
.b-review { background: var(--review-bg); color: var(--review-text); } .b-ok { background: var(--ok-bg); color: var(--ok-text); } .b-warn { background: var(--warn-bg); color: var(--warn-text); } .b-err { background: var(--err-bg); color: var(--err-text); } .b-purple { background: var(--purple-bg); color: var(--purple-text); }
.empty-tip { text-align: center; padding: 26px 16px; color: var(--muted); font-size: 13.5px; }

.pro-section { background: linear-gradient(135deg, #0f172a 0%, #1e293b 100%); color: #f8fafc; border-radius: 18px; padding: 28px; margin-bottom: 28px; }
.pro-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 20px; margin-top: 18px; }
@media (max-width: 760px) { .pro-grid { grid-template-columns: 1fr; } }
.tier-card { background: rgba(255,255,255,0.06); border: 1px solid rgba(255,255,255,0.14); border-radius: 14px; padding: 20px; }
.tier-card.featured { background: rgba(37,99,235,0.18); border-color: #60a5fa; }
.tier-card h3 { margin: 0 0 6px; font-size: 18px; }
.price { font-size: 28px; font-weight: 800; margin: 8px 0 12px; }
.price small { font-size: 13px; font-weight: 500; color: #cbd5e1; }
.tier-card ul { margin: 0 0 16px; padding-left: 18px; font-size: 13.5px; color: #e2e8f0; }
.tier-card li { margin-bottom: 6px; }

.section-head { display: flex; justify-content: space-between; align-items: baseline; margin: 28px 0 14px; gap: 12px; flex-wrap: wrap; }
.section-head h2 { margin: 0; font-size: 20px; }
.guide-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(300px, 1fr)); gap: 16px; }
.guide-card { background: #fff; border: 1px solid var(--border); border-radius: 14px; padding: 18px; display: flex; flex-direction: column; justify-content: space-between; transition: transform 0.15s, box-shadow 0.15s; }
.guide-card:hover { transform: translateY(-2px); box-shadow: 0 8px 22px rgba(15,23,42,0.06); }
.guide-card h3 { margin: 0 0 8px; font-size: 16px; line-height: 1.4; }
.guide-card p { margin: 0 0 12px; font-size: 13px; color: var(--muted); }
.guide-meta { font-size: 12px; color: #94a3b8; }

.article-box { background: #fff; border: 1px solid var(--border); border-radius: 16px; padding: 28px 30px; margin-bottom: 24px; }
.article-box h1 { margin: 8px 0 12px; font-size: 26px; line-height: 1.35; }
.article-box h2 { margin: 24px 0 10px; font-size: 19px; color: #0f172a; }
.article-box p { margin: 0 0 12px; font-size: 15px; color: #334155; }
.cta-inline { background: var(--primary-soft); border: 1px solid #bfdbfe; border-radius: 14px; padding: 18px 20px; margin: 24px 0; display: flex; justify-content: space-between; align-items: center; gap: 14px; flex-wrap: wrap; }
.faq-item { border-top: 1px solid var(--border); padding: 12px 0; }
.faq-item strong { display: block; margin-bottom: 4px; font-size: 14.5px; }
.faq-item p { margin: 0; font-size: 14px; color: #475569; }
.footer { border-top: 1px solid var(--border); padding: 22px 20px; text-align: center; font-size: 12.5px; color: var(--muted); background: #fff; }
.toast { position: fixed; right: 20px; bottom: 20px; background: #0f172a; color: #fff; padding: 10px 15px; border-radius: 10px; font-size: 13px; opacity: 0; transform: translateY(10px); pointer-events: none; transition: all 0.2s; z-index: 99; }
.toast.show { opacity: 1; transform: translateY(0); }
"""


def load_config() -> dict:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))


def load_articles() -> list[dict]:
    articles: list[dict] = []
    if not ARTICLES_DIR.exists():
        return articles
    for path in sorted(ARTICLES_DIR.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        articles.append(data)
    articles.sort(key=lambda a: (a.get("published_at", ""), a.get("slug", "")), reverse=True)
    return articles


def load_scenarios() -> list[dict]:
    if not SCENARIOS_PATH.exists():
        return []
    data = json.loads(SCENARIOS_PATH.read_text(encoding="utf-8-sig"))
    return data.get("scenarios", [])


def get_limits(cfg: dict) -> tuple[int, int, int]:
    fl = cfg.get("free_limits", {})
    merge_max_files = int(fl.get("merge_max_files", fl.get("max_files", 2)))
    merge_max_rows = int(fl.get("merge_max_rows", fl.get("max_rows", 50)))
    reconcile_preview_rows = int(fl.get("reconcile_preview_rows", 10))
    return merge_max_files, merge_max_rows, reconcile_preview_rows


def safe_json_for_script(obj: object) -> str:
    return json.dumps(obj, ensure_ascii=False).replace("</", "<\\/")


def render_tool_widget(
    cfg: dict,
    *,
    hero_h1: str,
    hero_lead: str,
    default_tab: str,
    demo_dataset: dict,
    extra_demo_note: str = "",
) -> str:
    merge_max_files, merge_max_rows, reconcile_preview_rows = get_limits(cfg)
    core_js = CORE_ENGINE_PATH.read_text(encoding="utf-8").replace("</script>", "<\\/script>")
    tpl = HOME_TOOL_PATH.read_text(encoding="utf-8")
    return (
        tpl.replace("/* __CORE_ENGINE_JS__ */", core_js)
        .replace("__MERGE_MAX_FILES__", str(merge_max_files))
        .replace("__MERGE_MAX_ROWS__", str(merge_max_rows))
        .replace("__RECONCILE_PREVIEW_ROWS__", str(reconcile_preview_rows))
        .replace("__PRO_PRICE__", html.escape(cfg["pro_price_cn"]))
        .replace("__HERO_H1__", html.escape(hero_h1))
        .replace("__HERO_LEAD__", html.escape(hero_lead))
        .replace("__DEFAULT_TAB__", html.escape(default_tab))
        .replace("__DEMO_DATASET__", safe_json_for_script(demo_dataset))
        .replace("__EXTRA_DEMO_NOTE__", extra_demo_note)
    )


def render_shell(
    cfg: dict,
    *,
    title: str,
    description: str,
    canonical_path: str | None,
    body_html: str,
    json_ld: list[dict],
    narrow: bool = False,
) -> str:
    site_url = cfg["site_url"].rstrip("/")
    canonical_tag = ""
    og_url_tag = ""
    if canonical_path is not None:
        canonical_url = f"{site_url}{canonical_path}"
        canonical_tag = f'<link rel="canonical" href="{html.escape(canonical_url)}" />'
        og_url_tag = f'<meta property="og:url" content="{html.escape(canonical_url)}" />'
    ld_scripts = "\n".join(
        f'<script type="application/ld+json">{safe_json_for_script(obj)}</script>'
        for obj in json_ld
    )
    checkout_cn = html.escape(cfg.get("checkout_url_cn") or "#pro-upgrade")
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>{html.escape(title)}</title>
<meta name="description" content="{html.escape(description)}" />
{canonical_tag}
<meta property="og:type" content="website" />
<meta property="og:title" content="{html.escape(title)}" />
<meta property="og:description" content="{html.escape(description)}" />
{og_url_tag}
{ld_scripts}
<style>{BASE_CSS}</style>
</head>
<body>
<header class="nav">
  <div class="nav-inner">
    <a class="nav-brand" href="/">{html.escape(cfg['site_name'])}</a>
    <nav class="nav-links">
      <a href="/tools/reconcile/">双表对账</a>
      <a href="/tools/merge-dedup/">多表合并去重</a>
      <a href="/tools/csv-gbk-fix/">CSV 乱码修复</a>
      <a href="/guides/">实战教程</a>
      <a class="btn btn-pro btn-sm" href="{checkout_cn}" target="_blank" rel="noopener">获取离线 Pro 版（{html.escape(cfg['pro_price_cn'])}）</a>
    </nav>
  </div>
</header>
<main class="container {'narrow' if narrow else ''}">
{body_html}
</main>
<footer class="footer">
  {html.escape(cfg['site_name'])} · 所有表格均在本地浏览器内存中处理，绝不上传至任何服务器 · <a href="/tools/reconcile/">双表对账</a> · <a href="/tools/merge-dedup/">多表合并</a> · <a href="/tools/csv-gbk-fix/">CSV 乱码修复</a> · <a href="/guides/">全部教程</a> · <a href="/sitemap.xml">Sitemap</a>
</footer>
</body>
</html>
"""


def render_pro_section(cfg: dict) -> str:
    merge_max_files, merge_max_rows, reconcile_preview_rows = get_limits(cfg)
    cn_url = html.escape(cfg.get("checkout_url_cn") or "#")
    global_url = (cfg.get("checkout_url_global") or "").strip()
    global_btn = (
        f'<a class="btn" style="margin-left:8px" href="{html.escape(global_url)}" target="_blank" rel="noopener">Global Checkout ({html.escape(cfg["pro_price_usd"])})</a>'
        if global_url
        else ""
    )
    return f"""
<section class="pro-section" id="pro-upgrade">
  <h2 style="margin:0 0 6px;font-size:22px">需要完整导出对账明细、处理大批量表格，或在公司内网断网使用？</h2>
  <p style="margin:0;color:#cbd5e1;font-size:14px">一次买断永久单文件 Pro 版，拍下由正规平台自动发文件，无会员月费、零隐私泄露风险。</p>
  <div class="pro-grid">
    <div class="tier-card">
      <h3>免费网页体验版</h3>
      <div class="price">¥0 <small>/ 在线体验</small></div>
      <ul>
        <li>100% 浏览器本地计算，数据零上传</li>
        <li>双表对账：全量准确统计 + 锁定前 {reconcile_preview_rows} 条异常优先预览（不开放导出）</li>
        <li>多表合并：最多 {merge_max_files} 份文件，支持导出前 {merge_max_rows} 行 CSV</li>
        <li>适合快速验证核对准确度与编码修复效果</li>
      </ul>
      <a class="btn" href="#free-tool">继续在上方免费体验</a>
    </div>
    <div class="tier-card featured">
      <h3>永久离线单文件 Pro 版（推荐）</h3>
      <div class="price">{html.escape(cfg['pro_price_cn'])} <small>/ 一次买断 · 永久无限次使用</small></div>
      <ul>
        <li><b>无人为文件数与行数限制</b>（全量明细查看与筛选导出）</li>
        <li>一键导出带样式、自动列宽的<b>标准 Excel (.xlsx) 与 CSV 报告</b></li>
        <li>单个纯离线 HTML 文件，<b>拔掉网线 / 公司内网电脑直接双击打开</b></li>
        <li>含正版版本号、免责说明与 v1.x 持续修复更新权益，付款后平台自动发货</li>
      </ul>
      <div>
        <a class="btn btn-primary" href="{cn_url}" target="_blank" rel="noopener">立即购买 Pro 完整版（自动发货）</a>
        {global_btn}
      </div>
    </div>
  </div>
</section>
"""


def render_scenario_cards(scenarios: list[dict]) -> str:
    cards = []
    for s in scenarios:
        cards.append(
            f"""<article class="guide-card">
  <div>
    <h3><a href="/tools/{html.escape(s['slug'])}/">{html.escape(s['h1'])}</a></h3>
    <p>{html.escape(s['description'])}</p>
  </div>
  <div class="guide-meta"><a href="/tools/{html.escape(s['slug'])}/">打开专属工具页 →</a></div>
</article>"""
        )
    return '<div class="guide-grid">\n' + "\n".join(cards) + "\n</div>"


def render_guide_cards(articles: list[dict], limit: int | None = None) -> str:
    subset = articles[:limit] if limit else articles
    cards = []
    for a in subset:
        cards.append(
            f"""<article class="guide-card">
  <div>
    <h3><a href="/guides/{html.escape(a['slug'])}/">{html.escape(a['title'])}</a></h3>
    <p>{html.escape(a['description'])}</p>
  </div>
  <div class="guide-meta">发布于 {html.escape(a.get('published_at', ''))} · 阅读约 {int(a.get('reading_minutes', 3))} 分钟</div>
</article>"""
        )
    return '<div class="guide-grid">\n' + "\n".join(cards) + "\n</div>"


def build_home_demo_dataset(scenarios: list[dict]) -> dict:
    by_slug = {s["slug"]: s.get("demo_dataset", {}) for s in scenarios}
    rec = by_slug.get("reconcile", {})
    mrg = by_slug.get("merge-dedup", {})
    combined: dict = {}
    combined.update(mrg)
    combined.update(rec)
    return combined


def build_all() -> dict:
    cfg = load_config()
    articles = load_articles()
    scenarios = load_scenarios()

    if DIST_DIR.exists():
        shutil.rmtree(DIST_DIR)
    DIST_DIR.mkdir(parents=True, exist_ok=True)

    site_url = cfg["site_url"].rstrip("/")
    cn_url = html.escape(cfg.get("checkout_url_cn") or "/#pro-upgrade")
    merge_max_files, merge_max_rows, reconcile_preview_rows = get_limits(cfg)

    # 1. Homepage
    home_demo = build_home_demo_dataset(scenarios)
    home_tool_html = render_tool_widget(
        cfg,
        hero_h1="Excel / CSV 离线合并去重 & 双表自动对账",
        hero_lead=(
            f"直接拖入 .xlsx 或 .csv（自动识别 UTF-8 / GBK 防中文乱码），本地完成多表合并去重或查出漏单、金额差与待核脏金额。"
            f"免费体验版支持合并 {merge_max_files} 文件/{merge_max_rows} 行 CSV，对账提供全量统计与前 {reconcile_preview_rows} 条异常优先预览。"
        ),
        default_tab="reconcile",
        demo_dataset=home_demo,
    )
    home_body = "\n".join(
        [
            home_tool_html,
            '<div class="section-head"><h2>高频办公专用工具页</h2><span style="font-size:13px;color:var(--muted)">预置真实脱敏脏表，点开即试</span></div>',
            render_scenario_cards(scenarios),
            render_pro_section(cfg),
            '<div class="section-head"><h2>高频办公表格实战指南</h2><a href="/guides/">查看全部教程 →</a></div>',
            render_guide_cards(articles, limit=9),
        ]
    )
    home_ld = [
        {
            "@context": "https://schema.org",
            "@type": "SoftwareApplication",
            "name": cfg["site_name"],
            "applicationCategory": "BusinessApplication",
            "operatingSystem": "Windows, macOS, Web Browser",
            "description": cfg["site_description"],
            "offers": {"@type": "Offer", "price": "0", "priceCurrency": "CNY"},
        }
    ]
    (DIST_DIR / "index.html").write_text(
        render_shell(
            cfg,
            title=f"{cfg['site_name']} — {cfg['site_tagline']}",
            description=cfg["site_description"],
            canonical_path="/",
            body_html=home_body,
            json_ld=home_ld,
        ),
        encoding="utf-8",
    )

    # 2. Dedicated Scenario Tool Pages (/tools/<slug>/)
    tools_root = DIST_DIR / "tools"
    tools_root.mkdir(parents=True, exist_ok=True)
    for sc in scenarios:
        slug = sc["slug"]
        sc_dir = tools_root / slug
        sc_dir.mkdir(parents=True, exist_ok=True)
        demo = sc.get("demo_dataset", {})
        extra_note = ""
        if demo.get("before") and demo.get("after"):
            extra_note = (
                '<div class="compare-box">'
                f'<div class="compare-item bad"><strong>❌ 错误编码 / 数值直读后果</strong><div style="margin-top:4px">{html.escape(demo["before"])}</div></div>'
                f'<div class="compare-item good"><strong>✅ 离线智能解码 + 文本保留效果</strong><div style="margin-top:4px">{html.escape(demo["after"])}</div></div>'
                "</div>"
            )

        tool_widget = render_tool_widget(
            cfg,
            hero_h1=sc["h1"],
            hero_lead=sc["lead"],
            default_tab=sc.get("default_tab", "merge"),
            demo_dataset=demo,
            extra_demo_note=extra_note,
        )

        sec_html = []
        for sec in sc.get("guide_sections", []):
            sec_html.append(f"<h2>{html.escape(sec['heading'])}</h2>")
            for p in sec.get("paragraphs", []):
                sec_html.append(f"<p>{html.escape(p)}</p>")

        faq_items = sc.get("faq", [])
        faq_html = ""
        if faq_items:
            faq_html = "<h2>常见问题</h2>" + "".join(
                f'<div class="faq-item"><strong>Q：{html.escape(f["q"])}</strong><p>{html.escape(f["a"])}</p></div>'
                for f in faq_items
            )

        other_tools = [x for x in scenarios if x["slug"] != slug]
        sc_body = f"""
<nav style="font-size:13px;color:var(--muted);margin-bottom:14px"><a href="/">首页</a> / <span>{html.escape(sc['h1'])}</span></nav>
{tool_widget}
<article class="article-box">
  <span class="pill-ok">📘 场景操作要点</span>
  {''.join(sec_html)}
  {faq_html}
</article>
{render_pro_section(cfg)}
<div class="section-head"><h2>其他专用离线工具</h2><a href="/guides/">查看全部教程 →</a></div>
{render_scenario_cards(other_tools)}
"""
        sc_ld: list[dict] = [
            {
                "@context": "https://schema.org",
                "@type": "SoftwareApplication",
                "name": sc["title"],
                "applicationCategory": "BusinessApplication",
                "operatingSystem": "Windows, macOS, Web Browser",
                "description": sc["description"],
                "url": f"{site_url}/tools/{slug}/",
                "offers": {"@type": "Offer", "price": "0", "priceCurrency": "CNY"},
            }
        ]
        if faq_items:
            sc_ld.append(
                {
                    "@context": "https://schema.org",
                    "@type": "FAQPage",
                    "mainEntity": [
                        {
                            "@type": "Question",
                            "name": f["q"],
                            "acceptedAnswer": {"@type": "Answer", "text": f["a"]},
                        }
                        for f in faq_items
                    ],
                }
            )

        (sc_dir / "index.html").write_text(
            render_shell(
                cfg,
                title=f"{sc['title']} — {cfg['site_name']}",
                description=sc["description"],
                canonical_path=f"/tools/{slug}/",
                body_html=sc_body,
                json_ld=sc_ld,
            ),
            encoding="utf-8",
        )

    # 3. Guides Index
    guides_dir = DIST_DIR / "guides"
    guides_dir.mkdir(parents=True, exist_ok=True)
    guides_body = (
        '<div class="section-head" style="margin-top:4px"><h1>Excel / CSV 办公清洗与对账实战指南</h1></div>'
        f'<p style="color:var(--muted);margin-bottom:20px">共收录 {len(articles)} 篇实用教程，覆盖多表合并、中文乱码修复、财务双表对账与内网数据隐私保护。</p>'
        + render_guide_cards(articles)
    )
    (guides_dir / "index.html").write_text(
        render_shell(
            cfg,
            title=f"实战教程库 — {cfg['site_name']}",
            description="汇集 Excel 多表合并、CSV 乱码修复、财务双表对账与数据安全避坑实用指南。",
            canonical_path="/guides/",
            body_html=guides_body,
            json_ld=[],
        ),
        encoding="utf-8",
    )

    # 4. Individual Article Pages
    for idx, a in enumerate(articles):
        art_dir = guides_dir / a["slug"]
        art_dir.mkdir(parents=True, exist_ok=True)
        sec_html = []
        for s in a.get("sections", []):
            sec_html.append(f"<h2>{html.escape(s['heading'])}</h2>")
            for p in s.get("paragraphs", []):
                sec_html.append(f"<p>{html.escape(p)}</p>")

        faq_items = a.get("faq", [])
        faq_html = ""
        if faq_items:
            faq_html = "<h2>常见问题</h2>" + "".join(
                f'<div class="faq-item"><strong>Q：{html.escape(f["q"])}</strong><p>{html.escape(f["a"])}</p></div>'
                for f in faq_items
            )

        related = [x for i, x in enumerate(articles) if i != idx][:3]
        rel_html = ""
        if related:
            rel_html = (
                '<div class="section-head"><h2>延伸阅读</h2><a href="/guides/">全部教程 →</a></div>'
                + render_guide_cards(related)
            )

        body = f"""
<nav style="font-size:13px;color:var(--muted);margin-bottom:14px"><a href="/">首页</a> / <a href="/guides/">实用教程</a> / {html.escape(a['title'])}</nav>
<article class="article-box">
  <span class="pill-ok">🔒 离线效率实战</span>
  <h1>{html.escape(a['title'])}</h1>
  <div class="guide-meta" style="margin-bottom:18px">发布于 {html.escape(a.get('published_at', ''))} · 阅读约 {int(a.get('reading_minutes', 3))} 分钟</div>
  {''.join(sec_html)}
  <div class="cta-inline">
    <div>
      <strong>想直接免费试用本篇提到的纯离线合并与对账工具？</strong>
      <div style="font-size:13px;color:#475569">零上传、免安装；需要完整导出明细或公司内网断网使用，也可一次买断永久 Pro 版（{html.escape(cfg['pro_price_cn'])}）。</div>
    </div>
    <div style="display:flex;gap:8px;flex-wrap:wrap">
      <a class="btn btn-primary" href="/tools/reconcile/">打开双表对账工具</a>
      <a class="btn btn-pro" href="{cn_url}" target="_blank" rel="noopener">购买 Pro 离线版</a>
    </div>
  </div>
  {faq_html}
</article>
{rel_html}
"""
        json_ld = [
            {
                "@context": "https://schema.org",
                "@type": "Article",
                "headline": a["title"],
                "description": a["description"],
                "datePublished": a.get("published_at", ""),
                "mainEntityOfPage": f"{site_url}/guides/{a['slug']}/",
            }
        ]
        if faq_items:
            json_ld.append(
                {
                    "@context": "https://schema.org",
                    "@type": "FAQPage",
                    "mainEntity": [
                        {
                            "@type": "Question",
                            "name": f["q"],
                            "acceptedAnswer": {"@type": "Answer", "text": f["a"]},
                        }
                        for f in faq_items
                    ],
                }
            )

        (art_dir / "index.html").write_text(
            render_shell(
                cfg,
                title=f"{a['title']} — {cfg['site_name']}",
                description=a["description"],
                canonical_path=f"/guides/{a['slug']}/",
                body_html=body,
                json_ld=json_ld,
                narrow=True,
            ),
            encoding="utf-8",
        )

    # 5. Root 404.html (disables Cloudflare Pages SPA HTTP 200 fallback)
    not_found_body = """
<section class="article-box" style="text-align:center;padding:48px 24px">
  <span class="pill-ok">404 Not Found</span>
  <h1>页面不存在或尚未发布</h1>
  <p style="color:var(--muted)">您访问的地址未找到，可以直接前往以下纯离线工具页或教程库：</p>
  <div style="display:flex;gap:10px;justify-content:center;flex-wrap:wrap;margin-top:20px">
    <a class="btn btn-primary" href="/">返回首页</a>
    <a class="btn" href="/tools/reconcile/">双表对账工具</a>
    <a class="btn" href="/tools/merge-dedup/">多表合并去重</a>
    <a class="btn" href="/tools/csv-gbk-fix/">CSV 乱码修复</a>
    <a class="btn" href="/guides/">实战教程库</a>
  </div>
</section>
"""
    (DIST_DIR / "404.html").write_text(
        render_shell(
            cfg,
            title=f"页面未找到 (404) — {cfg['site_name']}",
            description="页面不存在，返回首页或使用离线表格合并与对账工具。",
            canonical_path=None,
            body_html=not_found_body,
            json_ld=[],
            narrow=True,
        ),
        encoding="utf-8",
    )

    # 6. Sitemap, robots.txt, Cloudflare _headers, IndexNow key file
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    urls = (
        [
            (f"{site_url}/", today, "1.0"),
            (f"{site_url}/guides/", today, "0.8"),
        ]
        + [(f"{site_url}/tools/{s['slug']}/", today, "0.9") for s in scenarios]
        + [(f"{site_url}/guides/{a['slug']}/", a.get("published_at", today), "0.7") for a in articles]
    )

    sitemap_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        + "\n".join(
            f"  <url><loc>{html.escape(loc)}</loc><lastmod>{html.escape(mod)}</lastmod><priority>{prio}</priority></url>"
            for loc, mod, prio in urls
        )
        + "\n</urlset>\n"
    )
    (DIST_DIR / "sitemap.xml").write_text(sitemap_xml, encoding="utf-8")

    robots_txt = f"User-agent: *\nAllow: /\nSitemap: {site_url}/sitemap.xml\n"
    (DIST_DIR / "robots.txt").write_text(robots_txt, encoding="utf-8")

    headers_txt = (
        "/*\n"
        "  X-Content-Type-Options: nosniff\n"
        "  X-Frame-Options: DENY\n"
        "  Referrer-Policy: strict-origin-when-cross-origin\n"
    )
    (DIST_DIR / "_headers").write_text(headers_txt, encoding="utf-8")

    indexnow_key = (cfg.get("indexnow_key") or "").strip()
    if indexnow_key and "replace" not in indexnow_key.lower():
        (DIST_DIR / f"{indexnow_key}.txt").write_text(indexnow_key, encoding="utf-8")

    return {"articles": len(articles), "scenarios": len(scenarios), "urls": len(urls), "dist": str(DIST_DIR)}


if __name__ == "__main__":
    stats = build_all()
    print(
        f"[BUILD OK] 已生成静态官网 -> {stats['dist']}"
        f"（含 {stats['scenarios']} 个场景工具页、{stats['articles']} 篇 SEO 教程、404.html，共 {stats['urls']} 个 Sitemap URL）"
    )
