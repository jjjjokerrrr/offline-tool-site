#!/usr/bin/env python3
"""
全自动 SEO 内容生产 & 官方搜索引擎推流引擎（零外部依赖，仅用 Python 标准库）

运行模式：
1. 生成模式（默认）：从 content/topics_queue.json 取 1 个待写选题 -> 调用兼容 OpenAI 协议的模型（默认 deepseek-flash）
   生成含真实样例与操作步骤的干货文章 -> 写入 content/articles/<slug>.json -> 调用 build_site.py 校验构建。
2. 模拟模式（--dry-run）：不消耗 API、不改动正式文件，仅验证 Agent 管道逻辑。
3. 推流模式（--push-latest）：先对最新文章地址执行有限次部署就绪轮询（严格校验 HTTP 200 + canonical + 标题），
   验证通过后再向 IndexNow / 百度站长官方 API 推流；未通过或超时则安全跳过。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR / "scripts"))
import build_site  # noqa: E402

CONFIG_PATH = ROOT_DIR / "site.config.json"
QUEUE_PATH = ROOT_DIR / "content" / "topics_queue.json"
ARTICLES_DIR = ROOT_DIR / "content" / "articles"


class _DeployPageParser(HTMLParser):
    """解析页面中的 canonical 链接、title 与 h1 文本，用于部署就绪核验。"""

    def __init__(self) -> None:
        super().__init__()
        self.canonicals: list[str] = []
        self.title_parts: list[str] = []
        self.h1_parts: list[str] = []
        self._in_title = False
        self._in_h1 = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if tag_l == "link" and attr_map.get("rel", "").lower() == "canonical":
            href = attr_map.get("href", "").strip()
            if href:
                self.canonicals.append(href)
        elif tag_l == "title":
            self._in_title = True
        elif tag_l == "h1":
            self._in_h1 = True

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if tag_l == "title":
            self._in_title = False
        elif tag_l == "h1":
            self._in_h1 = False

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_parts.append(data)
        if self._in_h1:
            self.h1_parts.append(data)

    @property
    def title(self) -> str:
        return "".join(self.title_parts).strip()

    @property
    def h1_text(self) -> str:
        return "".join(self.h1_parts).strip()


def http_post_json(url: str, payload: dict, headers: dict[str, str], timeout: int = 90) -> tuple[int, str]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        code = getattr(resp, "status", None) or resp.getcode()
        return int(code), resp.read().decode("utf-8", errors="replace")


def extract_json_object(raw_text: str) -> dict:
    cleaned = re.sub(r"<think>[\s\S]*?</think>", "", raw_text or "", flags=re.IGNORECASE)
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned.strip(), flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned.strip())
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            return json.loads(cleaned[start : end + 1])
        raise


def call_llm(system_prompt: str, user_prompt: str) -> dict:
    base_url = (os.environ.get("LLM_BASE_URL") or "https://api.deepseek.com/v1").strip().rstrip("/")
    api_key = os.environ.get("LLM_API_KEY", "").strip()
    model = (os.environ.get("LLM_MODEL") or "deepseek-flash").strip()
    allow_json_mode = (os.environ.get("LLM_JSON_MODE") or "true").strip().lower() != "false"
    if not api_key:
        raise RuntimeError("未设置环境变量 LLM_API_KEY（请在 GitHub Secrets 中配置您自己的 DeepSeek/OpenAI Key）")

    body: dict = {
        "model": model,
        "temperature": 0.4,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    if allow_json_mode and not re.search(r"(reasoner|\br1\b)", model, flags=re.IGNORECASE):
        body["response_format"] = {"type": "json_object"}

    status, resp_text = http_post_json(
        f"{base_url}/chat/completions",
        body,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        timeout=90,
    )
    if status >= 400:
        raise RuntimeError(f"LLM 请求失败 HTTP {status}: {resp_text[:300]}")
    data = json.loads(resp_text)
    content = data["choices"][0]["message"]["content"]
    return extract_json_object(content)


def validate_article(art: dict) -> None:
    for key in ("title", "description", "sections"):
        if not art.get(key):
            raise ValueError(f"生成文章缺少必填字段：{key}")
    sections = art["sections"]
    if not isinstance(sections, list) or len(sections) < 2:
        raise ValueError("文章至少需要 2 个正文小节")
    for s in sections:
        if not s.get("heading") or not isinstance(s.get("paragraphs"), list) or not s["paragraphs"]:
            raise ValueError(f"正文章节结构不合法：{s}")


def replenish_topics_if_needed(queue_data: dict) -> bool:
    """当预设选题全部发完时，自动补充 5 个不重复的高搜索意图长尾词。"""
    topics = queue_data.get("topics", [])
    if any(t.get("status") == "pending" for t in topics):
        return False
    existing_slugs = {t.get("slug") for t in topics}
    existing_kw = [t.get("keyword", "") for t in topics[-20:]]
    sys_prompt = (
        "你是资深办公效率产品 SEO 专家。请为「纯浏览器离线运行的 Excel/CSV 多表合并去重与双表对账工具」"
        "策划 5 个全新的、国内财务/行政/运营/电商真实会搜索的长尾问题。"
        '严格只输出 JSON：{"topics": [{"slug": "english-kebab-slug", "keyword": "中文搜索词", "audience": "受众", "angle": "切入角度"}]}'
    )
    user_prompt = f"避免与以下已发选题重复：{json.dumps(existing_kw, ensure_ascii=False)}"
    result = call_llm(sys_prompt, user_prompt)
    added = 0
    for item in result.get("topics", []):
        slug = re.sub(r"[^a-z0-9-]", "-", str(item.get("slug", "")).lower()).strip("-")
        if not slug or slug in existing_slugs or not item.get("keyword"):
            continue
        existing_slugs.add(slug)
        topics.append(
            {
                "slug": slug,
                "keyword": str(item["keyword"]).strip(),
                "audience": str(item.get("audience", "办公人员")).strip(),
                "angle": str(item.get("angle", "纯本地离线免安装解决方案")).strip(),
                "status": "pending",
            }
        )
        added += 1
    if added > 0:
        queue_data["topics"] = topics
        QUEUE_PATH.write_text(json.dumps(queue_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"[TOPICS] 题库已耗尽，自动补充了 {added} 个新长尾选题。")
    return added > 0


def run_generate(dry_run: bool = False) -> int:
    queue_data = json.loads(QUEUE_PATH.read_text(encoding="utf-8-sig"))
    if not dry_run:
        replenish_topics_if_needed(queue_data)

    next_topic = next((t for t in queue_data.get("topics", []) if t.get("status") == "pending"), None)
    if not next_topic:
        print("[SKIP] 当前没有待发布的选题。")
        return 0

    slug = next_topic["slug"]
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    print(f"[AGENT] 选中今日长尾选题：{next_topic['keyword']} (slug={slug})")

    if dry_run:
        sample = {
            "slug": slug,
            "title": f"[DRY-RUN] {next_topic['keyword']}（纯离线实战指南）",
            "description": f"针对{next_topic['audience']}整理的实操教程：{next_topic['angle']}。",
            "keyword": next_topic["keyword"],
            "published_at": today,
            "reading_minutes": 3,
            "sections": [
                {"heading": "一、真实办公痛点拆解", "paragraphs": ["本段为 dry-run 模拟正文段落 1。"]},
                {"heading": "二、纯离线浏览器一键方案", "paragraphs": ["本段为 dry-run 模拟正文段落 2。"]},
            ],
            "faq": [{"q": "数据会上传吗？", "a": "100% 本地浏览器运行，零上传。"}],
        }
        validate_article(sample)
        print("[DRY-RUN OK] 文章结构校验通过（未消耗 API，未改写正式文件）。")
        return 0

    sys_prompt = """你是一位实战派企业办公效率专家与技术作者。请围绕指定长尾搜索词，写一篇包含可复现模拟数据、处理前后结果和清晰操作步骤的中文实操教程。
