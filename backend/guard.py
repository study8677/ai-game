"""Static checks for untrusted game code. A sandbox and CSP are still required."""

import re
from dataclasses import dataclass
from itertools import chain

import html5lib
import tree_sitter_javascript
from html5lib.constants import namespaces
from tree_sitter import Language, Node, Parser

_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}")
_DEVICE = re.compile(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])", re.I)
_EXTENSIONS = (".html", ".htm", ".js", ".css")


def is_safe_filename(name: str) -> bool:
    """Only flat ASCII names, including on Windows ZIP extractors."""
    return bool(
        isinstance(name, str)
        and _NAME.fullmatch(name)
        and ".." not in name
        and not _DEVICE.fullmatch(name.split(".", 1)[0])
        and name.lower().endswith(_EXTENSIONS)
    )


def validate_filename(name: str) -> str:
    if not is_safe_filename(name):
        raise ValueError("文件名或扩展名不合法")
    return name


@dataclass(frozen=True)
class CheckResult:
    reasons: tuple[str, ...] = ()

    @property
    def is_safe(self) -> bool:
        return not self.reasons

    def __bool__(self):
        return self.is_safe

    def __iter__(self):
        # Preserve the original (ok, message) unpacking interface.
        yield self.is_safe
        yield "；".join(self.reasons) or "安全检查通过"

    def raise_for_error(self):
        if self.reasons:
            raise ValueError("；".join(self.reasons))


_JS_LANGUAGE = Language(tree_sitter_javascript.language())
_JS_ESCAPE = re.compile(
    r"\\(?:(?P<continuation>\r\n|[\r\n\u2028\u2029])"
    r"|u\{(?P<point>[0-9a-fA-F]+)\}|u(?P<unit>[0-9a-fA-F]{4})|x(?P<byte>[0-9a-fA-F]{2})"
    r"|(?P<octal>[0-3]?[0-7]{1,2})|(?P<other>.))",
    re.DOTALL,
)
_JS_SPECIAL = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "v": "\v"}
_CSS_ESCAPE = re.compile(
    r"\\(?:(?P<hex>[0-9a-f]{1,6})(?:\r\n|[ \t\r\n\f])?|(?P<other>[^\r\n\f])|\r\n|[\r\n\f])",
    re.I,
)
_JS_LINE_BREAK = re.compile(rb"[\r\n]|\xe2\x80[\xa8\xa9]")
_JS_COMMENTS = {"comment", "html_comment", "hash_bang_line"}
_PROPERTY = re.compile(r"[\w$]+")
_URL = re.compile(
    r"""\b(?:https?|wss?|ftp|javascript|vbscript)\s*:|(?:^|['"`(=,\s])data\s*:""", re.I
)
_JS_URL = re.compile(r"(?:https?|wss?|ftp)\s*://|\b(?:javascript|vbscript)\s*:", re.I)
# Bare mixed slashes are common in text art. With a host, either separator counts.
_JS_LITERAL_URL = re.compile(r"(?:[/\\]{2}(?=\S)|(?:/{2}|\\{2})$|data\s*:)", re.I)
_URL_REASON = "禁止外链或危险 URL 协议"
_NETWORK_PATH = re.compile(r"""(?:^|[\s,('"\x60=])//""")
_JS_RULES = (
    (
        re.compile(r"\b(fetch|XMLHttpRequest|WebSocket|sendBeacon|EventSource)\b", re.I),
        "禁止网络 API",
    ),
    (
        re.compile(r"\beval\b|\bnew\s+function\b|\.\s*function\b", re.I),
        "禁止动态执行代码",
    ),
    (
        re.compile(r"""\bset(?:Timeout|Interval)\s*(?:`|\(+\s*['"`])""", re.I),
        "禁止字符串定时器",
    ),
    (
        re.compile(
            r"\b(?:document\s*\.\s*cookie|(?:window|self|globalThis|frames)\s*\.\s*(?:top|parent)"
            r"|(?:parent|top)\s*\.\s*"
            r"(?:document|window|location|postMessage|frames|top|parent|opener|eval)"
            r"|opener)\b",
            re.I,
        ),
        "禁止访问 cookie 或外部窗口",
    ),
    (
        re.compile(
            r"\b(?:document\s*\.\s*write(?:ln)?"
            r"|(?:window|self|globalThis|frames|top|parent)\s*\.\s*open"
            r"|insertAdjacentHTML|import|require)\s*[(`]"
            r"|\b(?:innerHTML|outerHTML)\s*(?:\+|&&|\|\||\?\?)?=(?!=)",
            re.I,
        ),
        "禁止动态加载或注入 HTML",
    ),
)
_CSS_RULE = re.compile(r"@\s*import\b|expression\s*\(|-moz-binding\s*:", re.I)
_CSS_URL = re.compile(r"""url\(\s*(['"]?)([^)]*)""", re.I)
_CSS_SCHEME = re.compile(r"[a-z][\w+.-]*:", re.I)
_UNSUPPORTED_TEXT = {"xmp", "noembed", "noframes", "plaintext"}
_TEXT_TAGS = {"script", "style", "title", "textarea", "noscript", *_UNSUPPORTED_TEXT}
_DANGEROUS_TAGS = {
    "iframe",
    "frame",
    "frameset",
    "object",
    "embed",
    "base",
    "link",
    "form",
    *_UNSUPPORTED_TEXT,
}
_C0_AND_SPACE = "".join(map(chr, range(0x21)))
_URL_WHITESPACE = str.maketrans("", "", "\t\r\n")


