import httpx

from tests.conftest import TEST_PASSWORDS


async def login(api: httpx.AsyncClient, username: str) -> str:
    response = await api.post(
        "/auth/token",
        json={"username": username, "password": TEST_PASSWORDS[f"seed_password_{username}"]},
    )
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def post_chat(
    api: httpx.AsyncClient,
    token: str,
    prompt: str = "What is a token bucket? One sentence.",
    temperature: float = 0.0,
) -> httpx.Response:
    return await api.post(
        "/chat", json={"prompt": prompt, "temperature": temperature}, headers=bearer(token)
    )


async def create_conversation(api: httpx.AsyncClient, token: str, title: str | None = None) -> dict:  # type: ignore[type-arg]
    response = await api.post("/conversations", json={"title": title}, headers=bearer(token))
    assert response.status_code == 201, response.text
    return response.json()


async def send_message(
    api: httpx.AsyncClient,
    token: str,
    conversation_id: str,
    content: str,
    *,
    temperature: float = 0.7,
    stream: bool = False,
) -> httpx.Response:
    return await api.post(
        f"/conversations/{conversation_id}/messages",
        json={"content": content, "temperature": temperature, "stream": stream},
        headers=bearer(token),
    )


def parse_sse(raw: str) -> list[tuple[str, dict]]:  # type: ignore[type-arg]
    """Parse a text/event-stream body into [(event, json_data)], ignoring `: ping` comments."""
    import json

    events = []
    for block in raw.replace("\r\n", "\n").split("\n\n"):
        name, data = None, None
        for line in block.split("\n"):
            if line.startswith("event:"):
                name = line.removeprefix("event:").strip()
            elif line.startswith("data:"):
                data = line.removeprefix("data:").strip()
        if name and data is not None:
            events.append((name, json.loads(data)))
    return events


async def post_extract(
    api: httpx.AsyncClient,
    token: str,
    text: str,
    method: str = "json_schema",
    idempotency_key: str | None = None,
) -> httpx.Response:
    headers = bearer(token)
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    return await api.post("/extract", json={"text": text, "method": method}, headers=headers)
