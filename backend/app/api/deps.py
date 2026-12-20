import hmac
from typing import Optional
from fastapi import Header, HTTPException, status
from app.config import settings


async def require_api_key(
    x_api_key: Optional[str] = Header(None, alias="X-API-Key"),
    authorization: Optional[str] = Header(None, alias="Authorization"),
) -> str:
    """
    Validates caller identity via `X-API-Key` or `Authorization: Bearer <token>`
    using constant-time comparison.
    """
    candidate: Optional[str] = x_api_key
    if not candidate and authorization:
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() == "bearer" and token:
            candidate = token.strip()

    if not candidate or not hmac.compare_digest(candidate, settings.API_KEY):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid API key",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return candidate