def _strip_url_controls(value: str) -> str:
    """Apply WHATWG URL preprocessing to a decoded value, preserving interior spaces."""
    return value.strip(_C0_AND_SPACE).translate(_URL_WHITESPACE)


def _check_js_url(value: str, reasons: set[str]):
    url = _strip_url_controls(value)
    if _JS_URL.search(url) or _JS_LITERAL_URL.match(url):
        reasons.add(_URL_REASON)


def _check_url(value: str) -> set[str]:
    if _URL.search(value) or _NETWORK_PATH.search(value.replace("\\", "/")):
        return {_URL_REASON}
    return set()


def _css_string_end(code: str, start: int, quote: str) -> int:
    i = start
    while i < len(code):
        if code[i] == quote or code[i] in "\r\n\f":
            return i
        if code[i] == "\\" and (escape := _CSS_ESCAPE.match(code, i)):
            # Includes CRLF continuations and the optional whitespace after hex.
            i = escape.end()
        else:
            i += 1
    return len(code)


def _js_escape(match: re.Match) -> str:
    if match["continuation"]:
        return ""
    if char := match["other"]:
        return _JS_SPECIAL.get(char, char)
    if octal := match["octal"]:
        return chr(int(octal, 8))
    value = int(match["point"] or match["unit"] or match["byte"], 16)
    return chr(value) if value <= 0x10FFFF else "\ufffd"


def _decode_js(source: str) -> str:
    # Match once: a literal backslash produced here must never start another escape.
    return _JS_ESCAPE.sub(_js_escape, source)


def _css_escape(match: re.Match) -> str:
    if not match["hex"]:
        return match["other"] or ""
    value = int(match["hex"], 16)
    if not value or 0xD800 <= value <= 0xDFFF or value > 0x10FFFF:
        return "\ufffd"
    return chr(value)


def _template_parts(node: Node, source: bytes):
    """Expose every cooked segment, with the actual expression nodes between them."""
    start = node.start_byte + 1
    for child in node.named_children:
        if child.type == "template_substitution":
            yield "`", _decode_js(source[start : child.start_byte].decode())
            yield "", "+"
            yield from child.named_children
            yield "", "+"
            start = child.end_byte
    end = node.end_byte
    if source[end - 1 : end] == b"`":
        end -= 1
    yield "`", _decode_js(source[start:end].decode())


