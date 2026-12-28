import pytest

from app.config import Settings
from app.llm.base import LLMChunk, LLMProvider, Message, ProviderError
from app.llm.factory import create_provider
from app.llm.mock import MockProvider, count_tokens


def user(text: str) -> Message:
    return Message("user", text)


def test_mock_satisfies_the_provider_protocol() -> None:
    provider = MockProvider()
    assert isinstance(provider, LLMProvider)
    assert (provider.name, provider.model) == ("mock", "mock-1")


def test_factory_builds_the_mock_from_settings() -> None:
    provider = create_provider(
        Settings(_env_file=None, llm_provider="mock", mock_stream_delay_ms=7)
    )
    assert isinstance(provider, MockProvider)


async def test_generate_is_deterministic_and_reports_usage() -> None:
    provider = MockProvider(stream_delay_ms=0)
    first = await provider.generate([user("What is a token bucket?")], temperature=0)
    second = await provider.generate([user("What is a token bucket?")], temperature=0)
    assert first.text == second.text == "Mock reply: What is a token bucket?"
    assert first.input_tokens == count_tokens("What is a token bucket?") == 5
    assert first.output_tokens == count_tokens(first.text)
    assert first.latency_ms >= 0


async def test_different_prompt_gives_a_different_reply() -> None:
    provider = MockProvider(stream_delay_ms=0)
    a = await provider.generate([user("hello")], temperature=0)
    b = await provider.generate([user("hello!")], temperature=0)
    assert a.text != b.text


async def test_remembers_a_name_from_earlier_turns() -> None:
    """AC7: 'My name is Priya' ... 'What's my name?' -> reply contains Priya."""
    provider = MockProvider(stream_delay_ms=0)
    history = [
        user("My name is Priya"),
        Message("assistant", "Nice to meet you, Priya."),
        user("What's my name?"),
    ]
    result = await provider.generate(history, temperature=0)
    assert "Priya" in result.text


async def test_unknown_name_is_admitted() -> None:
    provider = MockProvider(stream_delay_ms=0)
    result = await provider.generate([user("What is my name?")], temperature=0)
    assert "don't know" in result.text


async def test_name_statement_and_question_in_one_message() -> None:
    provider = MockProvider(stream_delay_ms=0)
    result = await provider.generate([user("My name is Ravi. What's my name?")], temperature=0)
    assert result.text == "Nice to meet you, Ravi. Your name is Ravi."


async def test_stream_chunks_join_to_the_generate_text_and_end_with_usage() -> None:
    provider = MockProvider(stream_delay_ms=0)
    messages = [user("Tell me about BLDC motors please")]
    expected = await provider.generate(messages, temperature=0)

    chunks = [chunk async for chunk in provider.stream(messages, temperature=0)]
    *text_chunks, final = chunks

    assert len(text_chunks) > 1  # really streamed, not one blob
    assert "".join(c.text for c in text_chunks) == expected.text
    assert final == LLMChunk(
        text="", input_tokens=expected.input_tokens, output_tokens=expected.output_tokens
    )


async def test_stream_pauses_between_chunks_and_stops_when_closed() -> None:
    """Cancellation (Stop) must end the stream: no further chunks, no further waiting."""
    pauses: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        pauses.append(seconds)

    provider = MockProvider(stream_delay_ms=30, sleep=fake_sleep)
    stream = provider.stream([user("one two three four five")], temperature=0)

    first = await anext(stream)
    assert first.text  # a real text chunk
    assert pauses == [0.03]

    await stream.aclose()  # what the server does when the client disconnects
    assert pauses == [0.03]  # nothing more was produced


async def test_scripted_failures_raise_provider_error_then_recover() -> None:
    provider = MockProvider(stream_delay_ms=0)
    provider.fail_next(2)
    with pytest.raises(ProviderError):
        await provider.generate([user("hi")], temperature=0)
    with pytest.raises(ProviderError):
        _ = [c async for c in provider.stream([user("hi")], temperature=0)]
    assert (await provider.generate([user("hi")], temperature=0)).text == "Mock reply: hi"
