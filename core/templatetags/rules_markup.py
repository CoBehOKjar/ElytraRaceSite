"""Безопасный Markdown регламента с разметкой Discord."""

from django import template
from django.utils.safestring import SafeString, mark_safe
from markdown_it import MarkdownIt
from markdown_it.rules_inline.state_inline import Delimiter, StateInline

register = template.Library()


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
_parser.inline.ruler.before("emphasis", "spoiler", _spoiler_marker)
_parser.inline.ruler2.before("fragments_join", "discord_markup", _discord_markup)


@register.filter
def rules_markdown(body: str) -> SafeString:
    # Рендерер экранирует текст и атрибуты, проверяет протоколы ссылок. Сырой HTML отключён.
    return mark_safe(_parser.render(body))  # noqa: S308