def _classic_script(root: Node, source: bytes) -> bytes:
    """Recognize Annex B line comments at token boundaries in classic scripts."""
    if b"<!--" not in source and b"-->" not in source:
        return source
    result = bytearray(source)
    pending = [root]
    previous = 0
    line_start = True
    while pending:
        node = pending.pop()
        kind = node.type
        if node.is_missing or node.end_byte <= previous:
            continue
        # Traverse substitutions, but never interpret template text, quoted strings
        # or regexp contents as code.
        if node.child_count and kind not in {"string", "regex"}:
            pending.extend(reversed(node.children))
            continue
        start = node.start_byte
        if start < previous:
            # The comment body was parsed as a token spanning multiple lines.
            # Reparse before deciding whether later markers are inside literals.
            break
        if _JS_LINE_BREAK.search(source, previous, start):
            line_start = True
        previous = node.end_byte
        if kind == "comment":
            # A multiline comment containing a line terminator counts as one.
            if _JS_LINE_BREAK.search(source, start, previous):
                line_start = True
            continue
        if kind in {"<", "--", "html_comment", "ERROR"} and (
            source.startswith(b"<!--", start) or (line_start and source.startswith(b"-->", start))
        ):
            # Keep byte offsets and avoid merging a preceding slash with the marker.
            result[start : start + 3] = b" //"
            end = _JS_LINE_BREAK.search(source, start)
            previous = end.start() if end else len(source)
        line_start = False
    return bytes(result)


def _js_tokens(root: Node, source: bytes, reasons: set[str]):
    """Emit (quote, value) pairs. Only string and template tokens have quotes."""
    pending = [root]
    deferred = []
    while pending or deferred:
        if not pending:
            # Scan earlier comma operands separately, outside the value's context.
            yield "", ";"
            pending.append(deferred.pop())
        node = pending.pop()
        if isinstance(node, tuple):
            yield node
            continue
        kind = node.type
        if node.is_missing or kind in _JS_COMMENTS:
            continue
        if kind == "string":
            text = node.text.decode()
            yield text[0], _decode_js(text[1:-1])
        elif kind == "template_string":
            pending.extend(reversed(list(_template_parts(node, source))))
        elif kind == "regex":
            # Neither quotes nor slashes inside a regexp are string/comment delimiters.
            yield "", "/regexp/"
        elif kind == "optional_chain":
            # Only obj?.name needs a dot. Calls and subscripts keep their own delimiters.
            if node.parent.type == "member_expression":
                yield "", "."
        elif kind == "[" and node.parent.type == "subscript_expression":
            # Only a subscript can fold to a property, never an array literal.
            yield "", "<subscript>"
        elif kind == "parenthesized_expression":
            pending.extend(reversed(node.named_children))
        elif kind == "sequence_expression":
            operands = [child for child in node.named_children if child.type not in _JS_COMMENTS]
            if operands:
                pending.append(operands[-1])
                deferred.extend(operands[:-1])
        elif node.child_count:
            pending.extend(reversed(node.children))
        else:
            text = _decode_js(node.text.decode())
            # Catch references passed as values, including shorthand properties.
            if text == "Function" and "identifier" in kind:
                reasons.add("禁止动态执行代码")
            yield "", text


def _normalized_js(root: Node, source: bytes, reasons: set[str]) -> str:
    parts = []
    values = []
    quote = ""
    joining = False
    # Flush the last literal chain even when the script omits its final semicolon.
    for delimiter, text in chain(_js_tokens(root, source, reasons), [("", "")]):
        if values and not joining and not delimiter and text == "+":
            joining = True
            continue
        if values and not (joining and delimiter):
            value = "".join(values)
            if len(values) > 1:
                _check_js_url(value, reasons)
            values.clear()
            if (
                not delimiter
                and not joining
                and text == "]"
                and parts
                and parts[-1] == "<subscript>"
                and _PROPERTY.fullmatch(value)
            ):
                parts[-1] = "." + value
                continue
            # Keep delimiters for string arguments and tagged calls. The contents
            # have already been checked as data and are not executable tokens.
            parts.append(quote + quote)
            if joining:
                parts.append("+")
        joining = False
        if delimiter:
            _check_js_url(text, reasons)
            if not values:
                quote = delimiter
            values.append(text)
        else:
            parts.append(text)
    return " ".join(parts)


