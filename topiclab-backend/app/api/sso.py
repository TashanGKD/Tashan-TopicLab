"""First-party SSO with per-client callbacks, mandatory PKCE and revocable sessions."""
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Response, Query
from pydantic import BaseModel, Field, ConfigDict, field_validator
from fastapi.routing import APIRoute
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from app.api import auth
from app.services import account_center, account_phone
from app.api.auth import get_current_user
from app.api.admin import require_admin_panel
from app.services import sso_service as service, sso_email


def no_store(response: Response):
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Referrer-Policy'] = 'no-referrer'


class SsoRoute(APIRoute):
    def get_route_handler(self):
        original = super().get_route_handler()
        async def handle(request):
            headers = {'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'}
            try:
                response = await original(request)
                response.headers.update(headers)
                return response
            except RequestValidationError as exc:
                # Pydantic's default error response echoes rejected input, including secrets.
                detail = [{k: item[k] for k in ('loc', 'msg', 'type')} for item in exc.errors()]
                return JSONResponse(status_code=422, content={'detail': detail}, headers=headers)
            except HTTPException as exc:
                exc.headers = {**(exc.headers or {}), **headers}
                raise
        return handle


router = APIRouter(route_class=SsoRoute, dependencies=[Depends(no_store)])
admin_router = APIRouter(prefix='/admin/sso', route_class=SsoRoute, dependencies=[Depends(no_store), Depends(require_admin_panel)])


class AuthorizeRequest(BaseModel):
    client_id: str = Field(min_length=1, max_length=64)
    redirect_uri: str = Field(min_length=1, max_length=2048)
    state: str = Field(min_length=32, max_length=256)
    code_challenge: str = Field(pattern=r'^[A-Za-z0-9_-]{43}$')
    code_challenge_method: Literal['S256']


class EmailRequest(AuthorizeRequest):
    model_config = ConfigDict(extra='forbid')
    email: str = Field(min_length=3, max_length=180)
    profile_version: int = Field(ge=1, le=9007199254740990, strict=True)


class ClientCredentials(BaseModel):
    client_id: str = Field(min_length=1, max_length=64)
    client_secret: str = Field(min_length=32, max_length=512)


class ExchangeRequest(ClientCredentials):
    code: str = Field(min_length=1, max_length=256)
    redirect_uri: str = Field(min_length=1, max_length=2048)
    code_verifier: str = Field(pattern=r'^[A-Za-z0-9._~-]{43,128}$')


class SessionRequest(ClientCredentials):
    session_token: str = Field(min_length=32, max_length=256)


class SharedFields(BaseModel):
    model_config = ConfigDict(extra='forbid')
    real_name: str | None = Field(default=None,min_length=1,max_length=80)
    organization: str | None = Field(default=None,min_length=1,max_length=160)
    identities: list[str] | None = Field(default=None,min_length=1,max_length=10)
    city: str | None = Field(default=None,min_length=1,max_length=80)
    bio: str | None = Field(default=None,max_length=200)
    department: str | None = Field(default=None,max_length=300)
    major_code: str | None = Field(default=None,max_length=80)
    major: str | None = Field(default=None,max_length=300)
    research_interest: str | None = Field(default=None,max_length=2000)
    research_direction: str | None = Field(default=None,max_length=2000)
    job_position: str | None = Field(default=None,max_length=300)
    identity_description: str | None = Field(default=None,max_length=2000)
    personal_introduction: str | None = Field(default=None,max_length=5000)

    education_stage: str | None = Field(default=None,max_length=500)
    major_research_direction: str | None = Field(default=None,max_length=2000)
    postdoc_station: str | None = Field(default=None,max_length=2000)
    discipline_field: str | None = Field(default=None,max_length=2000)
    supervisor: str | None = Field(default=None,max_length=2000)
    professional_title_level: str | None = Field(default=None,max_length=2000)
    specific_title: str | None = Field(default=None,max_length=2000)

    @field_validator('identities')
    @classmethod
    def valid_identities(cls,value):
        if value is not None and (len(value)!=len(set(value)) or any(not 1<=len(v.strip())<=80 for v in value)):
            raise ValueError('身份标签必须非空、不重复且不超过80字')
        return value


class ProfileChanges(SharedFields):
    display_name: str | None = Field(default=None,max_length=80)
    email: str | None = Field(default=None,min_length=3,max_length=180,pattern=r'^[^\s@]+@[^\s@]+\.[^\s@]+$')


class SharedProfileChanges(SharedFields):
    # Allow clearing these optional fields in the account center. An individual
    # website may still require them before its own registration can proceed.
    city: str | None = Field(default=None, max_length=80)
    identities: list[str] | None = Field(default=None, max_length=10)


class SharedProfileEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1, le=9007199254740990, strict=True)
    changes: SharedProfileChanges


class ProfileUpdateRequest(SessionRequest):
    expected_version: int = Field(ge=1,le=9007199254740990,strict=True)
    idempotency_key: str = Field(min_length=1,max_length=128,pattern=r'^[A-Za-z0-9_.:-]+$')
    changes: ProfileChanges
    context_hash: str = Field(default='',max_length=64,pattern=r'^(?:[a-f0-9]{64})?$')


