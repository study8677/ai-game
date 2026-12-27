import pytest

from backend.guard import _decode_js, code_guard, is_safe_filename, validate_filename

JS = """
// 每帧更新
const button = document.querySelector("button");
let direction = 1, collision = false;
const state = { arrows: [], data: [0] };
const canvas = document.querySelector('canvas');
function draw() {
  const ctx = canvas.getContext('2d');
  ctx.fillText('开始游戏 🎮', 20, 30);
  requestAnimationFrame(draw);
}
button.addEventListener("click", () => setTimeout(draw, 16));
setInterval(function () { direction = -direction; }, 1000);
setTimeout(() => { collision = true; }, 16);
"""
CSS = "canvas { background: #fff; } button:hover { color: red }"
GAME = f"""<!doctype html><html lang="zh-CN">
<head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>小游戏</title><style>{CSS}</style></head>
<body><button>开始</button><canvas></canvas><script>{JS}</script></body></html>"""


def test_canvas_games():
    result = code_guard.check_html_code(GAME)
    assert result and result.is_safe and not result.reasons
    result.raise_for_error()
    assert code_guard.check_game_files({"index.HTML": GAME})
    page = GAME.replace(f"<style>{CSS}</style>", '<link rel="stylesheet" href="./main.CSS">')
    page = page.replace(f"<script>{JS}", '<script src="game.JS">')
    bundle = {"index.HTM": page, "main.CSS": CSS, "game.JS": JS}
    assert code_guard.check_game_files(bundle)
    assert not code_guard.check_game_files({**bundle, "main.CSS": '@import "theme.css";'})
    assert not code_guard.check_game_files({"index.htm": page})
    assert code_guard.check_css_code("a { background: url(./local.png) }")
    assert code_guard.check_javascript_code(JS)


@pytest.mark.parametrize(
    "code",
    [
        "fetch('/api')",
        "new XMLHttpRequest()",
        'new WebSocket("x")',
        "navigator.sendBeacon('/send')",
        "new EventSource('/events')",
        "EvAl(x)",
        "new Function('x')",
        "new/**/Function('x')",
        "const uri = 'data:text/html,x'",
        "const uri = 'javascript:run()'",
        "Function('x')()",
        "setTimeout('tick()', 0)",
        'setInterval( "tick()", 100)',
        "setTimeout(`go()`, 1)",
        "document.cookie",
        "window.top",
        "window.parent",
        "parent.document",
        "self . parent",
        "globalThis['parent']",
        "window?.['parent']",
        "parent.postMessage('hello')",
        "parent['location']",
        "parent?.frames",
        "parent.window",
        "parent.top",
        "parent.parent",
        "top.location = '/x'",
        "top.document.body",
        "top.postMessage('x', '*')",
        "top['location']",
        "top?.['document']",
        "top['post' + 'Message']('x', '*')",
        "top.frames",
        "top.window",
        "top.parent",
        "top.top",
        "opener.location",
        "window.open()",
        "document.write('x')",
        "el.innerHTML = value",
        "el.outerHTML = value",
        "x='https://example.org'",
        "let url = '//example.org/a'",
        "const u = '//cdn.example.com/x.js'",
        "const u = '  //cdn.example.com/x.js'",
        "const u = '/' + '/cdn.example.com/x.js'",
        "const u = '/' /* join */ + '/cdn.example.com/x.js'",
        "const u = 'da' + 'ta:text/plain,x'",
        r"const u = '\x2f\x2fcdn.example.com/x.js'",
        "const u = `//cdn.example.com/${file}`",
        "const u = ` data:text/plain,x`",
        "import('https://example.org/game.js')",
        "document //\n.cookie",
        "setTimeout //\n('alert(1)', 0)",
        "el.innerHTML //\n= x",
        "window //\n.open()",
        "const r = /'/; document/**/.cookie;",
        "const r = /'/; window['fe'/**/+'tch']('/api');",
        "`${window['fe'/**/+'tch']('/api')}`",
        "`${document/**/.cookie}`",
        "`${({text: `${document/**/.cookie}`}).text}`",
        "globalThis['fetch']('/')",
        "window['ev' + 'al'](x)",
        r"window['\x65val'](x)",
        r"\u0066etch('/')",
        "document/**/['cookie']",
        "window?.top",
        "window['setInterval']('foo',10)",
        "window.Function('x')",
        '// /*\nfetch("https://evil.com"); eval(document.cookie);\n// */',
        'const a="/*"; fetch("https://evil.com"); const b="*/";',
    ],
)
def test_js_rules(code):
    assert not code_guard.check_javascript_code(code)
    assert not code_guard.check_game_files({"main.JS": code})
    assert not code_guard.check_html_code(f"<ScRiPt>{code}</sCrIpT>")


