#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Markdown data structures and rendering helpers."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import quote


@dataclass
class MarkdownBlock:
    """A single renderable Markdown block."""

    type: str
    text: str = ""
    level: int = 0
    page: Optional[int] = None
    path: str = ""
    caption: str = ""
    meta: Dict[str, Any] = field(default_factory=dict)
    # paragraph 专用的行内 Markdown 粗斜体文本，只在渲染时使用；
    # text 保持纯文本，题注匹配等逻辑一律读 text。
    rich_text: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "type": self.type,
            "text": self.text,
            "rich_text": self.rich_text,
            "level": self.level,
            "page": self.page,
            "path": self.path,
            "caption": self.caption,
            "meta": self.meta,
        }


@dataclass
class MarkdownDocument:
    """A Markdown document built from PDF content blocks."""

    title: str
    source_pdf: str
    blocks: List[MarkdownBlock] = field(default_factory=list)
    meta: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "title": self.title,
            "source_pdf": self.source_pdf,
            "meta": self.meta,
            "blocks": [block.to_dict() for block in self.blocks],
        }


# 词边界上的下划线：前面或后面不是字母数字。词内的下划线（snake_case）在
# CommonMark 里不构成强调，原样保留，原始 Markdown 更易读。
_BOUNDARY_UNDERSCORE_RE = re.compile(r"(?<![^\W_])_|_(?![^\W_])")
# 自动链接：<scheme:…> 与 <user@host>；HTML 形态的尖括号由 _escape_html_like_text 处理
_AUTOLINK_OPEN_RE = re.compile(r"<(?=[A-Za-z][A-Za-z0-9+.-]{1,31}:|[^\s<>@]+@)")
# 实体引用：&amp; &#123; &#x1F;
_ENTITY_AMP_RE = re.compile(r"&(?=#?[A-Za-z0-9]{1,31};)")


def escape_literal_markdown(text: str) -> str:
    """转义纯文本里会被 CommonMark 解释的字面标记；样式标记不经过本函数。

    - 反斜杠、星号、反引号、左方括号、波浪线全部转义；
    - 下划线只在词边界转义；
    - 尖括号只转义自动链接形态（HTML 形态另由 _escape_html_like_text 转成实体）；
    - & 只在构成实体引用时转义。

    行首的块级标记（列表、引用、标题、分隔线、围栏）另见 _escape_paragraph_line_starts。
    """
    if not text or not any(ch in text for ch in "\\*_`[~<&"):
        return text
    text = text.replace("\\", "\\\\").replace("*", "\\*")
    text = _BOUNDARY_UNDERSCORE_RE.sub(r"\\_", text)
    text = text.replace("`", "\\`").replace("[", "\\[").replace("~", "\\~")
    text = _AUTOLINK_OPEN_RE.sub(r"\\<", text)
    return _ENTITY_AMP_RE.sub(r"\\&", text)


def _escape_inline_literals(
    text: str,
    *,
    has_markup: bool,
    plain_text: Optional[str] = None,
) -> str:
    """转义字面 Markdown 标记，或原样保留已生成的 rich_text。

    rich_text 由 format_spans_as_markdown 生成，生产时已经区分样式标记与
    字面字符（字面标记经 escape_literal_markdown 转义），并通过
    strip_inline_markdown 与 plain_text 做逐字校验；渲染阶段不再用字符对齐
    反推哪些星号是标记，避免 x**2、\\server 这类重复字符被错误解释（CHK-094）。
    """
    if has_markup:
        return text
    return escape_literal_markdown(text)


def _escape_html_like_text(text: str, *, preserve_style_separator: bool = False) -> str:
    """把会被 CommonMark 当作内联 HTML 或注释的尖括号文本转义为实体。

    preserve_style_separator=True 时保留 format_spans_as_markdown 在相邻样式
    run 之间插入的精确分隔符 ``<!-- -->``，其余 ``<!-- ... -->`` 注释照常转义。
    """
    pattern = r"<(?=/?[A-Za-z][A-Za-z0-9-]*(?:\s|/?>)|!--|![A-Za-z]|\?)"
    if preserve_style_separator:
        pattern = r"(?!<!-- -->)" + pattern
    return re.sub(pattern, "&lt;", text)


