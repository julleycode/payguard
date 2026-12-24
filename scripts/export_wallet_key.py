"""
Print the private key of a managed wallet, to recover its funds.

    python scripts/export_wallet_key.py 0x...

Needs WALLET_MASTER_KEY and the database. Whoever sees the key controls the wallet, so move
the funds and retire the wallet afterwards.
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from payment_gateway.monitor import normalize_address
from wallet.keys import get_wallet, load_account


async def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    wallet = await get_wallet(normalize_address(sys.argv[1]))
    if wallet is None:
        sys.exit("No such wallet")
    print("0x" + bytes(load_account(wallet).key).hex())


if __name__ == "__main__":
    asyncio.run(main())