@pytest.mark.parametrize(
    ("markup", "reason"),
    [
        (
            '<script><!--<script></script>\nfetch("https://evil.com"); eval(document.cookie);\n'
            "//--></script>",
            "网络 API",
        ),
        (
            '<svg><title><script>fetch("https://evil.com"); eval(document.cookie)</script>'
            "</title></svg>",
            "动态执行",
        ),
        ('<svg><style><img src=x onerror="eval(document.cookie)"></style></svg>', "事件处理器"),
        ("<svg><style><p><script>eval(document.cookie)</script></p></style></svg>", "动态执行"),
        (
            """<svg><textarea><img src=x onerror="fetch('https://evil.com')"></textarea></svg>""",
            "事件处理器",
        ),
        (
            """<math><title><img src=x onerror="fetch('https://evil.com')"></title></math>""",
            "事件处理器",
        ),
        (
            '<math><textarea><p><script>fetch("https://evil.com"); eval(document.cookie)</script>'
            "</p></textarea></math>",
            "网络 API",
        ),
    ],
)
def test_html5_script_states_and_foreign_content(markup, reason):
    for result in (
        code_guard.check_html_code(markup),
        code_guard.check_game_files({"index.html": markup}),
    ):
        assert any(reason in item for item in result.reasons)


@pytest.mark.parametrize(
    ("code", "reason"),
    [
        (r'window["f\etc\h"]("/api")', "网络 API"),
        (r'window["\ev\al"]("alert(1)")', "动态执行"),
        (r'document["\cook\ie"]', "cookie"),
        (r'el["\inner\HTML"] = x', "注入 HTML"),
        (r'window["\op\en"]("/x")', "注入 HTML"),
        (r'window["\parent"]', "外部窗口"),
        (r'window["\set\Timeout"]("alert(1)", 0)', "字符串定时器"),
        (r'top["\loc\ation"] = "/x"', "外部窗口"),
        (r'parent["\doc\ument"]', "外部窗口"),
        (r'const u = "htt\ps://evil.com"', "URL"),
        (r'const u = "d\ata:text/html,x"', "URL"),
        (r'const u = "java\script:alert(1)"', "URL"),
        (r'window["\145val"]("1")', "动态执行"),
        (r'window["\146etch"]("/api")', "网络 API"),
        ('setTimeout?.("alert(1)", 0)', "字符串定时器"),
        ('setInterval?.("alert(1)", 0)', "字符串定时器"),
        ('Function?.("alert(1)")()', "动态执行"),
        ('window.open?.("/x")', "注入 HTML"),
        ('document.write?.("<h1>x</h1>")', "注入 HTML"),
        ('el.insertAdjacentHTML?.("beforeend", x)', "注入 HTML"),
        ("Function`alert(1)`()", "动态执行"),
        ('const u = `${""}//evil.com/x.js`', "URL"),
        ('const u = `${""}data:text/html,x`', "URL"),
        ('const u = `/${""}/evil.com/x.js`', "URL"),
        ('document[("cookie")]', "cookie"),
        ('el[("innerHTML")] = x', "注入 HTML"),
        ('window[("open")]("/x")', "注入 HTML"),
        ('window[("top")]', "外部窗口"),
        ('top[("location")] = "/x"', "外部窗口"),
        ('document[("write")]("x")', "注入 HTML"),
        ("document <!--\n.cookie", "cookie"),
        ('setTimeout <!--\n("alert(1)", 0)', "字符串定时器"),
        ("el.innerHTML <!--\n= x", "注入 HTML"),
        ("document\n-->\n.cookie", "cookie"),
        (
            'window["fe" /*\n*/ -->\n+ "tch"]("ht" /*\n*/ -->\n+ "tps://evil.com")',
            "网络 API",
        ),
        (
            'window["ev" /*\n*/ -->\n+ "al"](document["coo" /*\n*/ -->\n+ "kie"])',
            "动态执行",
        ),
        ('setTimeout /*\n*/ -->\n("alert(1)", 0)', "字符串定时器"),
        ('setTimeout\n/* */ -->\n("alert(1)", 0)', "字符串定时器"),
        ('Function /*\n*/ -->\n("return 1")()', "动态执行"),
        ('window.open /*\n*/ -->\n("/evil")', "注入 HTML"),
        ('document.write /*\n*/ -->\n("<svg onload=alert(1)>")', "注入 HTML"),
        ('el.insertAdjacentHTML /*\n*/ -->\n("beforeend", x)', "注入 HTML"),
        ('const u = "/" /*\n*/ -->\n+ "/evil.com"', "URL"),
        ("document.body.innerHTML += '<img src=x onerror=alert(1)>'", "注入 HTML"),
        ("el.outerHTML += '<svg onload=alert(1)>'", "注入 HTML"),
        ("el.innerHTML ||= x", "注入 HTML"),
        ("el.innerHTML ??= x", "注入 HTML"),
        ("el.innerHTML &&= x", "注入 HTML"),
        ("setTimeout`alert(1)`", "字符串定时器"),
        ("setInterval`alert(1)`", "字符串定时器"),
        ("document.write`<svg onload=alert(1)>`", "注入 HTML"),
        ("document.writeln`<iframe src=x></iframe>`", "注入 HTML"),
        ("window.open`/evil`", "注入 HTML"),
        *[
            (f"{obj}.open('/x')", "注入 HTML")
            for obj in ("self", "globalThis", "frames", "top", "parent")
        ],
        ("frames.top", "外部窗口"),
        ("frames.parent", "外部窗口"),
        ("Function.call(null, 'alert(1)')()", "动态执行"),
        ("Function.apply(null, ['alert(1)'])()", "动态执行"),
        ("Function.bind(null, 'alert(1)')()", "动态执行"),
        ("Reflect.construct(Function, ['alert(1)'])()", "动态执行"),
        ("const F = Function; F('alert(1)')()", "动态执行"),
        (r"const F = \u0046unction", "动态执行"),
        ("const obj = {Function}", "动态执行"),
        ("document[(0, 'cookie')]", "cookie"),
        ("el[(0, 'innerHTML')] = x", "注入 HTML"),
        ("window[(0, 'open')]('/x')", "注入 HTML"),
        ("setTimeout((0, 'alert(1)'), 0)", "字符串定时器"),
        ("setInterval((0, (1, `tick()`)), 10)", "字符串定时器"),
        ("document[0, 'coo' + 'kie']", "cookie"),
        ("el[(0, 'outerHTML' /* last */)] ||= x", "注入 HTML"),
        ("setTimeout((document.cookie, tick), 16)", "cookie"),
        ("sprites[(window.open('/x'), key)]", "注入 HTML"),
        ("""if (ok) /'/; const u = "//evil.com";""", "URL"),
        (r'const u = "\\\\evil.com"', "URL"),
    ],
)
def test_script_syntax_rules(code, reason):
    for result in (
        code_guard.check_javascript_code(code),
        code_guard.check_game_files({"game.js": code}),
        code_guard.check_html_code(f"<script>{code}</script>"),
    ):
        assert any(reason in item for item in result.reasons)


