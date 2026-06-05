"""
Policy Agent — wraps the rules engine with agent identity.
In Day 2, this will get LLM reasoning for ambiguous cases.
"""

from engine.rules import PolicyEngine, PolicyResult


class PolicyAgent:
    def __init__(self):
        self.engine = PolicyEngine()
        self.name = "PolicyAgent"

    async def check(self, tx_data: dict) -> PolicyResult:
        return await self.engine.evaluate(tx_data)
