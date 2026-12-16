"""HMAC client secrets, from the auth_secrets table."""

from __future__ import annotations

from common_module.common_container import CommonContainer
from common_module.security.secret_cipher import SecretCipher
from db_repo_module.models.auth_secrets import AuthSecrets
from db_repo_module.repositories.sql_alchemy_repository import SQLAlchemyRepository
from dependency_injector.wiring import Provide, inject

from user_management_module.user_container import UserContainer


@inject
async def find_hmac_secret(
    client_key: str,
    auth_secrets_repository: SQLAlchemyRepository[AuthSecrets] = Provide[
        UserContainer.auth_secrets_repository
    ],
    secret_cipher: SecretCipher = Provide[CommonContainer.secret_cipher],
) -> str | None:
    """The plaintext secret of ``client_key``, or None for an unknown key.

    Raises when the stored secret cannot be revealed (for instance, stored in
    the other encryption mode); callers treat that as a failed signature.
    """
    auth_secret = await auth_secrets_repository.find_one(client_key=client_key)
    if not auth_secret:
        return None
    return await secret_cipher.areveal(auth_secret.client_secret)


__all__ = ['find_hmac_secret']