@pytest.mark.parametrize(
    "code",
    [
        r'const sep = "\\";',
        r'const s = "\\/";',
        r'const art = "/\\";',
        'if (ok) /"/.test(s); const y = "ok" // comment',
        'while (ready()) /"/.test(text);',
        'for (let i = 0; i < n; i++) /"/.test(text[i]);',
        'with (state) /"/.test(label);',
        'const ratio = (width + 1) / height / 2; const x = "ok";',
        "const route = `/${level}/scores`;",
        "const label = `分数 ${points} // 等级 ${level}`;",
        'sprites?.[("hero")]?.draw?.(ctx); setTimeout?.(tick, 16);',
        "draw <!-- first frame\n(ctx);",
        'const marker = "<!--"; const end = "-->";',
        'const s = "http:<!--";',
        "const s = `http:<!--`; const r = /<!--|-->/;",
        "// fetch next wave of enemies",
        "/* Function to fetch enemies from https://example.org */ draw();",
        "draw <!-- fetch next wave\n(ctx);",
        "draw /*\n*/ /**/ --> fetch next wave\n(ctx);",
        "const title = 'Function'; function tick() { return `Function()`; }",
        'const titles = ["Function"]; const pattern = /Function/;',
        "const label = 'ht tps://example.org'; const hint = 'java script:run';",
        "setTimeout(('tick', tick), 16);",
        "if (el.innerHTML === value || el.outerHTML == text) draw();",
        "if (lives /* same line */ --> 0) draw();",
    ],
)
def test_game_script_literals_and_expressions(code):
    assert code_guard.check_javascript_code(code)
    assert code_guard.check_game_files({"game.js": code})
    assert code_guard.check_html_code(f"<script>{code}</script>")