def _escape_paragraph_line_starts(
    text: str, *, has_markup: bool = False, plain_text: Optional[str] = None,
) -> str:
    # 仅跳过由系统生成的完整闭合围栏代码块；普通段落以未闭合的 ``` 开头
    # 时必须转义，否则会吞掉后续整篇文档（BUG-240）。
    raw_lines = text.splitlines()
    if (
        not has_markup
        and len(raw_lines) >= 2
        and re.match(r"^[ \t]{0,3}`{3,}", raw_lines[0])
        and any(re.match(r"^[ \t]{0,3}`{3,}[ \t]*$", ln) for ln in raw_lines[1:])
    ):
        return text
    text = _escape_inline_literals(
        text, has_markup=has_markup, plain_text=plain_text,
    )
    text = re.sub(
        r"^([ \t]{0,3})(\d{1,9})([.)])(?=[ \t]|$)",
        lambda match: f"{match.group(1)}{match.group(2)}\\{match.group(3)}",
        text,
        flags=re.MULTILINE,
    )
    text = re.sub(
        r"^([ \t]{0,3})([+*-])(?=[ \t]|$)",
        lambda match: f"{match.group(1)}\\{match.group(2)}",
        text,
        flags=re.MULTILINE,
    )
    # 独占一行的三个以上连字符是分隔线（或上一行的 Setext 下划线）；星号与下划线
    # 已被行内转义，这里只需处理连字符。必须消费第一个 '-'，零宽先行断言
    # 会把转义插在原字符前面，把 '---' 变成 '\\----'。
    text = re.sub(
        r"^([ \t]{0,3})(-(?:[ \t]*-){2,}[ \t]*$)",
        lambda match: f"{match.group(1)}\\{match.group(2)}",
        text,
        flags=re.MULTILINE,
    )
    text = re.sub(
        r"^([ \t]{0,3})(>)",
        lambda match: f"{match.group(1)}\\{match.group(2)}",
        text,
        flags=re.MULTILINE,
    )
    text = re.sub(
        r"^([ \t]{0,3})(#+)(?=[ \t]|$)",
        lambda match: f"{match.group(1)}\\{match.group(2)}",
        text,
        flags=re.MULTILINE,
    )
    text = re.sub(
        r"^([ \t]{0,3})(=+)(?=[ \t]*$)",
        lambda match: f"{match.group(1)}\\{match.group(2)}",
        text,
        flags=re.MULTILINE,
    )
    return _escape_html_like_text(text, preserve_style_separator=has_markup)


_UNICODE_LIST_BULLET_LINE_RE = re.compile(
    r"^(?P<indent>[ \t]*)(?P<open>\*{1,3}|_{1,3})?"
    r"(?P<bullet>[•▪▫◦‣⁃➢➣➤])(?P<close>(?P=open))?\s*"
)
_ALPHA_LIST_MARKER_LINE_RE = re.compile(
    r"^([ \t]*)((?:\((?:[A-Za-z]|[ivxlcdm]{1,4})\)|"
    r"(?:[A-Za-z]|[ivxlcdm]{1,4})\)))\s*",
    re.IGNORECASE,
)


def _normalize_unicode_bullet_line(line: str) -> str:
    match = _UNICODE_LIST_BULLET_LINE_RE.match(line)
    if not match:
        return line
    opening = match.group("open") or ""
    closing = match.group("close") or ""
    item_style = opening if opening and not closing else ""
    return f"{match.group('indent')}- {item_style}{line[match.end():]}"


_STYLED_LIST_MARKER_RE = re.compile(
    r"^(?P<indent>[ \t]*)(?P<open>\*{1,3})"
    r"(?P<marker>\d{1,3}[.)]|\((?:\d{1,3}|[A-Za-z]|[ivxlcdm]{1,4})\)|[A-Za-z]\)|[-+*])"
    r"(?P<close>(?P=open))?(?P<space>[ \t]+)"
    r"(?P<rest>.*)$",
    re.IGNORECASE,
)


def _find_closing_style_marker(rest: str, style: str) -> int:
    """在 rest 中定位与 style 精确匹配的闭标记位置（跳过更长星号串与转义星号）。"""
    style_len = len(style)
    i = 0
    n = len(rest)
    while i < n:
        if rest[i] == "\\":
            i += 2
            continue
        if rest[i] == "*":
            j = i
            while j < n and rest[j] == "*":
                j += 1
            if (j - i) == style_len:
                return i
            i = j
            continue
        i += 1
    return -1


