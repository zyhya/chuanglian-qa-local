"""Capture only request methods and paths from an authorized test origin."""
import json
from pathlib import Path
from urllib.parse import urlsplit


def origin(url):
    parsed = urlsplit(url)
    return parsed.scheme.lower(), parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)


def entry(method, url, allowed):
    parsed = urlsplit(url)
    if origin(url) != allowed or method not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
        return None
    return {"request": {"method": method, "url": f"{parsed.scheme}://{parsed.netloc}{parsed.path}"}}


def main():
    import argparse
    from playwright.sync_api import sync_playwright

    parser = argparse.ArgumentParser(description="在授权测试环境采集接口候选，不保存请求头、查询参数或正文")
    parser.add_argument("url", help="授权测试环境入口")
    parser.add_argument("--output", default="qa-api-candidates.har")
    args = parser.parse_args()
    parsed = urlsplit(args.url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
        parser.error("请输入不含凭据的测试环境 HTTP(S) 地址")
    allowed, entries = origin(args.url), {}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=False)
        context = browser.new_context()
        def capture(request):
            if request.resource_type not in ("xhr", "fetch"):
                return
            item = entry(request.method, request.url, allowed)
            if item:
                entries[(item["request"]["method"], item["request"]["url"])] = item
        context.on("request", capture)
        page = context.new_page()
        page.goto(args.url)
        input("请在浏览器完成授权操作，完成后回到终端按回车保存候选：")
        browser.close()
    path = Path(args.output)
    path.write_text(json.dumps({"log": {"entries": list(entries.values())}}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已保存 {len(entries)} 个候选，请检查路径是否包含敏感信息后上传：{path}")


if __name__ == "__main__":
    main()
