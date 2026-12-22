from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from mctrans.translate.client import OpenAICompatClient, _patch_windows_socket_readable


def _fake_resp(content: str = '{"1": "译文"}'):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5,
                              prompt_tokens_details=None, completion_tokens_details=None),
    )


def test_patch_windows_socket_readable_handles_bad_socket(monkeypatch):
    import select
    import httpcore._backends.sync as h1sync
    import httpcore2._backends.sync as h2sync

    _patch_windows_socket_readable()

    class StaleSocket:
        def fileno(self):
            return 42

    class RaisingSocket:
        def fileno(self):
            raise OSError(10038, "在一个非套接字上尝试了一个操作。")

    def fail_select(*args, **kwargs):
        raise OSError(10038, "在一个非套接字上尝试了一个操作。")

    monkeypatch.setattr(select, "select", fail_select)
    assert h2sync.is_socket_readable(StaleSocket()) is True
    assert h2sync.is_socket_readable(RaisingSocket()) is True
    assert h1sync.is_socket_readable(StaleSocket()) is True
    assert h1sync.is_socket_readable(RaisingSocket()) is True


def test_openai_client_timeout_is_valid():
    c = OpenAICompatClient(base_url="http://127.0.0.1", api_key="k", model="m", timeout=75.0)
    raw = c._get_client()
    assert raw.timeout.connect == 15.0
    assert raw.timeout.read == 75.0
    assert "75.0" in repr(raw._client.timeout)
    c._reset_thread_client()


def test_openai_client_isolates_threads():
    import threading

    c = OpenAICompatClient(base_url="http://127.0.0.1", api_key="k", model="m")
    lock = threading.Lock()
    barrier = threading.Barrier(2)
    created = []

    def factory():
        with lock:
            obj = SimpleNamespace(id=len(created), closed=False)
            created.append(obj)
            return obj

    c._new_client = factory

    def worker():
        first = c._get_client().id
        barrier.wait(timeout=5)
        second = c._get_client().id
        return first, second

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(worker)
        f2 = pool.submit(worker)
        r1, r2 = f1.result(), f2.result()

    assert r1[0] == r1[1] and r2[0] == r2[1]
    assert r1[0] != r2[0]
    assert len(created) == 2


def test_openai_client_recovers_from_oserror_winerror_10038():
    c = OpenAICompatClient(base_url="http://127.0.0.1", api_key="k", model="m")
    clients = []

    class FakeInner:
        def __init__(self, fail: bool):
            self.fail = fail
            self.closed = False
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

        def _create(self, **kwargs):
            if self.fail:
                raise OSError(10038, "在一个非套接字上尝试了一个操作。")
            return _fake_resp('{"1": "成功"}')

        def close(self):
            self.closed = True

    def factory():
        inst = FakeInner(fail=len(clients) == 0)
        clients.append(inst)
        return inst

    c._new_client = factory
    assert c.complete("sys", "usr") == '{"1": "成功"}'
    assert len(clients) == 2
    assert clients[0].closed is True
    assert clients[1].closed is False
    assert c.usage.requests == 1


def test_openai_client_resets_after_api_connection_error():
    from openai import APIConnectionError

    c = OpenAICompatClient(base_url="http://127.0.0.1", api_key="k", model="m")
    clients = []

    class FakeInner:
        def __init__(self, fail: bool):
            self.fail = fail
            self.closed = False
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

        def _create(self, **kwargs):
            if self.fail:
                raise APIConnectionError(request=None)
            return _fake_resp('{"1": "恢复"}')

        def close(self):
            self.closed = True

    def factory():
        inst = FakeInner(fail=len(clients) == 0)
        clients.append(inst)
        return inst

    c._new_client = factory
    with pytest.raises(APIConnectionError):
        c.complete("sys", "usr")
    assert clients[0].closed is True
    assert c.complete("sys", "usr") == '{"1": "恢复"}'
    assert len(clients) == 2