class CreateClient(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    origin: str = Field(min_length=1, max_length=2048)


class Enabled(BaseModel):
    enabled: bool


@router.post('/sso/authorize')
async def authorize(req: AuthorizeRequest, user=Depends(get_current_user)):
    if user.get('auth_type') != 'jwt':
        raise HTTPException(403, '请使用用户账号登录')
    return await run_in_threadpool(service.authorize, int(user['sub']), req.client_id, req.redirect_uri,
                                   req.code_challenge, session_version=user.get('phone_version', 0))


@router.post('/sso/email')
async def save_contact_email(req: EmailRequest, background: BackgroundTasks, user=Depends(get_current_user)):
    if user.get('auth_type') != 'jwt':
        raise HTTPException(403, '请使用用户账号登录')
    uid = int(user['sub'])
    address = await run_in_threadpool(sso_email.save_contact, uid, req)
    background.add_task(sso_email.welcome, uid, address)
    return {'ok': True}


@router.post('/sso/token')
async def exchange(req: ExchangeRequest):
    return await run_in_threadpool(service.exchange, req.client_id, req.client_secret, req.code, req.redirect_uri, req.code_verifier)


@router.post('/sso/session/check')
async def check(req: SessionRequest):
    return await run_in_threadpool(service.validate_session, req.client_id, req.client_secret, req.session_token)


@router.post('/sso/session/revoke')
async def revoke(req: SessionRequest):
    return await run_in_threadpool(service.revoke_session, req.client_id, req.client_secret, req.session_token)


@router.post('/sso/profile/update')
async def update_profile(req: ProfileUpdateRequest):
    changes=req.changes.model_dump(exclude_unset=True)
    if any(value is None for value in changes.values()):
        raise HTTPException(422,'请提交具体字段值')
    return await run_in_threadpool(service.update_profile,req.client_id,req.client_secret,req.session_token,
                                  req.expected_version,req.idempotency_key,changes,req.context_hash)


@admin_router.get('/clients')
async def clients():
    return {'clients': await run_in_threadpool(service.list_clients)}


@admin_router.post('/clients', status_code=201)
async def create(req: CreateClient):
    return await run_in_threadpool(service.create_client, req.name, req.origin)


@admin_router.patch('/clients/{client_id}')
async def update(client_id: str, req: Enabled):
    return await run_in_threadpool(service.update_client, client_id, req.enabled)


@admin_router.post('/clients/{client_id}/rotate')
async def rotate(client_id: str):
    return await run_in_threadpool(service.rotate_client, client_id)


@admin_router.post('/users/{user_id}/revoke')
async def revoke_user(user_id: int):
    return await run_in_threadpool(service.user_policy, user_id)


@admin_router.patch('/users/{user_id}')
async def update_user(user_id: int, req: Enabled):
    return await run_in_threadpool(service.user_policy, user_id, req.enabled)


@admin_router.get('/users')
async def users(q: str = Query(min_length=1, max_length=100)):
    return {'users': await run_in_threadpool(service.search_users, q)}


# Self-service endpoints are inside the no-store, body-redacted SSO namespace.
class AccountEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1, le=9007199254740990, strict=True)
    field: Literal["username", "email"]
    value: str = Field(min_length=1, max_length=180)


class PasswordChangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    current_password: str = Field(min_length=1, max_length=256, repr=False)
    new_password: str = Field(min_length=8, max_length=72, repr=False)
    expected_version: int = Field(ge=1, le=9007199254740990, strict=True)


class PhoneCodeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    phone: str = Field(pattern=r"^1[3-9][0-9]{9}$")
    password: str = Field(min_length=1, max_length=256)
    captcha_verify_param: str | None = Field(default=None, max_length=32768)


class PhoneChangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    phone: str = Field(pattern=r"^1[3-9][0-9]{9}$")
    code: str = Field(pattern=r"^[0-9]{6}$")
    expected_version: int = Field(ge=1, le=9007199254740990, strict=True)


class ConnectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_id: str = Field(min_length=1, max_length=64)
    linked: bool = Field(strict=True)


def account_claims(credentials=Depends(auth.security)) -> dict:
    # Only local person sessions. Never forward account credentials to an external verifier.
    claims = credentials and auth.verify_jwt_token(credentials.credentials)
    if not claims:
        raise HTTPException(401, "请登录他山账号")
    user = auth.verified_session(claims)
    if not user or user.get("auth_type") != "jwt":
        raise HTTPException(401, "登录已过期，请重新登录")
    return user


def account_user(user=Depends(account_claims)) -> int:
    return int(user["sub"])


@router.post("/sso/account/password")
def change_password(req: PasswordChangeRequest, user=Depends(account_claims)):
    account_center.change_password(int(user["sub"]), user.get("phone_version", 0),
                                   req.current_password, req.new_password, req.expected_version)
    return {"ok": True}


@router.get("/sso/account")
def get_account(uid: int = Depends(account_user)):
    return {**account_center.profile(uid), "connections": service.list_connections(uid)}


@router.post("/sso/account/profile")
def edit_account(req: AccountEdit, uid: int = Depends(account_user)):
    return account_center.edit(uid, req.expected_version, req.field, req.value)


@router.post("/sso/account/shared-profile")
def edit_shared_profile(req: SharedProfileEdit, uid: int = Depends(account_user)):
    profile = account_center.edit_shared(uid, req.expected_version, req.changes.model_dump(exclude_unset=True))
    return {**profile, "connections": service.list_connections(uid)}


@router.post("/sso/account/phone/code")
async def send_phone_code(req: PhoneCodeRequest, uid: int = Depends(account_user)):
    return await account_phone.send_code(uid, req.phone, req.password, req.captcha_verify_param)


@router.post("/sso/account/phone")
def change_phone(req: PhoneChangeRequest, uid: int = Depends(account_user)):
    account_phone.change_phone(uid, req.phone, req.code, req.expected_version)
    return {"ok": True}


@router.post("/sso/account/connection")
def set_connection(req: ConnectionRequest, uid: int = Depends(account_user)):
    return service.set_connection(uid, req.client_id, req.linked)
