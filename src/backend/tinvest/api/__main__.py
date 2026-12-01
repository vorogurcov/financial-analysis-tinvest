"""Run the local experiments API: ``python -m tinvest.api``."""

from __future__ import annotations

import os

os.environ.setdefault("MPLBACKEND", "Agg")


def main() -> None:
    import uvicorn
    from dotenv import load_dotenv

    from tinvest.common.paths import project_root

    env_path = project_root() / ".env"
    if env_path.is_file():
        load_dotenv(env_path)

    host = os.getenv("TINVEST_API_HOST", "127.0.0.1")
    port = int(os.getenv("TINVEST_API_PORT", "8000"))

    uvicorn.run(
        "tinvest.api.app:app",
        host=host,
        port=port,
        reload=False,
    )


if __name__ == "__main__":
    main()
