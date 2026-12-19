// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

interface IERC20B {
    function transferFrom(address from, address to, uint256 value) external returns (bool);
    function transfer(address to, uint256 value) external returns (bool);
}

interface IAccessB {
    function isAllowed(address who, uint8 minTier) external view returns (bool);
}

/// @title BondToken: a fixed-coupon bond (or zero-coupon bill) as an ERC-20.
/// @notice One whole token is one bond with face value `faceValue` in the settlement
/// token (100 OSD in the demo, so prices read like "98.50 per 100"). The issuer mints
/// bonds and sells them on the exchange; holders trade them peer to peer.
///   * Coupons: the issuer pays each scheduled coupon into the contract and it is
///     split pro rata over the bonds outstanding at that moment. Holders `claim`.
///     Balances are checkpointed on every transfer, so a coupon goes to whoever held
///     the bond when it was paid.
///   * Maturity: the issuer funds the principal and holders `redeem` for face value.
///   * Default: if a coupon or the principal is more than `grace` late, the trustee
///     can declare default. Any recovery is paid in and distributed the same way.
/// Transfers can be limited to wallets on the AccessRegistry (securities rules).
/// Not audited.
contract BondToken {
    enum Status { Performing, Defaulted, Matured }

    string public name;
    string public symbol;
    string public issuerName;
    string public rating;
    uint8 public constant decimals = 18;
    uint256 public totalSupply;
    mapping(address => uint256) public balanceOf;
    mapping(address => mapping(address => uint256)) public allowance;

    address public immutable issuer;
    address public immutable trustee;
    IERC20B public immutable settle;
    IAccessB public immutable registry;
    uint8 public immutable minTier;
    uint256 public immutable faceValue;      // settlement units per whole bond
    uint256 public immutable couponBps;      // annual coupon, basis points of face
    uint256 public immutable couponsPerYear;
    uint256 public immutable period;         // seconds between coupons
    uint256 public immutable maturity;
    uint256 public immutable grace;

    Status public status;
    uint256 public nextCouponDate;
    uint256 public couponsPaid;
    bool public principalFunded;
    uint256 public recoveryPaid;

    uint256 public distIndex;                // settlement units per bond, scaled 1e18
    mapping(address => uint256) public creditedIndex;
    mapping(address => uint256) public owed;

    event Transfer(address indexed from, address indexed to, uint256 value);
    event Approval(address indexed owner, address indexed spender, uint256 value);
    event Issued(address indexed to, uint256 amount);
    event CouponPaid(uint256 indexed number, uint256 amount, uint256 perBond);
    event Defaulted(uint256 at);
    event RecoveryPaid(uint256 amount, uint256 perBond);
    event PrincipalFunded(uint256 amount);
    event Redeemed(address indexed holder, uint256 bonds, uint256 paid);
    event Claimed(address indexed holder, uint256 amount);

    struct Terms {
        string name;
        string symbol;
        string issuerName;
        string rating;
        address settle;
        address issuer;
        address trustee;
        address registry;
        uint8 minTier;
        uint256 faceValue;
        uint256 couponBps;
        uint256 couponsPerYear;
        uint256 firstCoupon;
        uint256 maturity;
        uint256 grace;
    }

    constructor(Terms memory t) {
        require(t.couponsPerYear > 0 && t.maturity > block.timestamp, "terms");
        name = t.name;
        symbol = t.symbol;
        issuerName = t.issuerName;
        rating = t.rating;
        settle = IERC20B(t.settle);
        issuer = t.issuer;
        trustee = t.trustee;
        registry = IAccessB(t.registry);
        minTier = t.minTier;
        faceValue = t.faceValue;
        couponBps = t.couponBps;
        couponsPerYear = t.couponsPerYear;
        period = 365 days / t.couponsPerYear;
        maturity = t.maturity;
        grace = t.grace;
        nextCouponDate = t.couponBps == 0 ? type(uint256).max : t.firstCoupon;
    }

    modifier onlyIssuer() { require(msg.sender == issuer, "issuer only"); _; }

    // ------------------------------------------------------------- ERC-20

    function approve(address spender, uint256 value) external returns (bool) {
        allowance[msg.sender][spender] = value;
        emit Approval(msg.sender, spender, value);
        return true;
    }

    function transfer(address to, uint256 value) external returns (bool) {
        _move(msg.sender, to, value);
        return true;
    }

    function transferFrom(address from, address to, uint256 value) external returns (bool) {
        uint256 a = allowance[from][msg.sender];
        require(a >= value, "allowance");
        if (a != type(uint256).max) allowance[from][msg.sender] = a - value;
        _move(from, to, value);
        return true;
    }

    // ------------------------------------------------------------ lifecycle

    function issue(address to, uint256 amount) external onlyIssuer {
        require(status == Status.Performing && !principalFunded && block.timestamp < maturity, "closed");
        require(_ok(to), "not allowed");
        _checkpoint(to);
        totalSupply += amount;
        balanceOf[to] += amount;
        emit Transfer(address(0), to, amount);
        emit Issued(to, amount);
    }

    function couponDue() public view returns (uint256) {
        return totalSupply * faceValue / 1e18 * couponBps / 10_000 / couponsPerYear;
    }

    /// @notice Pay the next scheduled coupon (from the issuer or anyone on its behalf).
    function payCoupon() external {
        require(status == Status.Performing, "not performing");
        require(nextCouponDate <= maturity, "no coupon due");
        require(block.timestamp + 3 days >= nextCouponDate, "too early");
        uint256 amt = couponDue();
        require(settle.transferFrom(msg.sender, address(this), amt), "transfer");
        uint256 per = _distribute(amt);
        couponsPaid++;
        nextCouponDate += period;
        emit CouponPaid(couponsPaid, amt, per);
    }

    function isLate() public view returns (bool) {
        if (status != Status.Performing) return false;
        if (nextCouponDate <= maturity && block.timestamp > nextCouponDate + grace) return true;
        return !principalFunded && block.timestamp > maturity + grace;
    }

    function declareDefault() external {
        require(msg.sender == trustee, "trustee only");
        require(isLate(), "not late");
        status = Status.Defaulted;
        emit Defaulted(block.timestamp);
    }

    function depositRecovery(uint256 amount) external {
        require(status == Status.Defaulted, "not defaulted");
        require(settle.transferFrom(msg.sender, address(this), amount), "transfer");
        recoveryPaid += amount;
        emit RecoveryPaid(amount, _distribute(amount));
    }

    function fundPrincipal() external onlyIssuer {
        require(status == Status.Performing && !principalFunded, "state");
        uint256 amt = totalSupply * faceValue / 1e18;
        require(settle.transferFrom(msg.sender, address(this), amt), "transfer");
        principalFunded = true;
        emit PrincipalFunded(amt);
    }

    /// @notice After maturity: burn all your bonds for face value and collect unpaid coupons.
    function redeem() external returns (uint256 paid) {
        require(principalFunded && block.timestamp >= maturity, "not redeemable");
        if (status == Status.Performing) status = Status.Matured;
        _checkpoint(msg.sender);
        uint256 bonds = balanceOf[msg.sender];
        balanceOf[msg.sender] = 0;
        totalSupply -= bonds;
        emit Transfer(msg.sender, address(0), bonds);
        paid = bonds * faceValue / 1e18 + owed[msg.sender];
        owed[msg.sender] = 0;
        require(settle.transfer(msg.sender, paid), "transfer");
        emit Redeemed(msg.sender, bonds, paid);
    }

    function claim() external returns (uint256 amt) {
        _checkpoint(msg.sender);
        amt = owed[msg.sender];
        owed[msg.sender] = 0;
        if (amt > 0) require(settle.transfer(msg.sender, amt), "transfer");
        emit Claimed(msg.sender, amt);
    }

    function claimable(address who) external view returns (uint256) {
        return owed[who] + balanceOf[who] * (distIndex - creditedIndex[who]) / 1e18;
    }

    // ------------------------------------------------------------ internals

    function _ok(address who) internal view returns (bool) {
        return minTier == 0 || address(registry) == address(0) || registry.isAllowed(who, minTier);
    }

    function _move(address from, address to, uint256 value) internal {
        require(_ok(from) && _ok(to), "not allowed");
        require(balanceOf[from] >= value, "balance");
        _checkpoint(from);
        _checkpoint(to);
        balanceOf[from] -= value;
        balanceOf[to] += value;
        emit Transfer(from, to, value);
    }

    function _checkpoint(address who) internal {
        uint256 d = distIndex - creditedIndex[who];
        if (d > 0) owed[who] += balanceOf[who] * d / 1e18;
        creditedIndex[who] = distIndex;
    }

    function _distribute(uint256 amount) internal returns (uint256 perBond) {
        require(totalSupply > 0, "no bonds");
        perBond = amount * 1e18 / totalSupply;
        distIndex += perBond;
    }
}
