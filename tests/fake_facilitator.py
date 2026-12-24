"""Local x402 facilitator for tests.

Recovers the real EIP-712 signature and enforces amount, recipient, validity
window, nonce replay and balance, so only the chain itself is faked.
"""

import os
import time

from eth_account import Account
from eth_account.messages import encode_typed_data
from fastapi import FastAPI

NETWORK = os.getenv("NETWORK", "eip155:84532")

TYPES = {
    "TransferWithAuthorization": [
        {"name": "from", "type": "address"},
        {"name": "to", "type": "address"},
        {"name": "value", "type": "uint256"},
        {"name": "validAfter", "type": "uint256"},
        {"name": "validBefore", "type": "uint256"},
        {"name": "nonce", "type": "bytes32"},
    ]
}


def create_fake_facilitator() -> FastAPI:
    app = FastAPI()
    st = app.state
    st.used_nonces = set()
    st.settled = []
    st.broke = set()  # lower-cased wallets with no USDC
    st.fail_settle = False

    def check(body: dict) -> dict:
        req = body["paymentRequirements"]
        inner = body["paymentPayload"]["payload"]
        auth = inner["authorization"]
        payer = auth["from"]

        def bad(reason):
            return {"isValid": False, "invalidReason": reason, "payer": payer}

        message = {
            "from": auth["from"],
            "to": auth["to"],
            "value": int(auth["value"]),
            "validAfter": int(auth["validAfter"]),
            "validBefore": int(auth["validBefore"]),
            "nonce": bytes.fromhex(auth["nonce"].removeprefix("0x")),
        }
        domain = {
            "name": req["extra"]["name"],
            "version": req["extra"]["version"],
            "chainId": int(req["network"].split(":")[1]),
            "verifyingContract": req["asset"],
        }
        try:
            signable = encode_typed_data(domain, TYPES, message)
            signer = Account.recover_message(signable, signature=inner["signature"])
        except Exception:
            return bad("invalid_exact_evm_payload_signature")
        if signer.lower() != payer.lower():
            return bad("invalid_exact_evm_payload_signature")
        if auth["to"].lower() != req["payTo"].lower():
            return bad("invalid_exact_evm_payload_recipient_mismatch")
        if int(auth["value"]) != int(req["amount"]):
            return bad("invalid_exact_evm_payload_authorization_value")
        if int(auth["validBefore"]) < time.time():
            return bad("invalid_exact_evm_payload_authorization_valid_before")
        if auth["nonce"] in st.used_nonces:
            return bad("nonce_already_used")
        if payer.lower() in st.broke:
            return bad("invalid_exact_evm_insufficient_balance")
        return {"isValid": True, "payer": payer}

    @app.get("/supported")
    async def supported():
        return {
            "kinds": [{"x402Version": 2, "scheme": "exact", "network": NETWORK}],
            "extensions": [],
            "signers": {},
        }

    @app.post("/verify")
    async def verify(body: dict):
        return check(body)

    @app.post("/settle")
    async def settle(body: dict):
        res = check(body)
        if st.fail_settle or not res["isValid"]:
            return {
                "success": False,
                "errorReason": res.get("invalidReason", "transaction_failed"),
                "transaction": "",
                "network": NETWORK,
                "payer": res["payer"],
            }
        auth = body["paymentPayload"]["payload"]["authorization"]
        st.used_nonces.add(auth["nonce"])
        tx = "0x" + f"{len(st.settled) + 1:064x}"
        st.settled.append({"tx": tx, "payer": auth["from"], "value": int(auth["value"])})
        return {"success": True, "transaction": tx, "network": NETWORK, "payer": auth["from"]}

    @app.get("/_state")
    async def state():
        return {"settled": st.settled, "nonces": len(st.used_nonces)}

    return app


app = create_fake_facilitator()