def _normalize_styled_list_marker(line: str) -> str:
    """把整项或编号加粗的列表标记从样式里挪出来。

    PDF 里整项加粗的 ``(a) first`` / ``1. first`` 会渲染成 ``**(a) first**``
    / ``**1. first**``，仅编号加粗的会渲染成 ``**1.** Overview``；行首是 ``**``
    时 CommonMark 不认列表标记，整项退化为普通段落（BUG-208/254）。
    只识别真实列表标记（数字编号、(a)/a)、-/*/+），不误拆 ``**3.14**``、
    ``**Dr. Smith**``、``**Fig. 1:**``、``**a. first**`` 等非列表缩写。
    """
    match = _STYLED_LIST_MARKER_RE.match(line)
    if not match:
        return line
    style = match.group("open")
    marker = match.group("marker")
    close = match.group("close") or ""
    rest = match.group("rest")
    indent = match.group("indent")
    space = match.group("space")
    if close:
        return f"{indent}{marker}{space}{rest}"
    if rest.startswith(style):
        after = rest[len(style):]
        if not after or after[:1].isspace():
            return f"{indent}{marker}{space}{after}"
        return line
    close_at = _find_closing_style_marker(rest, style)
    if close_at != -1:
        inner = rest[:close_at]
        after = rest[close_at + len(style):]
        core = inner.strip()
        if core:
            return f"{indent}{marker}{space}{style}{core}{style}{after}"
        return f"{indent}{marker}{space}{after}"
    return line


def _render_list_block(
    text: str, *, has_markup: bool = False, plain_text: Optional[str] = None,
) -> str:
    # 行首 "* " 是列表标记而非字面星号，先统一成 "-" 再转义字面内容，
    # 否则 BUG-211 同源的转义会把项目符号本身转成正文。
    # rich_text 在生成期已把字面星号写成 "\*"（BUG-217），项目符号也不例外，
    # 带不带反斜杠都要认（CHK-095/BUG-233）。
    if has_markup:
        # 样式从圆点跨到项目文字时，先输出列表标记，再把开标记移到正文。
        # 样式只包圆点时，圆点被替换，配对标记也一起移除。
        text = re.sub(
            r"(?m)^(?P<indent>[ \t]*)(?P<style>\*{1,3})\\\*(?P<close>(?P=style))?[ \t]+",
            lambda m: m["indent"] + "- " + ("" if m["close"] else m["style"]),
            text,
        )
    text = re.sub(r"(?m)^([ \t]*)\\?\*(?=[ \t])", r"\1-", text)
    text = _escape_inline_literals(
        text, has_markup=has_markup, plain_text=plain_text,
    )
    text = _escape_html_like_text(text, preserve_style_separator=has_markup)
    lines = []
    for line_index, line in enumerate(text.splitlines()):
        line = _normalize_unicode_bullet_line(line)
        line = _normalize_styled_list_marker(line)
        line = _ALPHA_LIST_MARKER_LINE_RE.sub(r"\1- \2 ", line)
        line = re.sub(
            r"^(?P<prefix>[ \t]*(?:- |\d+[.)][ \t]+)?)(?P<marker>#+)(?=[ \t]|$)",
            lambda match: f"{match.group('prefix')}\\{match.group('marker')}",
            line,
        )
        line = re.sub(
            r"^(?P<prefix>[ \t]*(?:- |\d+[.)][ \t]+)?)(?P<marker>=+)(?=[ \t]*$)",
            lambda match: f"{match.group('prefix')}\\{match.group('marker')}",
            line,
        )
        if line_index > 0 and re.match(r"^\d{1,9}[.)][ \t]", line):
            lines.append("")
        lines.append(line)
    return "\n".join(lines).strip()


def render_block(block: MarkdownBlock) -> str:
    if block.type == "heading":
        level = min(max(block.level or 2, 1), 6)
        # 标题块内部可能带换行（OCR/排版把编号与标题文本拆成两行）；
        # 直接序列化会把后半段漏到正文。仅在标题渲染时归一为单行，
        # 段落换行策略保持不变。
        text = " ".join(block.text.split())
        # 标题文字同样来自 PDF 原文：字面星号、反斜杠与 HTML 形态尖括号
        # 必须转义，否则强调/转义/内联 HTML 会吞掉原字符（BUG-221）。
        text = _escape_inline_literals(text, has_markup=False)
        return f"{'#' * level} {_escape_html_like_text(text)}".strip()

    if block.type == "image":
        alt = block.caption.strip() or block.text.strip() or "PDF image"
        # alt 来自 PDF 原文，反斜杠与方括号必须作为字面字符保留。
        alt = alt.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")
        # path 是原始文件路径；空格、#、?、% 与括号不能参与 Markdown/URI 语法。
        path = quote(block.path, safe="/")
        return f"![{alt}]({path})"

    if block.type == "table":
        # 表格文本同样是 PDF 原文，按普通文本转义字面标记（BUG-221）。
        text = _escape_inline_literals(block.text.strip(), has_markup=False)
        return _escape_html_like_text(text)

    if block.type == "page_break":
        page = block.page if block.page is not None else ""
        return f"<!-- page {page} -->".strip()

    if block.type == "list":
        text = block.rich_text.strip() if block.rich_text.strip() else block.text.strip()
        return _render_list_block(
            text,
            has_markup=bool(block.rich_text.strip()),
            plain_text=block.text.strip(),
        )

    if block.type == "paragraph":
        text = block.rich_text.strip() if block.rich_text.strip() else block.text.strip()
        return _escape_paragraph_line_starts(
            text, has_markup=bool(block.rich_text.strip()), plain_text=block.text,
        )
    return block.text.strip()


