from scrape_anything.extract import extract_html, extract_text

HTML = """<!DOCTYPE html>
<html><head>
<title>Test Page</title>
<meta property="og:title" content="OG Title">
<meta name="description" content="A description here">
<meta property="og:image" content="/img/cover.jpg">
<script type="application/ld+json">
{"@type": "NewsArticle", "headline": "LD Headline", "author": {"name": "Jane Doe"}, "datePublished": "2026-01-02"}
</script>
<script>var x = "<p>script content</p>";</script>
<style>p {color: red;}</style>
</head>
<body>
<nav>nav junk</nav>
<article>
<h1>Main heading</h1>
<p>First paragraph of real content.</p>
<p>Second paragraph &amp; more&nbsp;text.</p>
</article>
<table><tr><td>cell</td></tr></table>
<a href="/relative">rel</a>
<a href="https://other.example/x">ext</a>
<a href="#anchor">anchor</a>
<footer>footer junk</footer>
</body></html>"""


def test_extract_text_strips_noise():
    text = extract_text(HTML)
    assert "First paragraph of real content." in text
    assert "Second paragraph & more text." in text
    assert "script content" not in text
    assert "color: red" not in text
    assert "nav junk" not in text
    assert "footer junk" not in text


def test_extract_html_metadata():
    doc = extract_html(HTML, url="https://example.com/page")
    assert doc.title == "OG Title"
    assert doc.host == "example.com"
    assert doc.kind == "article"
    assert doc.author == {"name": "Jane Doe"}
    assert doc.published_at == "2026-01-02"
    assert doc.extra.get("description") == "A description here"
    assert doc.extra.get("table_count") == 1


def test_extract_html_media_and_links():
    doc = extract_html(HTML, url="https://example.com/page")
    assert any(m.url == "https://example.com/img/cover.jpg" for m in doc.media)
    assert "https://example.com/relative" in doc.links
    assert "https://other.example/x" in doc.links
    assert not any(l.startswith("#") for l in doc.links)


def test_extract_html_title_fallback():
    html = "<html><head><title>Plain</title></head><body><p>x</p></body></html>"
    doc = extract_html(html, url="https://x.example/")
    assert doc.title == "Plain"
    assert doc.kind == "page"


def test_doc_id_stable():
    doc = extract_html(HTML, url="https://example.com/page")
    assert doc.id == doc.id and len(doc.id) == 16