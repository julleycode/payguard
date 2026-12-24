"""Helpers for reading X402 payment payloads."""

from eth_utils import is_address, to_checksum_address


def normalize_address(address: str) -> str:
    """One spelling per wallet, so changing letter case cannot reset limits."""
    return to_checksum_address(address) if is_address(address) else address


def extract_payer_from_payload(payment_payload) -> str:
    """Extract payer address from x402 PaymentPayload."""
    try:
        inner = payment_payload.payload
        auth = inner.get("authorization") or inner.get("permit2Authorization") or {}
        addr = auth.get("from_address") or auth.get("from") or auth.get("fromAddress")
        if addr:
            return addr
    except (AttributeError, TypeError):
        pass
    return "unknown"
