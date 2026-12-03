from fastapi import APIRouter

from app.db import SessionDep
from app.deps import CurrentUser
from app.services.preferences import PreferencesData, load_preferences, save_preferences

router = APIRouter(prefix="/preferences", tags=["preferences"])


@router.get("")
async def get_preferences(user: CurrentUser) -> PreferencesData:
    return load_preferences(user)


@router.put("")
async def put_preferences(
    body: PreferencesData, user: CurrentUser, session: SessionDep
) -> PreferencesData:
    await save_preferences(session, user, body)
    await session.commit()
    return body
