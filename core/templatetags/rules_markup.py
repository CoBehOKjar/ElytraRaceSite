"""Безопасный Markdown регламента с разметкой Discord."""

from django import template
from django.utils.safestring import SafeString, mark_safe
from markdown_it import MarkdownIt
from markdown_it.rules_inline.state_inline import Delimiter, StateInline

from core.services import RULE_MENTION, rule_mention_names

register = template.Library()


def _mention(state: StateInline, silent: bool) -> bool:
    match = RULE_MENTION.match(state.src, state.pos, state.posMax)
    if not match or match[1] not in state.env["mentions"]:
        return False
    if not silent:
        state.push("mention_open", "bdi", 1).attrSet("class", "rules-mention")
        state.push("text", "", 0).content = "@" + state.env["mentions"][match[1]]
        state.push("mention_close", "bdi", -1)
    state.pos = match.end()
    return True


@register.filter
def mention_parts(line: str, names: dict[str, str]) -> list[tuple[str, bool]]:
    parts = []
    start = 0
    for match in RULE_MENTION.finditer(line):
        if match[1] in names:
            parts.append((line[start : match.start()], False))
            parts.append(("@" + names[match[1]], True))
            start = match.end()
    parts.append((line[start:], False))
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
_parser.inline.ruler.before("emphasis", "mention", _mention)
_parser.inline.ruler.before("emphasis", "spoiler", _spoiler_marker)
_parser.inline.ruler2.before("fragments_join", "discord_markup", _discord_markup)


@register.filter
def rules_markdown(body: str) -> SafeString:
    # Рендерер экранирует текст и атрибуты, проверяет протоколы ссылок. Сырой HTML отключён.
    return mark_safe(_parser.render(body, {"mentions": rule_mention_names([body])}))  # noqa: S308