_LIST_MARKER_WIDTH_RE = re.compile(
    r"^[ \t]*(?P<marker>(?:[-+*])|(?:\d{1,9}[.)]))(?P<space>[ \t]+)"
)


def _list_marker_width(rendered: str) -> int:
    """列表块内最宽标记的正文列宽度（如 ``"100. "`` → 5，``"- "`` → 2）。

    BUG-242：子项缩进必须对齐上级正文列；固定 4 格对 3 位编号不足，
    子项会被 CommonMark 解释成代码块。同块后续项从 99. 走到 100. 时
    只看首行会把 100. 的子项缩成代码块。
    """
    width = 2
    for line in rendered.splitlines():
        if not line.strip():
            continue
        match = _LIST_MARKER_WIDTH_RE.match(line)
        if match:
            width = max(width, len(match.group("marker")) + len(match.group("space")))
    return width


def render_markdown(document: MarkdownDocument) -> str:
    # 顶层标题同样来自 PDF 原文：字面星号/反引号/方括号会改变标题内容（BUG-221 同源）。
    # 标题里的换行会把 H1 拆成多行，后续行变成正文。
    title_plain = re.sub(r"[\r\n]+", " ", document.title or "")
    title_plain = re.sub(r"[ \t]{2,}", " ", title_plain).strip()
    title = _escape_html_like_text(
        _escape_inline_literals(title_plain, has_markup=False)
    )
    parts = [f"# {title}", ""]
    # 同一页内连续 list 块按缩进 x0 维护栈：每个块与最近的上级比较，
    # 同级兄弟块共享同一深度（只与上一块比较会让第二个兄弟丢失缩进）。
    # 栈元素为 (x0, 子项缩进列)。3 位编号（如 "100. "）的正文列是 5 而不是
    # 固定的 4；子项只缩 4 格会被 CommonMark 当成代码块（BUG-242）。
    list_stack: List[Tuple[float, int]] = []
    last_list_page: Optional[int] = None
    last_list_column: Optional[int] = None
    last_list_bbox: List[float] = []
    for block in document.blocks:
        rendered = render_block(block)
        if block.type == "list":
            bbox = (block.meta or {}).get("bbox") or []
            column = (block.meta or {}).get("column", -1)
            column = -1 if column is None else int(column)
            # 换页或换栏都意味着新的列表上下文：右栏列表即使 x0 更大、
            # 纵向位置更低，也不能继承左栏最后一项的缩进栈（CHK-094）。
            if (
                block.page != last_list_page
                or (last_list_column is not None and column != last_list_column)
            ):
                list_stack = []
                last_list_bbox = []
            if len(bbox) >= 4:
                x0 = float(bbox[0])
                # 只有位于上一 list 块下方的块才是子项；并排的右栏列表
                # （同页、y 起点相同或更靠上）按新的顶层列表处理。
                side_by_side = (
                    len(last_list_bbox) >= 4
                    and float(bbox[1]) <= float(last_list_bbox[1]) + 2.0
                )
                if side_by_side:
                    list_stack = []
                while list_stack and x0 <= list_stack[-1][0] + 4.0:
                    list_stack.pop()
                depth = min(len(list_stack), 3)
                # 子项缩进取「4 格 × 深度」与上级正文列中的较大者；
                # 上级正文列由上级标记宽度算出（如 "100. " → 5）。
                indent = max(4 * depth, list_stack[-1][1] if list_stack else 0)
                if depth:
                    rendered = "\n".join(
                        f"{' ' * indent}{line}" for line in rendered.splitlines()
                    )
                if len(list_stack) < 3:
                    list_stack.append((x0, indent + _list_marker_width(rendered)))
                last_list_bbox = [float(value) for value in bbox[:4]]
            else:
                list_stack = []
                last_list_bbox = []
            last_list_page = block.page
            last_list_column = column
        elif block.type != "page_break":
            list_stack = []
            last_list_page = None
            last_list_column = None
            last_list_bbox = []
        if rendered:
            parts.append(rendered)
            parts.append("")
    return "\n".join(parts).rstrip() + "\n"


def render_blocks(blocks: Iterable[MarkdownBlock]) -> str:
    rendered = [render_block(block) for block in blocks]
    return "\n\n".join(r for r in rendered if r).rstrip() + "\n"


__all__ = [
    "MarkdownBlock",
    "MarkdownDocument",
    "render_block",
    "render_blocks",
    "render_markdown",
]
