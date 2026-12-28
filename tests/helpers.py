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
