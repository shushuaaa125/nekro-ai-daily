"""Same-origin NA plugin UI. Public shells contain no account or report data."""
import base64
import hashlib
import re
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from nekro_agent.services.user.deps import get_current_active_user
from nekro_agent.services.user.role import Role


async def _header_only(request: Request, response: Response) -> None:
    # Run before NA's dependency: do not accept tokens in query strings.
    auth = request.headers.get('authorization', '')
    if 'token' in request.query_params or not re.fullmatch(r'Bearer [^\s,]+', auth):
        raise HTTPException(401, '请先登录 NA 管理面板')
    response.headers['Cache-Control'] = 'private, no-store'


async def require_admin(user=Depends(get_current_active_user)) -> None:
    if user.perm_level < Role.Admin:
        raise HTTPException(403, '仅限 NA 管理员')


def protected_router() -> APIRouter:
    return APIRouter(dependencies=[Depends(_header_only), Depends(require_admin)])


def panel_page(filename: str) -> HTMLResponse:
    here = Path(__file__).parent
    html = (here / filename).read_text(encoding='utf-8')
    helper = (here / 'panel_auth.js').read_text(encoding='utf-8')
    html = html.replace('<script>', '<script>' + helper + '\n', 1)
    script = html.split('<script>', 1)[1].split('</script>', 1)[0]
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode('ascii')
    return HTMLResponse(html, headers={
        'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer',
        'X-Content-Type-Options': 'nosniff', 'X-Frame-Options': 'SAMEORIGIN',
        'Content-Security-Policy': (
            f"default-src 'none'; script-src 'sha256-{digest}'; style-src 'unsafe-inline'; "
            "connect-src 'self'; img-src blob:; frame-ancestors 'self'; base-uri 'none'; form-action 'none'"
        ),
    })