产品背景（必须严格对齐，严禁夸大或虚构）：
- 纯浏览器本地运行的 Excel/CSV 多表合并去重与双表自动对账工具（拔网线可用、支持 .xlsx 与自动识别 UTF-8/GBK 的 .csv、零上传）；
- 免费网页版：多表合并最多 2 个文件、前 50 行 CSV 导出；双表对账提供全量准确统计与锁定异常优先前 10 条预览（不开放明细导出）；
- 永久离线 Pro 单文件版（¥29.9 一次买断）：无人为文件数和行数限制，支持完整 Excel (.xlsx) 与 CSV 导出，可断网在内网电脑使用。

严格只输出合法 JSON 对象，字段必须完全符合：
{
  "title": "包含核心搜索词的自然高点击中文标题（24-38字）",
  "description": "精准摘要，包含痛点与离线优势（70-120字）",
  "reading_minutes": 3,
  "sections": [
    {"heading": "一、...", "paragraphs": ["包含具体模拟原始数据示例与踩坑原因"]},
    {"heading": "二、...", "paragraphs": ["给出清晰 3 步操作步骤与核对结果"]},
    {"heading": "三、...", "paragraphs": ["补充边界校验与数据安全提醒"]}
  ],
  "faq": [
    {"q": "真实高频疑问1", "a": "准确简明回答1"},
    {"q": "真实高频疑问2", "a": "准确简明回答2"}
  ]
}

