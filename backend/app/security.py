from cryptography.fernet import Fernet, InvalidToken

from app.config import get_settings


class TokenCipher:
    """Encrypts and decrypts OAuth tokens with a Fernet key from settings."""

    def __init__(self, key: str) -> None:
        if not key:
            raise RuntimeError(
                "TOKEN_ENCRYPTION_KEY is not set. Generate one with: python -c "
                '"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"'
            )
        self._fernet = Fernet(key.encode())

    def encrypt(self, value: str) -> str:
        return self._fernet.encrypt(value.encode()).decode()

    def decrypt(self, value: str) -> str:
        try:
            return self._fernet.decrypt(value.encode()).decode()
        except InvalidToken as exc:
            raise RuntimeError("Stored token could not be decrypted; was the key rotated?") from exc


def get_cipher() -> TokenCipher:
    return TokenCipher(get_settings().token_encryption_key)
