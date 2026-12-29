import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken, MultiFernet


class SealError(ValueError):
    pass


def box(keys: list[str]) -> MultiFernet:
    usable = [key for key in keys if key]
    if not usable:
        raise SealError("no connection key is configured, so a provider key cannot be stored")
    return MultiFernet(
        [
            Fernet(base64.urlsafe_b64encode(hashlib.sha256(f"tracer:connections:{key}".encode()).digest()))
            for key in usable
        ]
    )


def seal(value: str, keys: list[str]) -> str:
    return box(keys).encrypt(value.encode()).decode()


def unseal(value: str, keys: list[str]) -> str:
    try:
        return box(keys).decrypt(value.encode()).decode()
    except InvalidToken as error:
        raise SealError("the stored provider key cannot be read, enter it again") from error
