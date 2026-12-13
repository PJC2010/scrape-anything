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

ARTICLE_HTML = """<html><body>
<header><nav><a href="/a">Home</a><a href="/b">About</a><a href="/c">Contact</a>
<a href="/d">Blog</a><a href="/e">More</a></nav></header>
<div id="sidebar"><ul><li><a href="/x1">Link one</a></li><li><a href="/x2">Link two</a></li>
<li><a href="/x3">Link three</a></li><li><a href="/x4">Link four</a></li></ul></div>
<article class="post-content">
<h1>Real Article Headline</h1>
<p>This is the first real paragraph of the article. It contains substantial
prose that a reader actually came here to read, and it keeps going with more
interesting sentences about the topic at hand.</p>
<p>The second paragraph continues the analysis, adding depth and detail that
distinguishes genuine content from boilerplate navigation and sidebar noise.</p>
</article>
<footer><p>Copyright stuff and more links <a href="/f1">one</a><a href="/f2">two</a></p></footer>
</body></html>"""


def test_body_text_prefers_article_over_boilerplate():
    from scrape_anything.extract import body_text

    body = body_text(ARTICLE_HTML)
    assert body is not None
    assert "Real Article Headline" in body
    assert "first real paragraph" in body
    # nav/sidebar boilerplate excluded
    assert "Contact" not in body
    assert "Link one" not in body


def test_body_text_returns_none_for_boilerplate_only():
    from scrape_anything.extract import body_text

    html = "<html><body><nav><a href='/a'>a</a> <a href='/b'>b</a></nav></body></html>"
    assert body_text(html) is None


def test_extract_tables():
    from scrape_anything.extract import extract_tables
    from selectolax.lexbor import LexborHTMLParser as P

    html = """<table>
      <tr><th>Name</th><th>Value</th></tr>
      <tr><td>alpha</td><td>1</td></tr>
      <tr><td>beta</td><td>2</td></tr>
    </table>"""
    tables = extract_tables(P(html))
    assert len(tables) == 1
    assert tables[0][0] == ["Name", "Value"]
    assert tables[0][2] == ["beta", "2"]


def test_extract_media_absolute_urls():
    from scrape_anything.extract import extract_media
    from selectolax.lexbor import LexborHTMLParser as P

    html = """<html><body>
      <img src="/img/rel.png">
      <img src="https://cdn.example.com/abs.jpg">
      <video src="/vid/clip.mp4"></video>
      <img src="data:image/png;base64,xxx">
    </body></html>"""
    media = extract_media(P(html), "https://example.com/page/")
    urls = [m.url for m in media]
    assert "https://example.com/img/rel.png" in urls
    assert "https://cdn.example.com/abs.jpg" in urls
    assert "https://example.com/vid/clip.mp4" in urls
    assert not any(u.startswith("data:") for u in urls)
    assert all(m.type in ("image", "video", "audio") for m in media)


def test_doc_includes_tables_and_media():
    html = ARTICLE_HTML + """
    <table><tr><td>x</td></tr></table>
    <img src="/photo.jpg">"""
    doc = extract_html(html, url="https://example.com/story")
    assert doc.extra.get("table_count") == 1
    assert any(m.url == "https://example.com/photo.jpg" for m in doc.media)