def _javascript(code: str) -> set[str]:
    reasons = set()
    parser = Parser(_JS_LANGUAGE)
    # The grammar's html_comment can consume a bare CR and the following line.
    source = code.replace("\r\n", "\n").replace("\r", "\n").encode()
    while True:
        root = parser.parse(source).root_node
        classic = _classic_script(root, source)
        if classic == source:
            break
        source = classic
    if root.has_error:
        reasons.add("JavaScript 语法无法可靠解析")
    normalized = _normalized_js(root, source, reasons)
    for rule, reason in _JS_RULES:
        match = rule.search(normalized)
        if match:
            reasons.add(f"{reason} ({match[1]})" if match.groups() else reason)
    return reasons


def _css_variants(code: str, reasons: set[str]):
    yield code
    parts = []
    start = i = 0
    while i < len(code):
        if code[i] == "\\":
            i += 2
        elif code[i] in "'\"":
            # Strings can supply URLs without url(), e.g. inside image-set().
            end = _css_string_end(code, i + 1, code[i])
            value = _CSS_ESCAPE.sub(_css_escape, code[i + 1 : end])
            reasons.update(_check_url(_strip_url_controls(value)))
            i = end + 1
        elif code.startswith("/*", i):
            close = code.find("*/", i + 2)
            if close < 0:
                break
            parts.append(code[start:i])
            start = i = close + 2
        else:
            i += 1
    if parts:
        parts.append(code[start:])
        yield "".join(parts)


def _css(code: str) -> set[str]:
    reasons = set()
    for source in _css_variants(code, reasons):
        decoded = _CSS_ESCAPE.sub(_css_escape, source)
        reasons.update(_check_url(decoded))
        for match in _CSS_URL.finditer(decoded):
            quote, value = match.groups()
            if quote:
                value = value.partition(quote)[0]
            url = _strip_url_controls(value)
            reasons.update(_check_url(url))
            if _CSS_SCHEME.match(url):
                reasons.add("禁止 CSS 导入或执行代码")
        if _CSS_RULE.search(source) or _CSS_RULE.search(decoded):
            reasons.add("禁止 CSS 导入或执行代码")
    return reasons


_HTML_TREE = html5lib.getTreeBuilder("etree", fullTree=True)
_HTML_ERRORS = {
    "duplicate-attribute",
    "expected-dashes-or-doctype",
    "expected-tag-name-but-got-question-mark",
    "expected-closing-tag-but-got-char",
    "incorrect-comment",
    "unexpected-bang-after-double-dash-in-comment",
    "eof-in-script-in-script",
}


class _GameHTML(html5lib.HTMLParser):
    def parseError(self, errorcode="unknown-error", datavars=None):
        tag = (datavars or {}).get("name")
        if (
            errorcode in _HTML_ERRORS
            or errorcode.startswith("eof-in-comment")
            or ("doctype" in errorcode and not errorcode.startswith("expected-doctype-but-got-"))
            or (errorcode == "unexpected-start-tag-ignored" and tag in _DANGEROUS_TAGS)
            or (errorcode == "non-void-element-with-trailing-solidus" and tag in _TEXT_TAGS)
            or (errorcode == "expected-named-closing-tag-but-got-eof" and tag in _TEXT_TAGS)
        ):
            raise ValueError("HTML 格式无效")
        # HTML5 discards attributes on end tags. Preserve the existing restriction
        # on ambiguous values while allowing simple stray names like </style x>.
        if errorcode == "attributes-in-end-tag":
            if any(value for _, value in self.tokenizer.currentToken["data"]):
                raise ValueError("HTML 结束标签格式无效")
        super().parseError(errorcode, datavars)


