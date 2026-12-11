"""Embed only the images referenced by one report, for both iframe and offline use."""

import re
from base64 import b64encode
from collections import Counter
from html import escape
from html.parser import HTMLParser
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

from .evidence_files import IMAGES, batch_reader, image_mime, safe_name

IMAGE_BUDGET = 32 * 1024 * 1024
HTML_LIMIT = 16 * 1024 * 1024


def image_name(url):
    if not isinstance(url, str) or not url or len(url) > 4096:
        return None
    try:
        parsed = urlsplit(url)
        if parsed.scheme or parsed.netloc:
            return None
        name = (
            unquote(parsed.path, errors="strict").replace("\\", "/").removeprefix("./")
        )
    except ValueError:
        return None
    if safe_name(name) and PurePosixPath(name).suffix.lower() in IMAGES:
        return name
    return None


class _References(HTMLParser):
    """Patch start tags by offset so the workflow's scripts and report layout stay intact."""

    def __init__(self, source):
        super().__init__()
        self.offsets = [0, *(m.end() for m in re.finditer("\n", source))]
        self.tags = []
        self.feed(source)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag not in ("img", "a"):
            return
        name = image_name(dict(attrs).get("src" if tag == "img" else "href"))
        if name:
            row, col = self.getpos()
            start = self.offsets[row - 1] + col
            self.tags.append(
                (start, start + len(self.get_starttag_text()), tag, attrs, name)
            )


# A sandboxed report cannot navigate to a local file, pop up a new tab, or
# navigate to a data URL. Keep the workflow lightbox and open originals in place.
_VIEWER = """
<dialog id="qa-picture-viewer" aria-label="查看原图">
  <div><button type="button">原始尺寸</button><button type="button">关闭</button></div>
  <section></section>
</dialog>
<style>
#qa-picture-viewer{width:96vw;height:94vh;max-width:none;max-height:none;border:0;background:#152035;color:white;padding:0;border-radius:10px;overflow:hidden}
#qa-picture-viewer::backdrop{background:#09142bc9}
#qa-picture-viewer>div{display:flex;justify-content:flex-end;gap:10px;padding:10px;height:54px;box-sizing:border-box}
#qa-picture-viewer button{padding:5px 14px;background:white;color:#142540;border:0;border-radius:6px;cursor:pointer}
#qa-picture-viewer section{display:flex;overflow:auto;height:calc(100% - 54px);background:#101726;margin:0;padding:0;border:none}
#qa-picture-viewer img{margin:auto;max-width:100%;max-height:100%;height:auto;width:auto;cursor:zoom-in;flex-shrink:0}
#qa-picture-viewer.full img{max-width:none;max-height:none;cursor:zoom-out}
</style>
<script>
(() => {
  for (const copy of document.querySelectorAll("img[data-qa-copy]")) {
    const first = document.querySelector('img[data-qa-source="' + Number(copy.dataset.qaCopy) + '"]');
    if (first) copy.src = first.src;
  }
  const box = document.getElementById("qa-picture-viewer");
  const area = box.querySelector("section"), [size, close] = box.querySelectorAll("button");
  const picture = new Image();
  area.append(picture);
  function zoom(full) {
    box.classList.toggle("full", full);
    size.textContent = full ? "适应窗口" : "原始尺寸";
    area.scrollTo(0, 0);
  }
  size.onclick = picture.onclick = () => zoom(!box.classList.contains("full"));
  close.onclick = () => box.close();
  box.onclose = () => picture.removeAttribute("src");
  box.addEventListener("keydown", e => { if (e.key === "Escape") e.stopPropagation(); });
  document.addEventListener("click", e => {
    const figure = e.target.closest(".evidence figure");
    if (figure && !figure.querySelector("img")) e.stopPropagation();
  }, true);
  document.addEventListener("click", event => {
    if (event.defaultPrevented) return;
    const link = event.target.closest("a");
    if (!link) return;
    const original = link.id === "openOriginal";
    const key = link.dataset.qaPicture;
    if (!original && !key) return;
    const node = original ? link : document.querySelector('[data-qa-source="' + Number(key) + '"]');
    const url = original ? link.href : node?.getAttribute("src") || node?.dataset.bytes;
    if (!url?.startsWith("data:image/")) return;
    event.preventDefault();
    picture.alt = node.alt || link.textContent.trim() || "报告截图";
    picture.src = url;
    box.showModal();
    zoom(original);
  });
})();
</script>
"""


def _tag(tag, attrs):
    return (
        "<"
        + tag
        + "".join(
            f" {name}" if value is None else f' {name}="{escape(value)}"'
            for name, value in attrs.items()
        )
        + ">"
    )


def embed_report_images(source, folder):
    tags = _References(source).tags
    if not tags:
        return source
    folder = folder.resolve()
    archive = folder / "evidence.zip"
    remaining = IMAGE_BUDGET
    images = {}
    # Prioritize visible thumbnails. A text-only evidence link can share the
    # thumbnail's bytes, or reference its own inert template when there is none.
    visible = Counter(name for _, _, tag, _, name in tags if tag == "img")
    links = {name: None for _, _, tag, _, name in tags if tag == "a"}
    with batch_reader(folder, archive) as read:
        for name in dict(visible) | links:
            if remaining <= 0:
                break
            data = read(name, remaining)
            if data and len(data) <= remaining and (mime := image_mime(data)):
                remaining -= len(data)
                images[name] = (
                    len(images) + 1,
                    f"data:{mime};base64," + b64encode(data).decode("ascii"),
                    len(data),
                )

    parts = []
    rendered = set()
    start = 0
    for left, right, tag, attrs, name in tags:
        parts.append(source[start:left])
        start = right
        values = dict(attrs)
        if name not in images:
            if tag == "img":
                parts.append(
                    f'<span role="img">本批次未能载入图片 · {escape(PurePosixPath(name).name)}</span>'
                )
            else:
                parts.append('<a aria-disabled="true" title="本批次未能载入图片">')
            continue
        key, url, size = images[name]
        if tag == "img":
            values.pop("srcset", None)
            if name in rendered and size > remaining:
                # Reuse the first image instead of expanding an unbounded number
                # of copies of the same screenshot into the response.
                values.pop("src", None)
                values["data-qa-copy"] = str(key)
            else:
                values["src"] = url
                if name in rendered:
                    remaining -= size
                elif name in links or visible[name] > 1:
                    values["data-qa-source"] = str(key)
                rendered.add(name)
        else:
            values.pop("target", None)
            values.pop("download", None)
            values["href"] = f"#qa-picture-{key}"
            values["data-qa-picture"] = str(key)
        parts.append(_tag(tag, values))
    parts.append(source[start:])
    html = "".join(parts)
    if not links and 'id="openOriginal"' not in source and "data-qa-copy=" not in html:
        return html
    extra = (
        "".join(
            f'<template data-qa-source="{key}" data-bytes="{url}"></template>'
            for name, (key, url, _) in images.items()
            if name not in visible
        )
        + _VIEWER
    )
    end = html.rfind("</body>")
    return html + extra if end < 0 else html[:end] + extra + html[end:]


def report_image_names(source):
    return {name for _, _, tag, _, name in _References(source).tags if tag == "img"}