写作红线：
1. 禁止夸张营销词（如“震惊”“神器天花板”“躺赚”）；
2. 必须包含具体模拟原始数据与核对结果示例，不得写空泛水文；
3. 必须强调「纯本地运行、绝不上传公司敏感表格」的数据安全价值。"""

    user_prompt = (
        f"目标搜索词：{next_topic['keyword']}\n"
        f"核心受众：{next_topic.get('audience', '办公人员')}\n"
        f"重点切入角度：{next_topic.get('angle', '纯离线解决痛点')}\n"
        f"发布日期：{today}"
    )

    generated = call_llm(sys_prompt, user_prompt)
    article = {
        "slug": slug,
        "title": str(generated.get("title", "")).strip(),
        "description": str(generated.get("description", "")).strip(),
        "keyword": next_topic["keyword"],
        "published_at": today,
        "reading_minutes": max(2, min(8, int(generated.get("reading_minutes", 3)))),
        "sections": generated.get("sections", []),
        "faq": generated.get("faq", []),
    }
    validate_article(article)

    ARTICLES_DIR.mkdir(parents=True, exist_ok=True)
    out_path = ARTICLES_DIR / f"{slug}.json"
    out_path.write_text(json.dumps(article, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    next_topic["status"] = "published"
    next_topic["published_at"] = today
    QUEUE_PATH.write_text(json.dumps(queue_data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    stats = build_site.build_all()
    print(f"[PUBLISHED] 已生成新文章 {out_path.name}，全站校验构建通过（共 {stats['articles']} 篇）。")
    return 0


def verify_deployed_page(
    target_url: str,
    expected_title: str,
    *,
    max_attempts: int = 6,
    retry_delay: float = 10.0,
    timeout: int = 15,
) -> tuple[bool, str]:
    """
    严格验证新文章页面已真实上线（防止 Cloudflare Pages 构建延迟或 404 回退误推）：
    1. HTTP 状态码必须严格等于 200；
    2. 页面 <link rel="canonical"> 必须与 target_url 完全一致；
    3. 页面 <title>（或 <h1>）必须包含预期文章标题。
    """
    attempts = max(1, int(max_attempts))
    last_reason = "未知状态"

    for attempt in range(1, attempts + 1):
        req = urllib.request.Request(
            target_url,
            headers={"User-Agent": "OfflineSheet-DeployCheck/1.0"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = getattr(resp, "status", None)
                if status is None and hasattr(resp, "getcode"):
                    status = resp.getcode()
                body = resp.read().decode("utf-8", errors="replace")

            if status != 200:
                last_reason = f"期望 HTTP 200，实际返回 HTTP {status}"
            else:
                parser = _DeployPageParser()
                parser.feed(body)
                parser.close()

                if target_url not in parser.canonicals:
                    last_reason = f"canonical 不匹配（实际={parser.canonicals}，期望={target_url}）"
                elif expected_title not in parser.title:
                    last_reason = f"页面标题不匹配（实际={parser.title!r}，未包含={expected_title!r}）"
                else:
                    return True, f"第 {attempt} 次探测通过（HTTP 200 + canonical + 标题匹配）"
        except urllib.error.HTTPError as exc:
            last_reason = f"HTTP {exc.code}"
        except urllib.error.URLError as exc:
            last_reason = f"网络不可达（{exc.reason}）"
        except Exception as exc:
            last_reason = f"探测异常（{exc}）"

        if attempt < attempts:
            time.sleep(retry_delay)

    return False, f"重试 {attempts} 次后仍未就绪：{last_reason}"


def push_search_engines() -> int:
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
    site_url = cfg.get("site_url", "").rstrip("/")
    if not site_url or "your-site.pages.dev" in site_url:
        print("[PUSH SKIP] site.config.json 中的 site_url 仍为占位域名，请改为真实域名后再启用官方推流。")
        return 0

    articles = build_site.load_articles()
    if not articles:
        print("[PUSH SKIP] 尚无已发布文章。")
        return 0

    latest = articles[0]
    target_url = f"{site_url}/guides/{latest['slug']}/"
    expected_title = str(latest.get("title", "")).strip()

    max_attempts = max(1, int(os.environ.get("DEPLOY_CHECK_ATTEMPTS") or 6))
    retry_delay = max(0.0, float(os.environ.get("DEPLOY_CHECK_DELAY") or 10.0))

    verified, reason = verify_deployed_page(
        target_url,
        expected_title,
        max_attempts=max_attempts,
        retry_delay=retry_delay,
    )
    if not verified:
        print(f"[PUSH SKIP] 部署验证未通过，跳过本次推流：{target_url}（{reason}）")
        return 0
    print(f"[DEPLOY OK] {target_url} -> {reason}")

    urls_to_push = [
        f"{site_url}/",
        f"{site_url}/guides/",
        target_url,
    ]

    succeeded: list[str] = []
    failed: list[str] = []
    skipped: list[str] = []

    # 1. 官方 IndexNow API（覆盖 Bing / Yandex / Seznam / Naver）
    indexnow_key = (cfg.get("indexnow_key") or "").strip()
    if indexnow_key and "replace" not in indexnow_key.lower():
        host = urllib.parse.urlparse(site_url).netloc
        payload = {
            "host": host,
            "key": indexnow_key,
            "keyLocation": f"{site_url}/{indexnow_key}.txt",
            "urlList": urls_to_push,
        }
        try:
            code, body = http_post_json(
                "https://api.indexnow.org/indexnow",
                payload,
                headers={"Content-Type": "application/json; charset=utf-8"},
                timeout=20,
            )
            if 200 <= code < 300:
                succeeded.append(f"IndexNow(HTTP {code})")
                print(f"[IndexNow] 推送完成 HTTP {code}: {target_url} {body[:120]}")
            else:
                failed.append(f"IndexNow(HTTP {code})")
                print(f"[IndexNow WARN] 非预期状态码 HTTP {code}: {body[:200]}")
        except urllib.error.HTTPError as exc:
            failed.append(f"IndexNow(HTTP {exc.code})")
            print(f"[IndexNow WARN] HTTP {exc.code}: {exc.read().decode('utf-8', errors='replace')[:200]}")
        except Exception as exc:
            failed.append(f"IndexNow({exc})")
            print(f"[IndexNow WARN] 请求失败：{exc}")
    else:
        skipped.append("IndexNow(未配置真实key)")
        print("[IndexNow SKIP] 未配置真实 indexnow_key，跳过 IndexNow 推送。")

    # 2. 可选：百度搜索资源平台官方普通收录 API（通过 Secret BAIDU_PUSH_URL 注入）
    baidu_url = os.environ.get("BAIDU_PUSH_URL", "").strip()
    if baidu_url:
        try:
            req = urllib.request.Request(
                baidu_url,
                data="\n".join(urls_to_push).encode("utf-8"),
                headers={"Content-Type": "text/plain"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                code = getattr(resp, "status", None) or resp.getcode()
                body = resp.read().decode("utf-8", errors="replace")
            if 200 <= int(code) < 300:
                succeeded.append(f"Baidu(HTTP {code})")
                print(f"[Baidu Push] 推送完成 HTTP {code}: {body[:200]}")
            else:
                failed.append(f"Baidu(HTTP {code})")
                print(f"[Baidu Push WARN] 非预期状态码 HTTP {code}: {body[:200]}")
        except urllib.error.HTTPError as exc:
            failed.append(f"Baidu(HTTP {exc.code})")
            print(f"[Baidu Push WARN] HTTP {exc.code}: {exc.read().decode('utf-8', errors='replace')[:200]}")
        except Exception as exc:
            failed.append(f"Baidu({exc})")
            print(f"[Baidu Push WARN] 推送失败：{exc}")
    else:
        skipped.append("Baidu(未配置BAIDU_PUSH_URL)")
        print("[Baidu Push SKIP] 未配置 BAIDU_PUSH_URL（可在百度搜索资源平台开通后填入 GitHub Secrets）。")

    print(
        f"[PUSH SUMMARY] succeeded={len(succeeded)} ({', '.join(succeeded) or 'none'}) | "
        f"failed={len(failed)} ({', '.join(failed) or 'none'}) | "
        f"skipped={len(skipped)} ({', '.join(skipped) or 'none'})"
    )
    if failed:
        if os.environ.get("GITHUB_ACTIONS") == "true":
            print(f"::warning::Search push channel failures: {', '.join(failed)}")
        if (os.environ.get("PUSH_STRICT_EXIT") or "").strip().lower() == "true":
            return 1

    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="全自动 SEO 发文与官方推流 Agent")
    parser.add_argument("--dry-run", action="store_true", help="离线演练模式，不调用 API 也不修改正式文件")
    parser.add_argument("--push-latest", action="store_true", help="验证新文章已真实上线后，推送至 IndexNow / 百度站长官方 API")
    args = parser.parse_args()

    if args.push_latest:
        return push_search_engines()
    return run_generate(dry_run=args.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())
