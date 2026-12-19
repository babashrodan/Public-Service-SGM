// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// @title GaiosOracle: the GAIOS base rate and reference prices, on-chain.
/// @notice Implements the "Gaios Algorithmic Proof" from the research: bond rates
/// across many markets are aggregated off-chain into one base rate, adjusted on a
/// rolling basis, and published here with a Merkle root of the inputs so anyone can
/// check which yields went into it. The lending pool prices credit off this rate and
/// the fund uses it as its hurdle. Reference prices are published the same way.
contract GaiosOracle {
    address public reporter;
    uint256 public baseRateBps;      // GAIOS base rate, basis points per year
    uint256 public marketsCount;     // how many markets went into it
    bytes32 public inputsRoot;       // Merkle root of the yields used
    uint256 public updatedAt;
    mapping(bytes32 => uint256) public price;     // 1e18 OSD per unit
    mapping(bytes32 => uint256) public priceAt;

    event IndexPosted(uint256 baseRateBps, uint256 marketsCount, bytes32 inputsRoot);
    event PricePosted(bytes32 indexed symbol, uint256 price);

    constructor() { reporter = msg.sender; }

    modifier onlyReporter() { require(msg.sender == reporter, "reporter only"); _; }

    function setReporter(address r) external onlyReporter { reporter = r; }

    function postIndex(uint256 rateBps, uint256 markets, bytes32 root) external onlyReporter {
        baseRateBps = rateBps;
        marketsCount = markets;
        inputsRoot = root;
        updatedAt = block.timestamp;
        emit IndexPosted(rateBps, markets, root);
    }

    function postPrices(bytes32[] calldata symbols, uint256[] calldata prices) external onlyReporter {
        require(symbols.length == prices.length, "length");
        for (uint256 i = 0; i < symbols.length; i++) {
            price[symbols[i]] = prices[i];
            priceAt[symbols[i]] = block.timestamp;
            emit PricePosted(symbols[i], prices[i]);
        }
    }
}
