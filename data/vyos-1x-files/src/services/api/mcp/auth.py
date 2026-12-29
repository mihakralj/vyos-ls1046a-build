import hmac

from fastapi import HTTPException, Request, status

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
    from ..graphql.libs.token_auth import get_user_context
    from ..rest.libs import token_auth as rest_token_auth

    key_id = rest_token_auth.verify_token(token)
    if key_id is not None:
        valid_ids = {k.get('id') for k in (SessionState().keys or [])
                     if isinstance(k, dict)}
        if key_id in valid_ids:
            return key_id
    verify_oidc = getattr(rest_token_auth, 'verify_oidc_token', None)
    if verify_oidc is not None:
        oidc_sub = verify_oidc(token)
        if oidc_sub:
            return oidc_sub
    return get_user_context(request).get('user')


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
        except Exception:  # noqa: BLE001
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
