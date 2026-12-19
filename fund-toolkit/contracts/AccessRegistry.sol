// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// @title AccessRegistry: who may trade on the exchange.
/// @notice Bonds, loans and FX between members are regulated activities in most
/// places, so the exchange, bond tokens and credit market can each require that
/// both sides of a trade are on this list. A compliance officer adds a wallet
/// after KYC (done off-chain, e.g. by a provider such as Persona or Sumsub) and
/// removes it if needed. Nothing personal is stored on-chain: only an address,
/// a tier and the hash of the off-chain record.
contract AccessRegistry {
    address public compliance;
    mapping(address => bool) public allowed;
    mapping(address => uint8) public tier;          // 1 retail, 2 accredited/professional, 3 institution
    mapping(address => bytes32) public recordHash;  // hash of the KYC file kept off-chain

    event Allowed(address indexed who, uint8 tier, bytes32 recordHash);
    event Removed(address indexed who);
    event ComplianceChanged(address indexed to);

    constructor() { compliance = msg.sender; }

    modifier onlyCompliance() { require(msg.sender == compliance, "compliance only"); _; }

    function setCompliance(address to) external onlyCompliance {
        compliance = to;
        emit ComplianceChanged(to);
    }

    function allow(address who, uint8 t, bytes32 record) public onlyCompliance {
        require(t >= 1 && t <= 3, "tier");
        allowed[who] = true;
        tier[who] = t;
        recordHash[who] = record;
        emit Allowed(who, t, record);
    }

    function allowMany(address[] calldata who, uint8 t) external onlyCompliance {
        for (uint256 i = 0; i < who.length; i++) allow(who[i], t, bytes32(0));
    }

    function remove(address who) external onlyCompliance {
        allowed[who] = false;
        emit Removed(who);
    }

    function isAllowed(address who, uint8 minTier) external view returns (bool) {
        return allowed[who] && tier[who] >= minTier;
    }
}
