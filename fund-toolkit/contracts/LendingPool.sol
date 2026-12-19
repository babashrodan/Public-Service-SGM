// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

interface IERC20L {
    function transfer(address to, uint256 value) external returns (bool);
    function transferFrom(address from, address to, uint256 value) external returns (bool);
    function balanceOf(address who) external view returns (uint256);
}

interface IGaios {
    function baseRateBps() external view returns (uint256);
    function price(bytes32 symbol) external view returns (uint256);
}

/// @title LendingPool: supply a stable asset, borrow it against collateral.
/// @notice A small version of the research's DecentralizedLoanProvider. The borrow
/// rate is the GAIOS base rate plus a premium that rises with utilization, so credit
/// is priced off the aggregated bond market. Suppliers earn what borrowers pay:
/// share value = (cash + debt) / shares. No liquidation engine: demo use only.
contract LendingPool {
    IERC20L public immutable asset;
    IERC20L public immutable collateral;
    IGaios public immutable oracle;
    bytes32 public immutable collateralSymbol;
    uint256 public constant LTV_BPS = 7000;
    uint256 public constant SLOPE_BPS = 1000;   // +10% a year at 100% utilization
    uint256 public constant YEAR = 365 days;

    uint256 public totalShares;
    mapping(address => uint256) public sharesOf;
    uint256 public borrowIndex = 1e18;
    uint256 public totalDebtScaled;            // debt / borrowIndex
    mapping(address => uint256) public debtScaledOf;
    mapping(address => uint256) public collateralOf;
    uint256 public lastAccrual;

    event Supplied(address indexed who, uint256 amount, uint256 shares);
    event Withdrawn(address indexed who, uint256 amount, uint256 shares);
    event Borrowed(address indexed who, uint256 amount);
    event Repaid(address indexed who, uint256 amount);

    constructor(address _asset, address _collateral, address _oracle, bytes32 _collateralSymbol) {
        asset = IERC20L(_asset);
        collateral = IERC20L(_collateral);
        oracle = IGaios(_oracle);
        collateralSymbol = _collateralSymbol;
        lastAccrual = block.timestamp;
    }

    // ------------------------------------------------------------ views
    function cash() public view returns (uint256) { return asset.balanceOf(address(this)); }

    function totalDebt() public view returns (uint256) { return totalDebtScaled * _index() / 1e18; }

    function totalAssets() public view returns (uint256) { return cash() + totalDebt(); }

    function utilization() public view returns (uint256) {
        uint256 ta = totalAssets();
        return ta == 0 ? 0 : totalDebt() * 1e18 / ta;
    }

    function borrowRateBps() public view returns (uint256) {
        return oracle.baseRateBps() + SLOPE_BPS * utilization() / 1e18;
    }

    function sharePrice() external view returns (uint256) {
        return totalShares == 0 ? 1e18 : totalAssets() * 1e18 / totalShares;
    }

    function debtOf(address who) public view returns (uint256) { return debtScaledOf[who] * _index() / 1e18; }

    function _index() internal view returns (uint256) {
        uint256 dt = block.timestamp - lastAccrual;
        return borrowIndex + borrowIndex * borrowRateBpsStored() * dt / (10000 * YEAR);
    }

    function borrowRateBpsStored() internal view returns (uint256) {
        uint256 debt = totalDebtScaled * borrowIndex / 1e18;
        uint256 ta = cash() + debt;
        uint256 util = ta == 0 ? 0 : debt * 1e18 / ta;
        return oracle.baseRateBps() + SLOPE_BPS * util / 1e18;
    }

    function accrue() public {
        borrowIndex = _index();
        lastAccrual = block.timestamp;
    }

    // ---------------------------------------------------------- supply
    function supply(uint256 amount) external returns (uint256 shares) {
        accrue();
        uint256 ta = totalAssets();
        shares = totalShares == 0 ? amount : amount * totalShares / ta;
        require(asset.transferFrom(msg.sender, address(this), amount), "transfer");
        totalShares += shares;
        sharesOf[msg.sender] += shares;
        emit Supplied(msg.sender, amount, shares);
    }

    function withdraw(uint256 shares) external returns (uint256 amount) {
        accrue();
        require(shares > 0 && shares <= sharesOf[msg.sender], "shares");
        amount = shares * totalAssets() / totalShares;
        require(amount <= cash(), "pool cash is lent out");
        sharesOf[msg.sender] -= shares;
        totalShares -= shares;
        require(asset.transfer(msg.sender, amount), "transfer");
        emit Withdrawn(msg.sender, amount, shares);
    }

    // ---------------------------------------------------------- borrow
    function depositCollateral(uint256 amount) external {
        require(collateral.transferFrom(msg.sender, address(this), amount), "transfer");
        collateralOf[msg.sender] += amount;
    }

    function borrow(uint256 amount) external {
        accrue();
        uint256 limit = collateralOf[msg.sender] * oracle.price(collateralSymbol) / 1e18 * LTV_BPS / 10000;
        require(debtOf(msg.sender) + amount <= limit, "over collateral limit");
        uint256 scaled = amount * 1e18 / borrowIndex;
        debtScaledOf[msg.sender] += scaled;
        totalDebtScaled += scaled;
        require(asset.transfer(msg.sender, amount), "transfer");
        emit Borrowed(msg.sender, amount);
    }

    function repay(uint256 amount) external {
        accrue();
        uint256 owed = debtOf(msg.sender);
        if (amount > owed) amount = owed;
        uint256 scaled = amount * 1e18 / borrowIndex;
        if (scaled > debtScaledOf[msg.sender]) scaled = debtScaledOf[msg.sender];
        debtScaledOf[msg.sender] -= scaled;
        totalDebtScaled -= scaled;
        require(asset.transferFrom(msg.sender, address(this), amount), "transfer");
        emit Repaid(msg.sender, amount);
    }
}
