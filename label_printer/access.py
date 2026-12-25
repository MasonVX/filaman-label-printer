"""Resolve native FilaMan principals and explicit, owner-scoped spool templates."""
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import store


class Grant(BaseModel):
    model_config = ConfigDict(extra="forbid")
    identity: str = Field(pattern=r"^(device|user|api_key):[1-9][0-9]{0,18}$")
    template_ids: list[str] = Field(min_length=1, max_length=256)
    default_template_id: str

    @model_validator(mode="after")
    def valid_default(self):
        if self.default_template_id not in self.template_ids or len(set(self.template_ids)) != len(self.template_ids):
            raise ValueError("Select distinct templates and an allowed default")
        return self


def identity(principal):
    fields = {"device": ("device", principal.device_id),
              "api_key": ("api_key", principal.api_key_id),
              "session": ("user", principal.user_id)}
    kind, key = fields.get(principal.auth_type, (None, None))
    if not key:
        raise HTTPException(403, "Unsupported client")
    return f"{kind}:{key}"


def admin_id(principal):
    if not principal.user_id:
        raise HTTPException(403, "A user account is required to manage grants")
    return principal.user_id


async def identities(db, only=None):
    from sqlalchemy import select
    from app.models.device import Device
    from app.models.user import User, UserApiKey
    result = {}
    active = (User.is_active, User.deleted_at.is_(None))
    queries = {
        "device": select(Device.id, Device.name, Device.created_at).where(
            Device.is_active, Device.deleted_at.is_(None)),
        "user": select(User.id, User.display_name, User.created_at).where(*active),
        "api_key": select(UserApiKey.id, UserApiKey.name, UserApiKey.created_at).join(
            User, User.id == UserApiKey.user_id).where(*active),
    }
    for kind, query in queries.items():
        if only:
            if not only.startswith(kind + ":"):
                continue
            query = query.where(query.selected_columns[0] == int(only.split(":")[1]))
        for key, name, created in await db.execute(query):
            result[f"{kind}:{key}"] = (name or f"#{key}", created.isoformat())
    return result


async def templates(db, owner):
    from sqlalchemy import select
    from app.models.label_preset import LabelPreset
    rows = await db.execute(select(LabelPreset.id, LabelPreset.name, LabelPreset.created_at).where(
        LabelPreset.user_id == owner, LabelPreset.preset_type == "spool"))
    return {"default": ("Default", "default"),
            **{f"preset:{key}": (name, created.isoformat()) for key, name, created in rows}}


def options(entries):
    return [{"id": key, "name": value[0]} for key, value in entries.items()]


async def overview(state, db, principal):
    owner = admin_id(principal)
    return dict(identities=options(await identities(db)), templates=options(await templates(db, owner)),
                grants=[dict(identity=key, template_ids=list(g["allowed"]),
                             default_template_id=g["default"], editable=g["owner"] == owner)
                        for key, g in store.grants(state).items()])


async def save(state, db, principal, grant):
    owner = admin_id(principal)
    subjects = await identities(db)
    available = await templates(db, owner)
    if grant.identity not in subjects or not set(grant.template_ids) <= available.keys():
        raise HTTPException(422, "Unknown client or template")
    owner_row = subjects.get(f"user:{owner}")
    if not owner_row:
        raise HTTPException(403)
    store.update(state, grant.identity, dict(owner=owner, owner_created=owner_row[1],
        created=subjects[grant.identity][1], default=grant.default_template_id,
        allowed={key: available[key][1] for key in grant.template_ids}))


async def authorize(state, db, principal):
    key = identity(principal)
    grant = store.grant(state, key)
    if not grant:
        raise HTTPException(403, "Print access required")
    from app.api.deps import resolve_user_permissions
    from app.models.user import User
    subjects = await identities(db, key)
    owner = await db.get(User, grant["owner"])
    if (key not in subjects or subjects[key][1] != grant["created"] or not owner
            or not owner.is_active or owner.deleted_at or owner.created_at.isoformat() != grant["owner_created"]
            or not (owner.is_superadmin or {"admin:plugins_manage", "spools:read"}
                    <= await resolve_user_permissions(db, owner.id))):
        raise HTTPException(403, "Grant no longer valid")
    return key, grant


async def allowed(db, grant):
    return {key: value for key, value in (await templates(db, grant["owner"])).items()
            if grant["allowed"].get(key) == value[1]}
