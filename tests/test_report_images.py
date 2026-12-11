"""Portable batch reports, including historical and manually adjudicated runs."""

import stat
from base64 import b64encode
from urllib.parse import quote
from zipfile import ZipFile, ZipInfo

from test_defect_evidence import PNG

from backend import execution_reports, report_images, skill_reports


def data_url(data=PNG):
    return "data:image/png;base64," + b64encode(data).decode()


def test_portable_gallery_and_evidence_links(tmp_path):
    shots = tmp_path / "缺陷截图"
    shots.mkdir()
    (shots / "BUG 1.png").write_bytes(PNG)
    with ZipFile(tmp_path / "evidence.zip", "w") as archive:
        archive.writestr("evidence/其他.png", PNG + b"detail")
        archive.writestr("reference/原型.png", PNG + b"prototype")
        archive.writestr("evidence/private.png", PNG + b"private")
    native = """<html><body>
<script>const tpl='<img src="evidence/private.png">'</script>
<a href="./缺陷截图/BUG%201.png" target="_blank"><img loading="lazy" alt="A &amp; B"
src='{}?v=1' srcset='missing.png 2x'></a>
<a href='evidence/其他.png' download>查看</a>
<a href='evidence/其他.png'>重复引用</a>
<img src="reference\\原型.png"/>
<a href="case_reconciliation.json">结果</a>
</body></html>""".format(quote("缺陷截图/BUG 1.png"))
    output = report_images.embed_report_images(native, tmp_path)
    assert output.count(data_url()) == 1
    assert output.count(data_url(PNG + b"detail")) == 1
    assert output.count(data_url(PNG + b"prototype")) == 1
    assert data_url(PNG + b"private") not in output
    assert output.count('data-qa-picture="') == 3
    assert 'alt="A &amp; B"' in output and 'loading="lazy"' in output
    assert "srcset" not in output and 'target="_blank"' not in output
    assert '<a href="case_reconciliation.json">结果</a>' in output
    assert 'id="qa-picture-viewer"' in output
    assert "<script>const tpl='<img src=\"evidence/private.png\">'</script>" in output
    assert output.endswith("</body></html>")


def test_only_in_batch_raster_files_are_read(tmp_path):
    folder = tmp_path / "batch"
    evidence = folder / "evidence"
    evidence.mkdir(parents=True)
    outside = tmp_path / "secret.png"
    outside.write_bytes(PNG)
    (evidence / "link.png").symlink_to(outside)
    (evidence / "fake.png").write_bytes(b"<html>bad</html>")
    with ZipFile(folder / "evidence.zip", "w") as archive:
        link = ZipInfo("evidence/alias.png")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive.writestr(link, PNG)
    for path in (
        "/etc/private.png",
        "file:///tmp/test.png",
        "https://example.test/a.png",
        "//example.test/a.png",
        "evidence/%2e%2e/secret.png",
        "evidence/..\\secret.png",
        "evidence/../test.png",
        "evidence/%00.png",
        "evidence/action.svg",
        "other/x.png",
    ):
        assert report_images.image_name(path) is None
    output = report_images.embed_report_images(
        '<img src="evidence/link.png"><a href="evidence/alias.png">链接</a>'
        '<img src="evidence/fake.png"><img src="evidence/missing.png">',
        folder,
    )
    assert "base64," not in output
    assert output.count("未能载入图片") == 4
    assert "aria-disabled" in output


def test_image_budget_prioritizes_thumbnails_and_bounds_repeats(tmp_path, monkeypatch):
    monkeypatch.setattr(report_images, "IMAGE_BUDGET", len(PNG))
    with ZipFile(tmp_path / "evidence.zip", "w") as archive:
        archive.writestr("evidence/extra.png", PNG + b"extra")
        archive.writestr("evidence/bug.png", PNG)
    output = report_images.embed_report_images(
        '<a href="evidence/extra.png">更多</a>' + '<img src="evidence/bug.png">' * 5,
        tmp_path,
    )
    assert output.count(data_url()) == 1
    assert output.count('data-qa-copy="1"') == 4
    assert 'data-qa-source="1"' in output
    assert data_url(PNG + b"extra") not in output


def test_gallery_and_case_evidence_survive_manual_pass(tmp_path):
    (tmp_path / "缺陷截图").mkdir()
    (tmp_path / "缺陷截图/BUG-001.png").write_bytes(PNG)
    (tmp_path / "evidence").mkdir()
    (tmp_path / "evidence/old.png").write_bytes(b"\xff\xd8\xff\xe0JFIF")
    source = tmp_path / "report.html"
    html = ('<header>报告</header><section id="overview"></section><section id="failures"></section>'
            '<section id="comparisons"><h2>系统与原型对比</h2>'
            '<a href="缺陷截图/BUG-001.png"><img src="缺陷截图/BUG-001.png" alt="下拉框&lt;异常&gt;"></a>'
            '</section><section id="gallery"><h2>现场截图</h2>'
            '<a href="evidence/old.png"><img src="evidence/old.png" alt="系统截图"></a></section>')
    source.write_text(html)
    report = execution_reports.BatchReport(
        "t1",
        "完整回归",
        "passed",
        0,
        "",
        None,
        "run",
        {"html": source},
        tmp_path,
        manual_passed=1,
    )
    rows = [
        {
            "code": "C1",
            "definition": {},
            "outcome": {
                "status": "已通过",
                "execution_status": "未通过",
                "manual_pass": [{"actor": "tester"}],
                "evidence": [
                    {"path": "缺陷截图/BUG-001.png"},
                    "<script>private</script>",
                ],
            },
        }
    ]
    output = skill_reports.render("QA", "qa-1", report, rows)
    assert "人工通过 · 原执行结果 未通过" in output
    assert "结果概览" in output and "系统与原型对比" in output and "现场截图" in output
    assert "本轮没有未通过用例" in output
    assert "下拉框&lt;异常&gt;" in output and "<script>private" not in output
    assert output.count(data_url()) == 1 and "data:image/jpeg;base64," in output
    assert output.count('data-qa-picture="') == 2
    assert source.read_text() == html
