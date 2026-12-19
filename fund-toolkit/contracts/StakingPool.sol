// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// @title StakingPool: stake-weighted validator selection for a fund network.
/// @notice The research's ProofOfStake contract, made to compile: Solidity cannot
/// loop over a mapping, so stakers are kept in an array. Selection uses
/// block.prevrandao, which a block proposer can bias; use a VRF oracle before
/// anything of value depends on who is selected.
contract StakingPool {
    mapping(address => uint256) public stakes;
    address[] public validators;
    mapping(address => uint256) private indexPlusOne;
    uint256 public totalStake;
    uint256 public immutable minimumStake;

    event Staked(address indexed who, uint256 amount);
    event Unstaked(address indexed who, uint256 amount);

    constructor(uint256 _minimumStake) { minimumStake = _minimumStake; }

    function stake() external payable {
        require(msg.value > 0, "zero");
        stakes[msg.sender] += msg.value;
        require(stakes[msg.sender] >= minimumStake, "below minimum");
        totalStake += msg.value;
        if (indexPlusOne[msg.sender] == 0) {
            validators.push(msg.sender);
            indexPlusOne[msg.sender] = validators.length;
        }
        emit Staked(msg.sender, msg.value);
    }

    function unstake(uint256 amount) external {
        uint256 s = stakes[msg.sender];
        require(amount > 0 && amount <= s, "bad amount");
        require(s - amount == 0 || s - amount >= minimumStake, "leave at least minimum or exit fully");
        stakes[msg.sender] = s - amount;
        totalStake -= amount;
        if (stakes[msg.sender] == 0) _remove(msg.sender);
        (bool ok, ) = msg.sender.call{value: amount}("");
        require(ok, "send failed");
        emit Unstaked(msg.sender, amount);
    }

    function selectValidator() external view returns (address) {
        require(totalStake > 0, "no stake");
        uint256 r = uint256(keccak256(abi.encodePacked(block.prevrandao, block.number))) % totalStake;
        uint256 sum;
        for (uint256 i = 0; i < validators.length; i++) {
            sum += stakes[validators[i]];
            if (sum > r) return validators[i];
        }
        return validators[validators.length - 1];
    }

    function validatorCount() external view returns (uint256) { return validators.length; }

    function _remove(address who) internal {
        uint256 i = indexPlusOne[who] - 1;
        address last = validators[validators.length - 1];
        validators[i] = last;
        indexPlusOne[last] = i + 1;
        validators.pop();
        indexPlusOne[who] = 0;
    }
}
