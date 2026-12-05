"""Signed, short-lived links that connect a Slack user to their Google account."""

from dataclasses import dataclass

from itsdangerous import BadSignature, URLSafeTimedSerializer

from app.config import Settings

MAX_AGE_SECONDS = 30 * 60


@dataclass
class SlackIdentity:
    team_id: str
    slack_user_id: str


def _serializer(settings: Settings) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(settings.session_secret, salt="slack-link")


def link_url(settings: Settings, who: SlackIdentity) -> str:
    token = _serializer(settings).dumps([who.team_id, who.slack_user_id])
    return f"{settings.public_url.rstrip('/')}/api/slack/link?t={token}"


def read_link_token(settings: Settings, token: str) -> SlackIdentity | None:
    try:
        team_id, slack_user_id = _serializer(settings).loads(token, max_age=MAX_AGE_SECONDS)
    except (BadSignature, ValueError, TypeError):
        return None
    return SlackIdentity(str(team_id), str(slack_user_id))
