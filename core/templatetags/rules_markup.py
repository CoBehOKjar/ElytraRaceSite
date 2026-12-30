"""Безопасный Markdown регламента с разметкой Discord."""

import re

from django import template
from django.template.loader import render_to_string
from django.utils.safestring import SafeString, mark_safe
from markdown_it import MarkdownIt
from markdown_it.rules_inline.state_inline import Delimiter, StateInline

from core.services import RULE_MENTION, RuleMention, rule_mentions

register = template.Library()


def _mention(state: StateInline, silent: bool) -> bool:
    match = RULE_MENTION.match(state.src, state.pos, state.posMax)
    if not match or state.linkLevel:
        return False
    mention = state.env["mentions"].get(match[0])
    if not mention:
        return False
    if not silent:
        # Только автоэкранированный шаблон. Сырой HTML из Markdown отключён.
        state.push("html_inline", "", 0).content = render_to_string(
            "core/rules_mention.html", {"mention": mention}
        ).strip()
    state.pos = match.end()
    return True


# В истории сохраняем исходный Markdown, включая экранирование и примеры в коде.
_DIFF_PART = re.compile(r"\\.|(`+)[^`]*?\1|" + RULE_MENTION.pattern)


@register.filter
def mention_parts(line: str, names: dict[str, RuleMention]) -> list[tuple[str, RuleMention | None]]:
    parts = []
    start = 0
    for match in _DIFF_PART.finditer(line):
        if mention := names.get(match[0]):
            parts.append((line[start : match.start()], mention))
            start = match.end()
    parts.append((line[start:], None))
    return parts


def _spoiler_marker(state: StateInline, silent: bool) -> bool:
    if silent or state.linkLevel or not state.src.startswith("||", state.pos):
        return False
    state.push("text", "", 0).content = "||"
    state.delimiters.append(
        Delimiter(
            marker=ord("|"), length=0, token=len(state.tokens) - 1, end=-1, open=True, close=True
        )
    )
    state.pos += 2
    return True


def _discord_markup(state: StateInline) -> None:
    for token in state.tokens:
        if token.markup == "__" and token.tag == "strong":
            token.tag = "u"
    for marker in state.delimiters:
        if marker.marker != ord("|") or marker.end < 0:
            continue
        opening = state.tokens[marker.token]
        closing = state.tokens[state.delimiters[marker.end].token]
        opening.type, opening.tag, opening.nesting = "spoiler_open", "span", 1
        opening.attrSet("class", "rules-spoiler")
        closing.type, closing.tag, closing.nesting = "spoiler_close", "span", -1
        opening.content = closing.content = ""


_parser = (
    MarkdownIt("commonmark", {"html": False, "breaks": True})
    .enable("strikethrough")
    .disable("image")
)
_parser.inline.add_terminator_char("|")
_parser.inline.add_terminator_char("@")
_parser.inline.add_terminator_char("#")
_parser.inline.ruler.before("emphasis", "mention", _mention)
_parser.inline.ruler.before("emphasis", "spoiler", _spoiler_marker)
_parser.inline.ruler2.before("fragments_join", "discord_markup", _discord_markup)


@register.filter
def rules_markdown(body: str) -> SafeString:
    # Рендерер экранирует текст и атрибуты, проверяет протоколы ссылок. Сырой HTML отключён.
    return mark_safe(_parser.render(body, {"mentions": rule_mentions([body])}))  # noqa: S308
