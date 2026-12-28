"""Синхронизация трёх процессов только в тесте общих лимитов."""

from multiprocessing import Barrier
from typing import Any

workers = 3
_first_success = {
    path: Barrier(workers, timeout=8) for path in ("/profile/minecraft/search/", "/api/v1")
}


def post_request(worker: Any, req: Any, environ: dict, resp: Any) -> None:
    # После первого успеха процесс ждёт остальные, чтобы не выбрать весь лимит в одиночку.
    if resp.status_code == 200 and (barrier := _first_success.pop(environ["PATH_INFO"], None)):
        barrier.wait()