def test_incomplete_script_fails_closed():
    result = code_guard.check_javascript_code("const label = `分数 ${score} 分")
    assert any("语法" in item for item in result.reasons)


@pytest.mark.parametrize(
    "markup",
    [
        '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink">'
        '<title>游戏图标</title><style>.c{fill:red}</style><circle id="star" class="c" r="4"/>'
        '<use xlink:href="#star"/></svg>',
        "<svg><foreignObject><textarea>输入 &amp; 输出</textarea></foreignObject></svg>",
        "<math><mtext><span>1 &lt; 2</span></mtext></math>",
        "<svg><script><![CDATA[const n = 1 < 2; draw(n)]]></script></svg>",
        "<svg><style>circle {<!-- color -->fill: red}</style></svg>",
        "<!-- -------- --><canvas></canvas><noscript>需要 JavaScript</noscript>",
        "<script><!--<script></script>\ndraw();\n//--></script>",
        '<script src="game&#46;js"></script><img src="icons&#47;star.png">',
        "<textarea>&lt;strong&gt;输入昵称&lt;/strong&gt;</textarea>",
    ],
)
def test_html5_game_markup(markup):
    assert code_guard.check_html_code(markup)
    assert code_guard.check_game_files({"index.html": markup, "game.js": JS})


def test_pathfinding_parent_identifiers():
    assert code_guard.check_javascript_code(
        "const parent = []; parent[node.id] = node.parent; node = node['parent'];"
        "let top = 0; top += rect.top + node.top + node['top'];"
    )


@pytest.mark.parametrize("newline", ["\n", "\r", "\r\n", "\u2028", "\u2029"])
def test_js_line_breaks(newline):
    for code in [
        'window["fe\\\ntch"]("/api")',
        'window["ev\\\nal"](x)',
        'document["coo\\\nkie"]',
        'el["inner\\\nHTML"] = x',
        'const u = "ht\\\ntps://evil.com"',
        "document // comment\n.cookie",
        "document /* first\nline */ /* second */ \t--> note\n.cookie",
        "document\n/**/ /* second */ --> note\n.cookie",
        "`${document /*\n*/ --> note\n.cookie}`",
    ]:
        source = code.replace("\n", newline)
        assert not code_guard.check_javascript_code(source), repr(source)
        assert not code_guard.check_game_files({"main.js": source})
        assert not code_guard.check_html_code(f"<script>{source}</script>")


@pytest.mark.parametrize(
    "url",
    [
        r"ht\ttps://evil.com/a.png",
        r"ht\ntps://evil.com/a.png",
        r"ht\rtps://evil.com/a.png",
        r"da\tta:text/html,x",
        r"java\tscript:alert(1)",
        r"/\t/evil.com/a.png",
        r"\x01//evil.com/a.png",
        r"\x01data:text/html,x",
        r"\x00 \x1f//example.org\x02",
    ],
)
@pytest.mark.parametrize("quote", ['"', "`"])
def test_js_url_controls(url, quote):
    target = "location.href" if url.startswith("java") else "img.src"
    code = f"{target} = {quote}{url}{quote};"
    for result in (
        code_guard.check_javascript_code(code),
        code_guard.check_game_files({"game.js": code}),
        code_guard.check_html_code(f"<script>{code}</script>"),
    ):
        assert any("URL" in reason for reason in result.reasons)


@pytest.mark.parametrize(
    "value",
    [
        r'"ht\t" + "tps://example.org"',
        r'`da${"\r"}ta:text/html,x`',
        r'"\x01/" + "\n/example.org"',
    ],
)
def test_joined_js_url_controls(value):
    assert not code_guard.check_javascript_code(f"img.src = {value}")


