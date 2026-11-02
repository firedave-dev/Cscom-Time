from __future__ import annotations

import os

import uvicorn

if __name__ == "__main__":
    uvicorn.run(
        "cscom.api.app:app",
        host=os.environ.get("CSCOM_API_HOST", "127.0.0.1"),
        port=int(os.environ.get("CSCOM_API_PORT", "8000")),
        proxy_headers=True,
        forwarded_allow_ips=os.environ.get("CSCOM_TRUSTED_PROXIES", "127.0.0.1"),
    )
