import hmac

from fastapi import Request, HTTPException, status
from ..session import SessionState


def check_auth(key_list, key):
    # Constant-time comparison; iterate over all keys without early exit.
    key = key.encode('utf-8', 'surrogatepass')
    key_id = None
    for api_key in key_list or []:
        candidate = api_key.get('key')
        if candidate and hmac.compare_digest(candidate.encode('utf-8'), key):
            key_id = api_key.get('id')
    return key_id


def _bearer_identity(request, token):
    from ..rest.libs.token_auth import verify_token
    from ..graphql.libs.token_auth import get_user_context

    return verify_token(token) or get_user_context(request).get('user')


async def mcp_auth(request: Request):
    """
    Authenticate an MCP request from its 'Authorization: Bearer' token or its
    'apikey' header. Query parameters are not accepted: they end up in logs.
    Returns the session identity, or raises 401.
    """
    scheme, _, token = (request.headers.get('Authorization') or '').partition(' ')
    token = token.strip()
    if scheme.lower() == 'bearer' and token:
        try:
            identity = _bearer_identity(request, token)
        except Exception:
            identity = None
    else:
        api_key = request.headers.get('apikey')
        identity = check_auth(SessionState().keys, api_key) if api_key else None

    if not identity:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail='Invalid or missing authentication credentials'
        )
    return identity
