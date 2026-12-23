"""Read-only connectivity check. Print only public DeepSeek model identifiers and HTTP status."""

import re

import httpx

from pr_agent.reviewpilot.deepseek import BASE_URL, Stop, _key


def main():
    try:
        response = httpx.get(BASE_URL + "/models", headers={"Authorization": "Bearer " + _key()},
                             trust_env=False, follow_redirects=False, timeout=12)
        print("DeepSeek HTTP", response.status_code)
        response.raise_for_status()
        for row in response.json()["data"]:
            if re.fullmatch(r"deepseek-[a-z0-9.-]{1,48}", row["id"]):
                print(row["id"])
    except (httpx.HTTPError, Stop, KeyError, TypeError, ValueError) as exc:
        print("Model check failed:", type(exc).__name__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
