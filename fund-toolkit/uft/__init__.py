"""Universal Fund Toolkit (UFT).

Open tooling for anyone to set up and run a fund across crypto and stock
markets, built on the HADES code base and the Orion / logistic-map /
rotational-kinematics research of J. B. Samuel.
"""
from .fund import Fund, Investor, Position
from .guardrails import Policy

__all__ = ["Fund", "Investor", "Position", "Policy"]
__version__ = "0.1.0"