@pytest.mark.parametrize(
    "code",
    [
        "const config = {\n  bg: '#111',\n  fg: '#fff' // 前景色\n};",
        "const palette = [\n  '#f00',\n  '#0f0' // 绿色\n];",
        'ctx.fillStyle = "#fff" // 白色背景',
        "const msg = '游戏开始'\n// 初始化画布\ninit();",
        "const msg = `分数 ${score}` // 分数",
        "const state = { data: 0 }; // 'data: text'",
        "const a = '/' \n'/ready' // separate statements",
        "const color = '#fff' // '//example.org' is a comment",
        "const text = '按 // 暂停'; const status = `玩家 ${name} // 得分 ${score}`",
        r"""const label = 'Let\'s go' // 提示""",
        r"""const r = /['"/]/; const color = 'red' // 颜色""",
        "const scale = width / height; const s = 'ok' // 比例",
    ],
)
def test_js_comments_after_literals(code):
    assert code_guard.check_javascript_code(code)
    assert code_guard.check_game_files({"main.js": code})
    assert code_guard.check_html_code(f"<script>{code}</script>")


@pytest.mark.parametrize("prefix", ["// /*\n", "const a='/*';", 'const a="/*";', "const a=`/*`;"])
def test_js_checks_both_comment_variants(prefix):
    result = code_guard.check_javascript_code(prefix + "fetch(x); document/**/['cookie']; // */")
    assert any("fetch" in reason for reason in result.reasons)
    assert any("cookie" in reason for reason in result.reasons)


@pytest.mark.parametrize(
    "markup",
    [
        "<!--><script>fetch('https://evil.com'); eval(document.cookie)</script>-->",
        "<!---><script>fetch('https://evil.com')</script>-->",
        "<!--x--!><iframe src='https://evil.com'></iframe>-->",
        "<![CDATA[><script>fetch('https://evil.com')</script>]]>",
        "<!unknown>",
        "<?xml version='1.0'?>",
        "</!bad>",
        "<!-- unclosed",
        "<!-- -- >",
        "<!-- --\t> -->",
        "<!-- --\n> -->",
        '<style></style title=">">',
        "<style></style ",
        "<textarea>未闭合",
    ],
)
def test_malformed_comments_and_declarations(markup):
    assert not code_guard.check_html_code(markup)
    assert not code_guard.check_game_files({"index.html": markup})


def test_normal_comments_and_local_stylesheet():
    page = (
        '<!doctype html><!-- game --><link rel="stylesheet" type="text/css" '
        'media="screen and (min-width: 480px)" href="./game.css">'
    )
    assert code_guard.check_game_files({"index.html": page, "game.css": CSS})


@pytest.mark.parametrize(
    "markup",
    [
        '<script>// </ script>\nfetch("https://evil.com"); eval(document.cookie);</script>',
        '<style>/* </ style> */ @import "https://evil.com/x.css";</style>',
        "<style></style x><script>eval(document.cookie)</script></style>",
        '<style></style/x><iframe srcdoc="x"></iframe><svg onload=alert(1)></style>',
        "<script></ScRiPt x><iframe></iframe></script>",
        *[
            f"<!-- --{space}><style> --><script>eval(document.cookie)</script></style>"
            for space in (" ", "\t", "\n")
        ],
        *[
            f"<{tag}><style></{tag}><script>eval(document.cookie)</script></style>"
            for tag in ("textarea", "title", "xmp", "noembed", "noframes", "noscript", "plaintext")
        ],
        "<noscript><style></style></noscript>",
        "<xmp>text</xmp>",
        "<noembed>text</noembed>",
        "<noframes>text</noframes>",
        "<plaintext>text",
    ],
)
def test_html_text_boundaries(markup):
    assert not code_guard.check_html_code(markup)
    assert not code_guard.check_game_files({"index.html": markup})


@pytest.mark.parametrize(
    "markup",
    [
        "<!DOCTYPE html><!-- 提示 --><noscript>请启用 JavaScript</noscript>",
        "<textarea><script>eval(document.cookie)</script><style></textarea>",
        "<title>练习 <style> 和 <script></title>",
        "<textarea>输入昵称</textarea><script>draw()</script>",
        "<script>const label = '</ script>';</script>",
        "<style>/* </ style> */</STYLE >",
        "<style></style x><script>draw()</script>",
        "<style></style/x><script>draw()</script>",
    ],
)
def test_safe_html_text(markup):
    assert code_guard.check_html_code(markup)
    assert code_guard.check_game_files({"index.html": markup})


