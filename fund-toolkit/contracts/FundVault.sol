// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// @title FundVault: on-chain fund units with a members allowlist and NAV attestations.
/// @notice Grown from the research's DecentralizedCustody contract. Units are an
/// ERC-20 that only allowlisted members can hold (the "authorized" mapping), so a
/// fund can stay members-only as the SGM Equity charter requires. The manager
/// issues units after a subscription settles and burns them on redemption.
/// Each NAV statement is anchored with attestNav(navPerUnit, merkleRoot): an LP can
/// check the root in their statement against the chain (Proof of Fund).
contract FundVault {
    string public name;
    string public symbol;
    uint8 public constant decimals = 18;
    uint8 public constant NAV_DECIMALS = 6;

    address public manager;
    address public pendingManager;
    bool public paused;

    uint256 public totalSupply;
    mapping(address => uint256) public balanceOf;
    mapping(address => mapping(address => uint256)) public allowance;
    mapping(address => bool) public member;

    struct Attestation { uint64 timestamp; uint192 navPerUnit; bytes32 merkleRoot; }
    Attestation[] public attestations;

    event Transfer(address indexed from, address indexed to, uint256 value);
    event Approval(address indexed owner, address indexed spender, uint256 value);
    event MemberSet(address indexed account, bool allowed);
    event Issued(address indexed to, uint256 units, bytes32 indexed ref);
    event Redeemed(address indexed from, uint256 units, bytes32 indexed ref);
    event RedemptionRequested(address indexed holder, uint256 units);
    event NavAttested(uint256 indexed index, uint256 navPerUnit, bytes32 merkleRoot);
    event Paused(bool paused);
    event ManagerTransferStarted(address indexed to);
    event ManagerChanged(address indexed to);

    error NotManager();
    error NotMember(address account);
    error IsPaused();
    error Insufficient();

    modifier onlyManager() { if (msg.sender != manager) revert NotManager(); _; }
    modifier live() { if (paused) revert IsPaused(); _; }

    constructor(string memory _name, string memory _symbol) {
        name = _name;
        symbol = _symbol;
        manager = msg.sender;
        member[msg.sender] = true;
        emit MemberSet(msg.sender, true);
    }

    // ---------------------------------------------------------------- admin
    function setMember(address account, bool allowed) external onlyManager {
        member[account] = allowed;
        emit MemberSet(account, allowed);
    }

    function setPaused(bool p) external onlyManager { paused = p; emit Paused(p); }

    function transferManager(address to) external onlyManager { pendingManager = to; emit ManagerTransferStarted(to); }

    function acceptManager() external {
        if (msg.sender != pendingManager) revert NotManager();
        manager = pendingManager;
        pendingManager = address(0);
        member[manager] = true;
        emit ManagerChanged(manager);
    }

    // -------------------------------------------------------- fund actions
    function issue(address to, uint256 units, bytes32 ref) external onlyManager live {
        if (!member[to]) revert NotMember(to);
        totalSupply += units;
        balanceOf[to] += units;
        emit Transfer(address(0), to, units);
        emit Issued(to, units, ref);
    }

    function redeem(address from, uint256 units, bytes32 ref) external onlyManager {
        if (balanceOf[from] < units) revert Insufficient();
        balanceOf[from] -= units;
        totalSupply -= units;
        emit Transfer(from, address(0), units);
        emit Redeemed(from, units, ref);
    }

    function requestRedemption(uint256 units) external {
        if (balanceOf[msg.sender] < units) revert Insufficient();
        emit RedemptionRequested(msg.sender, units);
    }

    function attestNav(uint192 navPerUnit, bytes32 merkleRoot) external onlyManager {
        attestations.push(Attestation(uint64(block.timestamp), navPerUnit, merkleRoot));
        emit NavAttested(attestations.length - 1, navPerUnit, merkleRoot);
    }

    function attestationCount() external view returns (uint256) { return attestations.length; }

    /// @notice Check a statement line (leaf) against an anchored root.
    /// Leaves and pairs are hashed with sha256 to match uft.fund.merkle_root.
    function verify(uint256 index, bytes32 leafHash, bytes32[] calldata proof, uint256 path) external view returns (bool) {
        bytes32 h = leafHash;
        for (uint256 i = 0; i < proof.length; i++) {
            h = (path >> i) & 1 == 1 ? sha256(abi.encodePacked(proof[i], h)) : sha256(abi.encodePacked(h, proof[i]));
        }
        return h == attestations[index].merkleRoot;
    }

    // --------------------------------------------------------------- ERC-20
    function transfer(address to, uint256 value) external live returns (bool) {
        _move(msg.sender, to, value);
        return true;
    }

    function approve(address spender, uint256 value) external returns (bool) {
        allowance[msg.sender][spender] = value;
        emit Approval(msg.sender, spender, value);
        return true;
    }

    function transferFrom(address from, address to, uint256 value) external live returns (bool) {
        uint256 a = allowance[from][msg.sender];
        if (a < value) revert Insufficient();
        if (a != type(uint256).max) allowance[from][msg.sender] = a - value;
        _move(from, to, value);
        return true;
    }

    function _move(address from, address to, uint256 value) internal {
        if (!member[from]) revert NotMember(from);
        if (!member[to]) revert NotMember(to);
        if (balanceOf[from] < value) revert Insufficient();
        balanceOf[from] -= value;
        balanceOf[to] += value;
        emit Transfer(from, to, value);
    }
}
