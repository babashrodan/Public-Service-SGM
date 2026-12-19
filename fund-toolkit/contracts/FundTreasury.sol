// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// @title FundTreasury: a quorum-approved treasury for the fund's on-chain assets.
/// @notice Combines the research's DecentralizedTreasury (requests + quorum) and
/// DecentralizedAutonomousOrganization (members + votes). The original DAO
/// iterated over a mapping and counted successful low-level calls as votes,
/// which cannot compile or work; here members approve a specific proposal and
/// it executes once approvals reach the quorum. No single key can move funds.
contract FundTreasury {
    struct Proposal {
        address to;
        uint256 value;
        bytes data;
        string memo;
        uint32 approvals;
        bool executed;
        uint64 expires;
    }

    mapping(address => bool) public isApprover;
    uint32 public approverCount;
    uint32 public quorum;
    Proposal[] public proposals;
    mapping(uint256 => mapping(address => bool)) public approved;

    event Deposit(address indexed from, uint256 value);
    event Proposed(uint256 indexed id, address indexed by, address to, uint256 value, string memo);
    event Approved(uint256 indexed id, address indexed by, uint32 approvals);
    event Revoked(uint256 indexed id, address indexed by, uint32 approvals);
    event Executed(uint256 indexed id);
    event ApproverSet(address indexed who, bool allowed);
    event QuorumSet(uint32 quorum);

    error NotApprover();
    error OnlySelf();
    error BadState();

    modifier onlyApprover() { if (!isApprover[msg.sender]) revert NotApprover(); _; }
    modifier onlySelf() { if (msg.sender != address(this)) revert OnlySelf(); _; }

    constructor(address[] memory approvers, uint32 _quorum) {
        for (uint256 i = 0; i < approvers.length; i++) {
            if (!isApprover[approvers[i]]) {
                isApprover[approvers[i]] = true;
                approverCount++;
                emit ApproverSet(approvers[i], true);
            }
        }
        require(_quorum > 0 && _quorum <= approverCount, "bad quorum");
        quorum = _quorum;
    }

    receive() external payable { emit Deposit(msg.sender, msg.value); }

    function propose(address to, uint256 value, bytes calldata data, string calldata memo, uint64 ttlSeconds)
        external onlyApprover returns (uint256 id)
    {
        proposals.push(Proposal(to, value, data, memo, 0, false, uint64(block.timestamp) + ttlSeconds));
        id = proposals.length - 1;
        emit Proposed(id, msg.sender, to, value, memo);
        approve(id);
    }

    function approve(uint256 id) public onlyApprover {
        Proposal storage p = proposals[id];
        if (p.executed || block.timestamp > p.expires || approved[id][msg.sender]) revert BadState();
        approved[id][msg.sender] = true;
        p.approvals++;
        emit Approved(id, msg.sender, p.approvals);
    }

    function revoke(uint256 id) external onlyApprover {
        Proposal storage p = proposals[id];
        if (p.executed || !approved[id][msg.sender]) revert BadState();
        approved[id][msg.sender] = false;
        p.approvals--;
        emit Revoked(id, msg.sender, p.approvals);
    }

    function execute(uint256 id) external onlyApprover {
        Proposal storage p = proposals[id];
        if (p.executed || p.approvals < quorum || block.timestamp > p.expires) revert BadState();
        p.executed = true; // effects before interaction (no re-entry)
        (bool ok, ) = p.to.call{value: p.value}(p.data);
        require(ok, "call failed");
        emit Executed(id);
    }

    // Governance changes go through a proposal that calls the treasury itself.
    function setApprover(address who, bool allowed) external onlySelf {
        if (isApprover[who] == allowed) return;
        isApprover[who] = allowed;
        if (allowed) approverCount++; else approverCount--;
        require(quorum <= approverCount, "quorum too high");
        emit ApproverSet(who, allowed);
    }

    function setQuorum(uint32 q) external onlySelf {
        require(q > 0 && q <= approverCount, "bad quorum");
        quorum = q;
        emit QuorumSet(q);
    }

    function proposalCount() external view returns (uint256) { return proposals.length; }
}
