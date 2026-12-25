"""Agent wallets whose private keys only PayGuard can use."""

import hashlib
import os
import secrets

from cryptography.fernet import Fernet
from dotenv import load_dotenv
from eth_account import Account
from sqlalchemy import select

from db.database import async_session
from db.models import AgentProfile, AgentWallet

load_dotenv()

TOKEN_PREFIX = "pgw_"


def master_key() -> Fernet | None:
    """None when managed wallets are switched off. Raises ValueError for an invalid key."""
    key = os.getenv("WALLET_MASTER_KEY")
    return Fernet(key.encode()) if key else None


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token() -> tuple[str, str]:
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    return token, _digest(token)


async def create_wallet(
    name: str, daily_cap: float, max_per_tx: float, recipients: list[str], contracts: dict,
    approve_above: float | None = None,
) -> tuple[str, str]:
    """Returns the address and the agent's token. The token cannot be shown again."""
    account = Account.create()
    token, digest = new_token()
    async with async_session() as session:
        session.add(
            AgentProfile(
                address=account.address, name=name, daily_cap=daily_cap, max_per_tx=max_per_tx
            )
        )
        session.add(
            AgentWallet(
                address=account.address,
                encrypted_key=master_key().encrypt(bytes(account.key)).decode(),
                token_hash=digest,
                recipients=recipients,
                contracts=contracts,
                approve_above=approve_above,
                next_nonce=0,
            )
        )
        await session.commit()
    return account.address, token


def load_account(wallet: AgentWallet):
    account = Account.from_key(master_key().decrypt(wallet.encrypted_key.encode()))
    if account.address != wallet.address:
        raise RuntimeError(f"Stored key does not belong to {wallet.address}")
    return account


async def wallet_by_token(token: str) -> AgentWallet | None:
    async with async_session() as session:
        result = await session.execute(
            select(AgentWallet).where(AgentWallet.token_hash == _digest(token))
        )
        return result.scalar_one_or_none()


async def get_wallet(address: str) -> AgentWallet | None:
    async with async_session() as session:
        return await session.get(AgentWallet, address)
