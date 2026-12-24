"""
Check exported decision receipts, without PayGuard or its database.

    curl -H "X-API-Key: ..." https://payguard.example/dashboard/receipts/0x... > receipts.json
    python scripts/verify_receipts.py receipts.json [public key]

Without the public key this only shows that the file is consistent in itself.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from payment_gateway.receipts import verify

if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    result = verify(json.loads(Path(sys.argv[1]).read_text()), *sys.argv[2:])
    print(json.dumps(result, indent=2))
    sys.exit(not result["valid"])
