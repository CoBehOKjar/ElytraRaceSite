"""Тестовые адреса для проверки базового шаблона и HTMX."""

from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.template import engines
from django.urls import include, path

PAGE = engines["django"].from_string(
    '{% extends "base.html" %}{% block content %}<p id="target">page</p>{% endblock %}'
)


def page(request: HttpRequest) -> HttpResponse:
    return HttpResponse(PAGE.render({}, request))


def with_message(request: HttpRequest) -> HttpResponse:
    messages.success(request, "Saved")
    return HttpResponse(PAGE.render({}, request))


def fragment(request: HttpRequest) -> HttpResponse:
    if request.method == "POST":
        messages.success(request, "Saved")
    return HttpResponse('<p id="target">fragment</p>')


urlpatterns = [
    path("", include("config.urls")),
    path("test/page/", page, name="test-page"),
    path("test/message/", with_message, name="test-message"),
    path("test/fragment/", fragment, name="test-fragment"),
]
