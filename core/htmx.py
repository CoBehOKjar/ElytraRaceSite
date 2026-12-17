"""Помощники для запросов HTMX."""

from collections.abc import Callable

from django.contrib.messages import get_messages
from django.http import HttpRequest, HttpResponse
from django.template.loader import render_to_string


def is_htmx(request: HttpRequest) -> bool:
    """Запрос отправлен HTMX (заголовок HX-Request), а не обычным переходом."""
    return request.headers.get("HX-Request") == "true"


class HtmxMessagesMiddleware:
    """Доставляет сообщения django.contrib.messages в ответы HTMX.

    Частичный ответ не содержит блока сообщений из базового шаблона, поэтому
    непоказанные сообщения дописываются в конец ответа out-of-band вставкой
    в #messages. Ставится в MIDDLEWARE после MessageMiddleware.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        response = self.get_response(request)
        if not is_htmx(request) or response.streaming or 300 <= response.status_code < 400:
            return response
        if "HX-Redirect" in response or "HX-Location" in response:
            # Сообщения покажет страница, на которую уходит HTMX.
            return response
        if not response.get("Content-Type", "").startswith("text/html"):
            return response
        storage = get_messages(request)
        if storage.used or not len(storage):
            return response
        fragment = render_to_string(
            "partials/messages.html", {"messages": storage, "oob": True}, request=request
        )
        response.content = response.content + fragment.encode(response.charset)
        return response