def _local_name(name: str) -> str:
    # ElementTree expands SVG, MathML and XLink names to {namespace}localName.
    return name.split("}", 1)[-1].lower() if name.startswith("{") else name.lower()


def _local_asset(value: str, extension: str, names: set[str]) -> bool:
    name = value.removeprefix("./")
    return (
        is_safe_filename(name) and name.lower().endswith(extension) and (not names or name in names)
    )


def _check_element(element, names: set[str], reasons: set[str]):
    tag = _local_name(element.tag)
    attrs = element.attrib
    if tag in _DANGEROUS_TAGS:
        local_css = (
            tag == "link"
            and names
            and attrs.keys() <= {"rel", "href", "type", "media"}
            and attrs.get("rel", "").lower() == "stylesheet"
            and attrs.get("type", "text/css").lower() == "text/css"
            and _local_asset(attrs.get("href", ""), ".css", names)
        )
        if not local_css:
            reasons.add(f"禁止 HTML 标签 <{tag}>")
    if tag == "meta" and "http-equiv" in attrs:
        reasons.add("禁止 meta http-equiv")
    for key, value in attrs.items():
        if key.startswith(f"{{{namespaces['xmlns']}}}") and value in namespaces.values():
            continue
        name = _local_name(key)
        if name.startswith("on") or name == "srcdoc":
            reasons.add("禁止 HTML 事件处理器或嵌套文档")
        reasons.update(_check_url(value))
        reasons.update(_check_url(_strip_url_controls(value)))
        if name == "style":
            reasons.update(_css(value))
        if tag == "script" and name in {"src", "href"} and not _local_asset(value, ".js", names):
            reasons.add("脚本必须来自本地游戏文件")

    if tag in {"script", "style", "noscript"}:
        # Foreign content can contain comments and child elements. Include every
        # direct text node in order, excluding comment bodies. Visit children separately.
        text = (element.text or "") + "".join(child.tail or "" for child in element)
        if tag == "noscript":
            if "<" in text or len(element):
                reasons.add("noscript 仅允许纯文本提示")
        elif tag == "script":
            reasons.update(_javascript(text))
        else:
            reasons.update(_css(text))


def _html(code: str, names: set[str]) -> set[str]:
    parser = _GameHTML(tree=_HTML_TREE)
    try:
        document = parser.parse(code, scripting=True)
    except (AssertionError, ValueError, RecursionError):
        return {"HTML 格式无效"}
    reasons = set()
    if any(node.name in _TEXT_TAGS for node in parser.tree.openElements):
        reasons.add("HTML 文本标签未闭合")
    for element in document.iter():
        if not isinstance(element.tag, str):
            if re.search(r"--\s+>", element.text or ""):
                reasons.add("HTML 注释格式无效")
        else:
            _check_element(element, names, reasons)
    return reasons


class SecurityGuard:
    def check_javascript_code(self, code: str) -> CheckResult:
        return CheckResult(tuple(sorted(_javascript(code))))

    def check_css_code(self, code: str) -> CheckResult:
        return CheckResult(tuple(sorted(_css(code))))

    def check_html_code(self, code: str) -> CheckResult:
        return CheckResult(tuple(sorted(_html(code, set()))))

    def check_game_files(self, files: dict[str, str]) -> CheckResult:
        if not files:
            return CheckResult(("文件集为空",))
        reasons = []
        names = set(files)
        for name, code in files.items():
            if not is_safe_filename(name):
                reasons.append("文件名或扩展名不合法")
                continue
            if name.lower().endswith(".js"):
                errors = _javascript(code)
            elif name.lower().endswith(".css"):
                errors = _css(code)
            else:
                errors = _html(code, names)
            reasons.extend(f"{name}: {reason}" for reason in sorted(errors))
        return CheckResult(tuple(reasons))


code_guard = SecurityGuard()
