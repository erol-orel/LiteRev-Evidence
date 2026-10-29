"""Fakes of the Anthropic SDK's surface that claude_provider uses, for tests that make no network
call and need no key: a client whose `beta.messages.create` and `beta.messages.stream` record the
request and answer a message built here, sync and async. No import of the SDK: the suite runs
with and without it."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any


def message(text: str = '{"ok": true}', *, model: str = "claude-haiku-5-5", stop: str = "end_turn",
            input_tokens: int = 100, output_tokens: int = 20, cache_read: int = 0, cache_write: int = 0,
            blocks: list | None = None, iterations: list | None = None, category: str | None = None):
    """A Claude message as the SDK returns it (only the fields the adapter reads)."""
    content = blocks if blocks is not None else [SimpleNamespace(type="text", text=text)]
    usage = SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens,
                            cache_read_input_tokens=cache_read, cache_creation_input_tokens=cache_write,
                            iterations=iterations)
    return SimpleNamespace(id="msg_test", model=model, content=content, stop_reason=stop,
                           stop_details=SimpleNamespace(category=category) if category else None, usage=usage)


def block(kind: str, text: str = "") -> SimpleNamespace:
    if kind == "text":
        return SimpleNamespace(type="text", text=text)
    if kind == "thinking":
        return SimpleNamespace(type="thinking", thinking="", signature="sig")
    return SimpleNamespace(type=kind)


class _SyncStream:
    """`text_stream`, `get_final_message` and `current_message_snapshot`, as the SDK's stream
    has them. With `fail`, the stream breaks after its pieces (an error event, a dropped
    connection): `get_final_message` raises it, and the snapshot is what had arrived (`snapshot`;
    None stands for nothing yet, where the SDK asserts)."""

    def __init__(self, pieces, final, fail: BaseException | None = None, snapshot=None):
        self.text_stream = iter(pieces)
        self._final, self._fail, self._snapshot = final, fail, snapshot

    def get_final_message(self):
        if self._fail is not None:
            raise self._fail
        return self._final

    @property
    def current_message_snapshot(self):
        assert self._snapshot is not None
        return self._snapshot


class _SyncManager:
    def __init__(self, owner: "FakeClient", pieces, final, fail_on_enter: BaseException | None):
        self.owner, self.pieces, self.final, self.fail = owner, pieces, final, fail_on_enter
        self.exited = False

    def __enter__(self):
        if self.fail is not None:
            raise self.fail
        return _SyncStream(self.pieces, self.final, self.owner.fail_mid_stream, self.owner.snapshot)

    def __exit__(self, *exc):
        self.exited = True
        self.owner.closed_streams += 1
        return False


class FakeClient:
    """`client.beta.messages.create(**req)` and `client.beta.messages.stream(**req)`, recorded."""

    def __init__(self, reply: Any = None, pieces: list[str] | None = None, error: BaseException | None = None,
                 fail_on_enter: BaseException | None = None, fail_mid_stream: BaseException | None = None,
                 snapshot: Any = None):
        self.reply = reply if reply is not None else message()
        self.pieces = pieces if pieces is not None else ['{"ok"', ': true}']
        self.error = error
        self.fail_on_enter = fail_on_enter
        self.fail_mid_stream = fail_mid_stream
        self.snapshot = snapshot
        self.requests: list[dict] = []
        self.methods: list[str] = []
        self.timeouts: list[Any] = []
        self.closed_streams = 0
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create, stream=self._stream))

    def _create(self, **request):
        self.requests.append(request)
        self.methods.append("create")
        if self.error is not None:
            raise self.error
        return self.reply

    def _stream(self, **request):
        self.requests.append(request)
        self.methods.append("stream")
        if self.error is not None:
            raise self.error
        return _SyncManager(self, self.pieces, self.reply, self.fail_on_enter)

    def factory(self, timeout):
        self.timeouts.append(timeout)
        return self


async def _aiter(items):
    for item in items:
        yield item


class _AsyncStream:
    def __init__(self, pieces, final, fail: BaseException | None = None, snapshot=None):
        self.text_stream = _aiter(pieces)
        self._final, self._fail, self._snapshot = final, fail, snapshot

    async def get_final_message(self):
        if self._fail is not None:
            raise self._fail
        return self._final

    @property
    def current_message_snapshot(self):
        assert self._snapshot is not None
        return self._snapshot


class _AsyncManager:
    def __init__(self, owner: "FakeAsyncClient", pieces, final, fail_on_enter):
        self.owner, self.pieces, self.final, self.fail = owner, pieces, final, fail_on_enter

    async def __aenter__(self):
        if self.fail is not None:
            raise self.fail
        return _AsyncStream(self.pieces, self.final, self.owner.fail_mid_stream, self.owner.snapshot)

    async def __aexit__(self, *exc):
        self.owner.closed_streams += 1
        return False


class FakeAsyncClient(FakeClient):
    """The async twin: `create` is awaited, `stream` is an async context manager, and the client
    is closed once its call or its stream ends."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.closed = 0
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._acreate, stream=self._astream))

    async def _acreate(self, **request):
        return self._create(**request)

    def _astream(self, **request):
        self.requests.append(request)
        self.methods.append("stream")
        if self.error is not None:
            raise self.error
        return _AsyncManager(self, self.pieces, self.reply, self.fail_on_enter)

    async def close(self):
        self.closed += 1


class FakeOpenAI:
    """An OpenAI client of the shape llm_usage.instrument wraps: `chat.completions.create` and
    `embeddings.create`, which record that they were called and answer an OpenAI completion."""

    def __init__(self, timeout: Any = 90.0):
        self.timeout = timeout
        self.chat_calls: list[dict] = []
        self.embedding_calls: list[dict] = []

        def chat_create(**kwargs):
            self.chat_calls.append(kwargs)
            return SimpleNamespace(
                model=kwargs.get("model"),
                choices=[SimpleNamespace(index=0, finish_reason="stop",
                                         message=SimpleNamespace(role="assistant", content='{"ok": true}'))],
                usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15))

        def embeddings_create(**kwargs):
            self.embedding_calls.append(kwargs)
            return SimpleNamespace(data=[SimpleNamespace(embedding=[0.0] * 3)],
                                   usage=SimpleNamespace(prompt_tokens=3, total_tokens=3))

        self.chat = SimpleNamespace(completions=SimpleNamespace(create=chat_create))
        self.embeddings = SimpleNamespace(create=embeddings_create)


class FakeAsyncOpenAI(FakeOpenAI):
    def __init__(self, timeout: Any = 90.0):
        super().__init__(timeout)
        sync_chat, sync_emb = self.chat.completions.create, self.embeddings.create

        async def chat_create(**kwargs):
            return sync_chat(**kwargs)

        async def embeddings_create(**kwargs):
            return sync_emb(**kwargs)

        self.chat = SimpleNamespace(completions=SimpleNamespace(create=chat_create))
        self.embeddings = SimpleNamespace(create=embeddings_create)