@pytest.mark.parametrize(
    "attrs",
    [
        'rel="preload" href="game.css"',
        'rel="stylesheet" type="text/html" href="game.css"',
        'rel="stylesheet" href="https://example.org/game.css"',
        'rel="stylesheet" href="missing.css"',
        'rel="stylesheet" href="game.js"',
        'rel="stylesheet" href="game.css" onload="play()"',
        'rel="stylesheet" href="game.css" unknown',
        'rel="stylesheet" href="missing.css" href="game.css"',
    ],
)
def test_invalid_stylesheet_links(attrs):
    files = {"index.html": f"<link {attrs}>", "game.css": CSS, "game.js": JS}
    assert not code_guard.check_game_files(files)


@pytest.mark.parametrize(
    "markup",
    [
        "<iframe></iframe>",
        "<OBJECT>",
        "<embed>",
        "<base href='/'>",
        "<link>",
        '<link rel="stylesheet" href="a.css">',
        "<form>",
        "<frame>",
        "<meta HTTP-EQUIV=refresh>",
        "<svg onload='run()'>",
        "<button onClick = 'play()'>",
        "<img src=//example.org>",
        '<img src="hTTps://example.org">',
        '<img src="&#47;&#47;example.org">',
        '<a href="&#x6a;avascript:alert(1)">',
        '<a href="java&#x09;script:alert(1)">',
        '<img src="data:image/svg+xml,x">',
        '<script src="../a.js"></script>',
        "<script src></script>",
        '<script src=""></script>',
        '<span style="background:url(//example.org)">',
        "<script>fetch('x')",
        "<script/>",
        '<link rel="preload" href="style.css">',
    ],
)
def test_html_rules(markup):
    assert not code_guard.check_game_files({"a.HtMl": markup})


@pytest.mark.parametrize(
    "code",
    [
        r'@\import "local.css";',
        r'a { background: url("ht\tps://evil.com/x.png"); }',
        r"a { background: url(\h\t\t\p\s://evil.com/x.png); }",
        r'a { background: url("da\ta:image/svg+xml,<svg/>"); }',
        r"a { width: \expression(alert(1)); }",
        'a { background: url("\\68\r\nttps://evil.com/x.png"); }',
        '@\\69\r\nmport "local.css";',
        "@IMPORT 'local.css';",
        "@im/**/port url(x)",
        r"@\69mport 'a.css';",
        "a{background:url(https://example.org)}",
        "a{background:url( '//example.org' )}",
        "a{background:url(data:text/html,x)}",
        "a{background:url(javascript:run())}",
        '.a::after{content:"/*"} @import "https://evil.com/x.css"; .b::after{content:"*/"}',
        '.a::after{content:"/*"} @im/**/port "local.css"; .b::after{content:"*/"}',
    ],
)
def test_css_rules(code):
    assert not code_guard.check_css_code(code)
    assert not code_guard.check_game_files({"main.css": code})
    assert not code_guard.check_html_code(f"<style>{code}</style>")


@pytest.mark.parametrize(
    "url",
    [
        r"ht\09 tps://evil.com/a.png",
        r"ht\0a tps://evil.com/a.png",
        r"ht\0d tps://evil.com/a.png",
        r"da\09 ta:image/svg+xml,<svg/>",
        r"/\09 /evil.com/a.png",
        r"\01 //evil.com/a.png",
        r"\01 data:image/svg+xml,<svg/>",
        r"\01 \1f //example.org\02",
    ],
)
def test_css_url_controls(url):
    css = f'a {{ background: url("{url}"); }}'
    inline = f"""<div style="background: url('{url}')"></div>"""
    for result in (
        code_guard.check_css_code(css),
        code_guard.check_game_files({"game.css": css}),
        code_guard.check_html_code(f"<style>{css}</style>"),
        code_guard.check_html_code(inline),
        code_guard.check_css_code(f"a {{ background: url({url}); }}"),
        code_guard.check_css_code(f'a {{ background: image-set("{url}" 1x); }}'),
    ):
        assert any("URL" in reason for reason in result.reasons)


def test_url_normalization_keeps_interior_spaces():
    css = """content: 'ht tps://example.org or java script:run'"""
    assert code_guard.check_css_code(f".text::after {{ {css} }}")
    assert code_guard.check_html_code(f'<div style="{css}"></div>')
    assert code_guard.check_html_code('<div title="ht tps://example.org"></div>')


@pytest.mark.parametrize("newline", ["\n", "\r", "\r\n", "\f"])
@pytest.mark.parametrize(
    "tail", ["} .b { -moz-binding/**/: url(x); }", '} @im/**/port "local.css";']
)
def test_css_bad_string_ends_at_newline(newline, tail):
    css = '.a { content: "' + newline + tail
    assert not code_guard.check_css_code(css)
    assert not code_guard.check_html_code(f"<style>{css}</style>")


def test_css_crlf_continuation_keeps_comment_markers_in_string():
    css = '.a { content: "a\\\r\n/*"; } @im/**/port "local.css"; .b { content: "*/" }'
    assert not code_guard.check_css_code(css)


@pytest.mark.parametrize("newline", ["\n", "\r", "\r\n", "\f"])
@pytest.mark.parametrize("url", ["ht\\\ntps://evil.com/a.png", "da\\\nta:image/svg+xml,<svg/>"])
def test_css_line_continuations(newline, url):
    url = url.replace("\n", newline)
    code = f'a {{ background: url("{url}"); }}'
    assert not code_guard.check_css_code(code)
    assert not code_guard.check_game_files({"main.css": code})
    assert not code_guard.check_html_code(f"<style>{code}</style>")


@pytest.mark.parametrize(
    "name",
    [
        "",
        "/game.js",
        "../escape.js",
        "x/../../x.htm",
        "dir/a.js",
        r"..\x.css",
        r"C:\absolute.js",
        "x.js\n",
        "bad\x00.js",
        ".hidden.js",
        "a..js",
        "a%2fb.js",
        "__proto__",
        "README.md",
        "x.html.exe",
        "a.mjs",
        "a.svg",
        "CON.js",
        "a" * 62 + ".js",
    ],
)
def test_invalid_names(name):
    assert not is_safe_filename(name)
    with pytest.raises(ValueError):
        validate_filename(name)
    assert not code_guard.check_game_files({name: "x"})


def test_structured_reasons_and_legacy_unpacking():
    assert validate_filename("my-game_v2.min.JS") == "my-game_v2.min.JS"
    assert not code_guard.check_game_files({})
    result = code_guard.check_game_files({"bad.js": "fetch(x); eval(x)", "x.htm": "<iframe>"})
    ok, message = result
    assert not ok and "bad.js" in message and "iframe" in message
    assert len(result.reasons) == 3
    with pytest.raises(ValueError, match="iframe"):
        result.raise_for_error()


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (r"\u{1F3AE}\u0020\x41", "🎮 A"),
        (r"\u{000000041}", "A"),
        (r"\n\r\t\b\f\v\0", "\n\r\t\b\f\v\0"),
        (r"""\\\'\"\/\q\8\9""", "\\'\"/q89"),
        (r"\7\11\101\377\400", "\a\tAÿ 0"),
        (r"\\n\\x41\\u0030", r"\n\x41\u0030"),
        (r"\u{110000}", "\ufffd"),
    ],
)
def test_single_pass_string_decoding(source, expected):
    assert _decode_js(source) == expected


@pytest.mark.parametrize("newline", ["\r", "\n", "\r\n", "\u2028", "\u2029"])
def test_classic_script_line_endings(newline):
    assert code_guard.check_javascript_code(f"draw <!-- tick{newline}(ctx)")
    assert code_guard.check_javascript_code(f"draw{newline}  -->{newline}(ctx)")
    code = newline.join(["<!-- first", "document /*", "*/ /**/ --> second", ".cookie"])
    result = code_guard.check_javascript_code(code)
    assert result.reasons == ("禁止访问 cookie 或外部窗口",)


def test_annex_b_ignores_comment_body_syntax():
    code = "draw <!-- `open template\n(ctx); draw /*\n*/ --> fetch next wave\n(ctx);"
    assert code_guard.check_javascript_code(code)


def test_css_scheme_after_url_preprocessing():
    assert not code_guard.check_css_code(r'a { background: url("\01 cu\09 stom:icon"); }')


@pytest.mark.parametrize(
    "style",
    [
        r'p::after { content: "\000041\42 \g"; }',
        r'p::after { content: "\\69\0 \D800 \110000 "; }',
        r'canvas { background: url("local\ file.png"); }',
        r".sprite\+1 /* first player */ { color: red; }",
    ],
)
def test_css_local_escapes(style):
    assert code_guard.check_css_code(style)
    assert code_guard.check_html_code(f"<style>{style}</style>")
